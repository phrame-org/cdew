"""Geometry engines for the review overlay (design §9) — tried in order.

1. ``pdf_text``  — a PDF's own text layer via pdfium: exact word boxes and
   rendered page images, computed locally (no service, no PHI egress). Skipped
   for a PDF with (almost) no text, i.e. a scan.
2. ``tesseract`` — Tesseract OCR, in-container, for scans and images. Skipped
   when the ``tesseract`` binary isn't installed.
3. ``docai``     — Google Document AI, only where configured (DOCAI_ENABLED +
   a processor id).

Every engine returns the shape ``docai.ocr`` defines — pages (dimensions + a PNG)
and tokens (text + bbox normalized 0..1, origin top-left) — or ``None`` when it
doesn't apply, so the overlay, the snippet→bbox mapping (#68) and the review UI
don't care which one ran. ``settings.GEOMETRY_ENGINES`` sets the order;
``settings.GEOMETRY_OCR_FN`` swaps the whole boundary for a test double.
"""
import io
import logging

from django.conf import settings
from django.utils.module_loading import import_string

from .grid import YBuckets, y_center

logger = logging.getLogger("apps.documents")

PDF = "application/pdf"


class NoGeometry(Exception):
    """No engine can produce geometry for this document (e.g. a text file, or a
    scan where OCR isn't installed). Not an error: the document is shown without
    the overlay."""


def compute(content: bytes, mime: str) -> dict:
    """Geometry for one document: ``{engine, pages, tokens}``. Raises NoGeometry."""
    path = getattr(settings, "GEOMETRY_OCR_FN", "")
    if path:  # test double for the whole boundary
        return {"engine": "test", **import_string(path)(content, mime)}
    for name in getattr(settings, "GEOMETRY_ENGINES", ["pdf_text", "tesseract", "docai"]):
        engine = ENGINES.get(name)
        result = engine(content, mime) if engine else None
        if result and result.get("pages"):
            return {"engine": name, **result}
    raise NoGeometry()


# ── 1. PDF text layer ───────────────────────────────────────────────────────

def pdf_text(content: bytes, mime: str) -> dict | None:
    if mime != PDF:
        return None
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    pdf = pdfium.PdfDocument(content)
    try:
        pages, tokens, chars = [], [], 0
        for index in range(len(pdf)):
            page = pdf[index]
            width, height = page.get_size()
            textpage = page.get_textpage()
            words, n = [], textpage.count_chars()
            word, box = [], None
            for i in range(n):
                ch = chr(pdfium_c.FPDFText_GetUnicode(textpage.raw, i))
                if ch.isspace() or ch == "\x00":
                    if word:
                        words.append(("".join(word), box))
                    word, box = [], None
                    continue
                chars += 1
                left, bottom, right, top = textpage.get_charbox(i)
                box = (left, bottom, right, top) if box is None else (
                    min(box[0], left), min(box[1], bottom), max(box[2], right), max(box[3], top))
                word.append(ch)
            if word:
                words.append(("".join(word), box))
            for text, (left, bottom, right, top) in words:
                tokens.append({"page": index + 1, "text": text, "bbox": [
                    _clamp(left / width), _clamp((height - top) / height),
                    _clamp(right / width), _clamp((height - bottom) / height)]})
            pages.append({"page": index + 1, "width": width, "height": height,
                          "image": _png(page.render(scale=settings.GEOMETRY_RENDER_SCALE).to_pil()),
                          "image_mime": "image/png"})
        if chars < settings.GEOMETRY_MIN_TEXT_CHARS * max(1, len(pages)):
            return None  # a scan (or near-empty): let OCR try
        return {"pages": pages, "tokens": tokens}
    finally:
        pdf.close()


# ── 2. Tesseract OCR ────────────────────────────────────────────────────────

def tesseract(content: bytes, mime: str) -> dict | None:
    if not (mime == PDF or (mime or "").startswith("image/")):
        return None
    import pytesseract

    try:
        pytesseract.get_tesseract_version()
    except (pytesseract.TesseractNotFoundError, OSError):
        logger.info("geometry: tesseract not installed; skipping OCR")
        return None

    pages, tokens = [], []
    for number, image, (width, height) in page_images(content, mime):
        configs = settings.GEOMETRY_TESSERACT_PASSES or ["--psm 3"]  # an empty setting is not "no OCR"
        passes = [_tesseract_words(pytesseract, image, config) for config in configs]
        tokens += [{"page": number, "text": t["text"], "bbox": t["bbox"]} for t in _merge_passes(passes)]
        pages.append({"page": number, "width": width, "height": height, "image": _png(image),
                      "image_mime": "image/png"})
    return {"pages": pages, "tokens": tokens} if pages else None


