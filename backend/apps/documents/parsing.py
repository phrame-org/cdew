"""Parse: SourceDocument → DocumentText via markitdown (design §5).

markitdown converts PDF/DOCX/XLSX/image/HTML → Markdown text. v1 keeps text +
character offsets (no bounding boxes).

A PDF or image with no text layer (a scan, a phone photo) parses to nothing in
markitdown, so it falls back to OCR: the engines in ``PARSE_OCR_ENGINES``, tried in
order — ``model`` (`model_pages`: the deployment's multimodal LLM transcribes the
original) then ``tesseract`` (`ocr_pages`: the in-container engine the review
overlay also uses). Its text is what the classifier reads and what provenance
snippets resolve against; extraction still reads the original PDF/image. Only a
document that is still text-less after OCR goes to the human-classification queue.

Runs inline for Phase 1; Phase 2 moves this into a Prefect task unchanged.
"""
import itertools
import logging
import os
import tempfile

from django.conf import settings
from django.utils.module_loading import import_string

from apps.core.logsafe import safe_error

from .models import DocumentStatus, DocumentText

logger = logging.getLogger("apps.documents")

PARSER = "markitdown"
PARSER_VERSION = "1"
OCR_PARSER = "tesseract"
OCR_PARSER_VERSION = "1"
MODEL_PARSER_PREFIX = "llm:"  # parser = "llm:<model>" for a model transcription
# Below this many non-whitespace chars, treat the parse as empty (scanned/image).
PARSE_MIN_CHARS = 16
PAGE_SEPARATOR = "\n\n"

_md = None


def _markitdown():
    global _md
    if _md is None:
        from markitdown import MarkItDown

        _md = MarkItDown()
    return _md


def _suffix_for(doc) -> str:
    return os.path.splitext(doc.original_filename or "")[1] or ""


def _extract_text(data: bytes, suffix: str) -> tuple[str, bool]:
    """Return (text, ok). markitdown infers the converter from the file suffix."""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        result = _markitdown().convert(tmp_path)
        return (result.text_content or ""), True
    except Exception as exc:
        logger.warning("parse: markitdown failed doc-suffix=%s err=%s", suffix, type(exc).__name__)
        return "", False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _pdf_page_count(data: bytes) -> int:
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(data)
        try:
            return len(pdf)
        finally:
            pdf.close()
    except Exception:
        return 1


def _needs_ocr(text: str, data: bytes, mime: str | None) -> bool:
    """Should this parse fall back to OCR? Only a PDF or image can be OCR'd.

    - An image: always. markitdown's image text is metadata at best (EXIF via
      exiftool, where installed), never the page's content.
    - A PDF: when its text layer is thinner than ``GEOMETRY_MIN_TEXT_CHARS`` a page
      — the same scan test the geometry chain uses — so a scan carrying a small
      text layer (a stamp, a header a PDF tool added) is still OCR'd.
    """
    if not (mime and settings.PARSE_OCR_ENABLED):
        return False
    if mime.startswith("image/"):
        return True
    if mime != "application/pdf":
        return False
    if len(text) < PARSE_MIN_CHARS:
        return True
    chars = sum(not c.isspace() for c in text)
    return chars < settings.GEOMETRY_MIN_TEXT_CHARS * max(1, _pdf_page_count(data))


def ocr_pages(content: bytes, mime: str) -> list[str]:
    """OCR each page of a scanned PDF or an image with Tesseract; one string per
    page, at most ``PARSE_OCR_MAX_PAGES``. A page that fails or runs past
    ``PARSE_OCR_PAGE_TIMEOUT`` seconds reads as empty; ``[]`` when Tesseract isn't
    installed or the file can't be rendered — the document then goes to the human
    queue, as before OCR existed. ``settings.PARSE_OCR_FN`` swaps this boundary
    for a test double."""
    path = getattr(settings, "PARSE_OCR_FN", "")
    if path:
        return import_string(path)(content, mime)
    import pytesseract

    from .geometry.engines import page_images

    try:
        pytesseract.get_tesseract_version()
    except (pytesseract.TesseractNotFoundError, OSError):
        logger.info("parse: tesseract not installed; skipping OCR")
        return []
    pages = []
    try:
        for number, image, _size in itertools.islice(page_images(content, mime), settings.PARSE_OCR_MAX_PAGES):
            try:
                pages.append(pytesseract.image_to_string(image, timeout=settings.PARSE_OCR_PAGE_TIMEOUT))
            except Exception as exc:  # a timeout (RuntimeError) or a Tesseract error on this page
                # Never log exception text — it can carry PHI. Safe category only.
                logger.warning("parse: OCR failed on page %d err=%s", number, type(exc).__name__)
                pages.append("")
    except Exception as exc:  # the file itself can't be opened or rendered
        logger.warning("parse: OCR could not render the document err=%s", type(exc).__name__)
        return []
    return pages


