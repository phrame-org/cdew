"""Parse: SourceDocument → DocumentText via markitdown (design §5).

markitdown converts PDF/DOCX/XLSX/image/HTML → Markdown text. v1 keeps text +
character offsets (no bounding boxes).

A PDF or image with no text layer (a scan, a phone photo) parses to nothing in
markitdown, so it falls back to OCR (`ocr_pages`: Tesseract, the same in-container
engine the review overlay uses). Its text is what the classifier reads and what
provenance snippets resolve against; extraction still reads the original
PDF/image. Only a document that is still text-less after OCR goes to the
human-classification queue.

Runs inline for Phase 1; Phase 2 moves this into a Prefect task unchanged.
"""
import logging
import os
import tempfile

from django.conf import settings
from django.utils.module_loading import import_string

from .models import DocumentStatus, DocumentText

logger = logging.getLogger("apps.documents")

PARSER = "markitdown"
PARSER_VERSION = "1"
OCR_PARSER = "tesseract"
OCR_PARSER_VERSION = "1"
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


def _is_ocrable(mime: str | None) -> bool:
    return bool(mime) and (mime == "application/pdf" or mime.startswith("image/"))


def ocr_pages(content: bytes, mime: str) -> list[str]:
    """OCR each page of a scanned PDF or an image with Tesseract; one string per
    page. ``[]`` when Tesseract isn't installed or the image can't be opened —
    the document then goes to the human queue, as before OCR existed.
    ``settings.PARSE_OCR_FN`` swaps this boundary for a test double."""
    path = getattr(settings, "PARSE_OCR_FN", "")
    if path:
        return import_string(path)(content, mime)
    import pytesseract

    from .geometry.engines import _images

    try:
        pytesseract.get_tesseract_version()
    except (pytesseract.TesseractNotFoundError, OSError):
        logger.info("parse: tesseract not installed; skipping OCR")
        return []
    limit = settings.PARSE_OCR_MAX_PAGES
    pages = []
    try:
        for number, image, _size in _images(content, mime):
            if number > limit:
                logger.info("parse: OCR stopped at the page limit (%d)", limit)
                break
            pages.append(pytesseract.image_to_string(image))
    except Exception as exc:
        # Never log exception text — it can carry PHI. Safe category only.
        logger.warning("parse: OCR failed err=%s", type(exc).__name__)
        return []
    return pages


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

    # No text layer (a scan or a photo) → OCR it, so it can still be classified.
    if ok and len(text) < PARSE_MIN_CHARS and _is_ocrable(doc.mime) and settings.PARSE_OCR_ENABLED:
        ocr_text, ocr_spans = _join_pages(ocr_pages(data, doc.mime))
        if len(ocr_text.strip()) >= PARSE_MIN_CHARS:
            text, pages, parser, version = ocr_text, ocr_spans, OCR_PARSER, OCR_PARSER_VERSION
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