def _tesseract_words(pytesseract, image, config: str) -> list[dict]:
    """One OCR pass: ``{text, conf, bbox}`` per word, bbox normalized."""
    data = pytesseract.image_to_data(image, config=config, output_type=pytesseract.Output.DICT)
    w, h = image.size
    words = []
    for i, text in enumerate(data["text"]):
        if not text.strip() or float(data["conf"][i]) < 0:
            continue
        x, y, bw, bh = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append({"text": text.strip(), "conf": float(data["conf"][i]),
                      "bbox": [_clamp(x / w), _clamp(y / h), _clamp((x + bw) / w), _clamp((y + bh) / h)]})
    return words


# A later pass's word overlapping an earlier one by more than this (intersection
# over union) is that word read again, not a new one. Inside a guess (_LOW_CONF),
# so is a word lying mostly inside it (_INSIDE of its own area).
_SAME_WORD_IOU = 0.3
_INSIDE = 0.5
# A reading replaces the earlier one when about as wide — the same word.
_SAME_WIDTH = (0.75, 1.33)
# Tesseract's confidence (0–100) under which a reading is a guess. Later words
# inside a guess replace it when they cover it (_COVER of its width) and are each
# more confident: "cenatbesceleced", conf 0, read by the sparse pass as
# "clonotypes" "detected", 91 and 96. Inside a confident word, narrower readings
# are fragments of it and are dropped ("Proges" "terone" in "Progesterone").
_LOW_CONF = 50
_COVER = 0.8
_WITHIN = 0.8  # of a replacing word's own area inside the guess


def _merge_passes(passes: list[list[dict]]) -> list[dict]:
    """The union of several OCR passes' words, in reading order. The default
    layout pass reads running text well; the sparse-text pass (``--psm 11``) finds
    isolated words — a table's values, a label in a box — that the layout pass
    drops. (Corpus, step 1a of docs/scan-boxes-plan.md: 82 → 113 of 245 facts
    boxed right.)

    Each later pass is compared with what the earlier ones kept, never with
    itself, so two distinct words one pass reads overlapping both stay. Later
    words overlapping a kept word are that word read again (_reread). A new word
    goes right after the kept word to its left on its line, so a run of words
    still reads in order (snippet matching needs that)."""
    if not passes:
        return []
    kept = list(passes[0])
    for words in passes[1:]:
        grid = YBuckets([k["bbox"] for k in kept])
        after: dict[int, list[dict]] = {}   # new words to put after kept[i]…
        before: dict[int, list[dict]] = {}  # …or before it, with no word to their left
        again: dict[int, list[dict]] = {}   # later readings of kept[i]
        tail: list[dict] = []
        for word in words:
            b = word["bbox"]
            near = grid.near(b[1], b[3])
            same = max(near, key=lambda i: _intersection(kept[i]["bbox"], b), default=None)
            if same is not None and _rereads(kept[same], word):
                again.setdefault(same, []).append(word)
                continue
            h = b[3] - b[1]
            line = [i for i in near if abs(y_center(kept[i]["bbox"]) - y_center(b)) < h / 2]
            left = [i for i in line if kept[i]["bbox"][0] < b[0]]
            right = [i for i in line if kept[i]["bbox"][0] >= b[0]]
            if left:
                after.setdefault(max(left, key=lambda i: kept[i]["bbox"][0]), []).append(word)
            elif right:
                before.setdefault(min(right, key=lambda i: kept[i]["bbox"][0]), []).append(word)
            elif (below := _next_below(kept, b)) is not None:
                # No kept word on its line (a value printed under its label, read only by
                # this pass): before the nearest kept word below it in its column, so the
                # page still reads top to bottom — a quote "Height / 5 ft 8 in" needs that.
                before.setdefault(below, []).append(word)
            else:
                tail.append(word)
        merged: list[dict] = []
        for i, k in enumerate(kept):
            merged += sorted(before.get(i, []), key=lambda w: w["bbox"][0])
            merged += _reread(k, again.get(i, []))
            merged += sorted(after.get(i, []), key=lambda w: w["bbox"][0])
        kept = merged + sorted(tail, key=lambda w: (y_center(w["bbox"]), w["bbox"][0]))
    return kept


# A kept word is in a new word's column when their x spans come within this.
_COLUMN_SLACK = 0.1