def model_pages(content: bytes, mime: str) -> list[str]:
    """Transcribe a scanned PDF or an image with the deployment's multimodal LLM
    (``prompts.agents.transcribe_pages``); one string per page. ``[]`` on any
    failure, or for a PDF over ``PARSE_OCR_MAX_PAGES``, so the next engine runs.
    The model already reads these originals at extraction, so this sends nothing
    new outside the PHI boundary. ``settings.PARSE_TRANSCRIBE_FN`` swaps the
    boundary for a test double."""
    path = getattr(settings, "PARSE_TRANSCRIBE_FN", "")
    if path:
        return import_string(path)(content, mime)
    if mime == "application/pdf" and _pdf_page_count(content) > settings.PARSE_OCR_MAX_PAGES:
        logger.info("parse: too many pages to transcribe; falling back")
        return []
    from apps.prompts.agents import transcribe_pages

    try:
        return transcribe_pages({"data": content, "media_type": mime})
    except Exception as exc:
        # Never log exception text — it can carry PHI. Safe category only.
        logger.warning("parse: transcription failed err=%s", safe_error(exc))
        return []


def _engine_version(parser: str) -> str:
    """``DocumentText.version`` for an OCR parse: the transcription prompt's version
    for a model transcription, the Tesseract pipeline's otherwise."""
    if parser.startswith(MODEL_PARSER_PREFIX):
        from apps.prompts.agents import TRANSCRIBE_VERSION

        return TRANSCRIBE_VERSION
    return OCR_PARSER_VERSION


def _engine_name(engine: str) -> str:
    if engine == "model":
        from apps.prompts.agents import transcription_model_name

        return f"{MODEL_PARSER_PREFIX}{transcription_model_name()}"[:64]
    return OCR_PARSER


ENGINES = {"model": model_pages, "tesseract": ocr_pages}


def run_ocr(content: bytes, mime: str) -> tuple[str, list[str]]:
    """Try ``settings.PARSE_OCR_ENGINES`` in order; return ``(parser, pages)`` from
    the first that reads at least ``PARSE_MIN_CHARS``, or ``("", [])``."""
    for engine in settings.PARSE_OCR_ENGINES:
        fn = ENGINES.get(engine)
        if fn is None:
            continue
        pages = fn(content, mime) or []
        if sum(len(p.strip()) for p in pages) >= PARSE_MIN_CHARS:
            return _engine_name(engine), pages
        logger.info("parse: OCR engine %s read nothing; trying the next", engine)
    return "", []


def _join_pages(pages: list[str]) -> tuple[str, list[dict]]:
    """Join per-page text with blank lines; record each page's char span."""
    parts, spans, at = [], [], 0
    for index, page in enumerate(p.strip() for p in pages):
        if parts:
            at += len(PAGE_SEPARATOR)
        parts.append(page)
        spans.append({"index": index, "char_start": at, "char_end": at + len(page), "char_len": len(page)})
        at += len(page)
    return PAGE_SEPARATOR.join(parts), spans


def parse_document(doc) -> DocumentText:
    """Parse a document's original bytes into a DocumentText and update status."""
    with doc.file.open("rb") as fh:
        data = fh.read()

    text, ok = _extract_text(data, _suffix_for(doc))
    text = text.strip()
    parser, version = PARSER, PARSER_VERSION
    pages = [{"index": 0, "char_start": 0, "char_end": len(text), "char_len": len(text)}]

    # No (or too thin a) text layer — a scan or a photo → OCR it, so it can still
    # be classified. For an image OCR is the only real content; for a PDF it wins
    # only when it read more than the text layer.
    if ok and _needs_ocr(text, data, doc.mime):
        engine, ocr = run_ocr(data, doc.mime)
        ocr_text, ocr_spans = _join_pages(ocr)
        is_image = doc.mime.startswith("image/")
        if engine and len(ocr_text.strip()) >= PARSE_MIN_CHARS and (is_image or len(ocr_text) > len(text)):
            text, pages, parser, version = ocr_text, ocr_spans, engine, _engine_version(engine)
    n = len(text)

    dt, _ = DocumentText.objects.update_or_create(
        document=doc,
        defaults={
            "parser": parser,
            "version": version,
            "content": text,
            "char_len": n,
            "pages": pages,
        },
    )

    if not ok:
        doc.status = DocumentStatus.PARSE_FAILED
    elif n < PARSE_MIN_CHARS:
        doc.status = DocumentStatus.NEEDS_CLASSIFICATION  # still text-less after OCR → human queue
    else:
        doc.status = DocumentStatus.PARSED
    doc.save(update_fields=["status", "updated_at"])
    logger.info("parse: doc=%s status=%s parser=%s chars=%d pages=%d", doc.id, doc.status, parser, n, len(pages))
    return dt