def _next_below(kept: list[dict], b: list[float]) -> int | None:
    """The nearest kept word below box ``b`` in its column (x spans overlapping,
    within _COLUMN_SLACK), or None."""
    below = [i for i, k in enumerate(kept)
             if y_center(k["bbox"]) > y_center(b)
             and k["bbox"][0] < b[2] + _COLUMN_SLACK and b[0] < k["bbox"][2] + _COLUMN_SLACK]
    return min(below, key=lambda i: (y_center(kept[i]["bbox"]), kept[i]["bbox"][0])) if below else None


def _rereads(kept: dict, word: dict) -> bool:
    """Is a later pass's ``word`` a reading of the ``kept`` one (or of part of it)?
    It overlaps it closely; or ``kept`` is a guess and ``word`` lies mostly inside
    it. A word inside a confident one is left to stand as a new word: a joined
    token ("Glucose:95") keeps the separate words found in it ("95")."""
    a, b = kept["bbox"], word["bbox"]
    if _iou(a, b) > _SAME_WORD_IOU:
        return True
    return kept["conf"] < _LOW_CONF and _intersection(a, b) > _INSIDE * _area(b)


def _reread(word: dict, readings: list[dict]) -> list[dict]:
    """A kept word, or what replaces it given a later pass's readings of it:
    - the most confident reading about as wide, when more confident than the word
      (a stray "|" or "," read inside it doesn't stop that);
    - all the readings, when the word is a guess (_LOW_CONF), each reading is more
      confident and lies within it, and together they cover most of it (_COVER) —
      a garbled run the later pass read word by word;
    - else the word: narrower readings are fragments of it ("Proges"), and a wide
      one that runs into the next word would repeat that word's text."""
    same = [r for r in readings if _similar_width(word["bbox"], r["bbox"])]
    if same:
        best = max(same, key=lambda r: r["conf"])
        return [best if best["conf"] > word["conf"] else word]
    if (readings and word["conf"] < _LOW_CONF
            and all(r["conf"] > word["conf"] for r in readings)
            and all(_intersection(word["bbox"], r["bbox"]) >= _WITHIN * _area(r["bbox"]) for r in readings)
            and _width_covered(word["bbox"], [r["bbox"] for r in readings]) >= _COVER):
        return sorted(readings, key=lambda r: r["bbox"][0])
    return [word]


def _width_covered(box: list[float], parts: list[list[float]]) -> float:
    """The share of ``box``'s width that ``parts`` cover (their union, along x)."""
    width = box[2] - box[0]
    if width <= 0:
        return 0.0
    spans = sorted((max(box[0], p[0]), min(box[2], p[2])) for p in parts)
    covered, end = 0.0, box[0]
    for x0, x1 in spans:
        if x1 > max(x0, end):
            covered += x1 - max(x0, end)
            end = x1
    return covered / width


def _similar_width(a: list[float], b: list[float]) -> bool:
    wa, wb = a[2] - a[0], b[2] - b[0]
    return wa > 0 and _SAME_WIDTH[0] <= wb / wa <= _SAME_WIDTH[1]


def _area(b: list[float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _intersection(a: list[float], b: list[float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _iou(a: list[float], b: list[float]) -> float:
    inter = _intersection(a, b)
    union = _area(a) + _area(b) - inter
    return inter / union if union > 0 else 0.0


def page_images(content: bytes, mime: str):
    """``(page number, RGB image, (width, height))`` per page. A PDF page is rendered
    at OCR resolution and keeps its size in points; an image keeps its pixels.
    Shared with OCR at parse (documents/parsing.py)."""
    if mime == PDF:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(content)
        try:
            for index in range(len(pdf)):
                page = pdf[index]
                image = page.render(scale=settings.GEOMETRY_OCR_SCALE).to_pil().convert("RGB")
                yield index + 1, image, page.get_size()
        finally:
            pdf.close()
        return
    from PIL import Image, ImageSequence

    with Image.open(io.BytesIO(content)) as source:
        for number, frame in enumerate(ImageSequence.Iterator(source), start=1):
            image = frame.convert("RGB")
            yield number, image, image.size


# ── 3. Document AI ──────────────────────────────────────────────────────────

def docai(content: bytes, mime: str) -> dict | None:
    if not (settings.DOCAI_ENABLED and settings.DOCAI_PROCESSOR_ID):
        return None
    from .docai import ocr

    return ocr(content, mime)


ENGINES = {"pdf_text": pdf_text, "tesseract": tesseract, "docai": docai}


def _clamp(v: float) -> float:
    return round(min(1.0, max(0.0, v)), 5)


def _png(image) -> bytes:
    """A page image as PNG, capped in width so a large scan doesn't bloat storage."""
    cap = settings.GEOMETRY_MAX_IMAGE_WIDTH
    if image.width > cap:
        image = image.resize((cap, round(image.height * cap / image.width)))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
