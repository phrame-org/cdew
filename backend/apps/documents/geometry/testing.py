"""Deterministic Document AI double for tests (design §9, #66).

Tokenizes the document text into words on a synthetic grid so snippet→bbox
mapping (#68) is testable without calling Document AI, and returns a 1×1 page
image so the page-image endpoint (#69) is testable too. Wired via
``settings.GEOMETRY_OCR_FN`` in the test settings (replaces the engine chain).
"""
import base64

# 1×1 transparent PNG.
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


OCR_MARKER = b"FAKE-OCR:"


def fake_parse_ocr(content: bytes, mime_type: str) -> list[str]:
    """OCR-at-parse double: the text after ``FAKE-OCR:`` in the bytes, one page per
    form feed; nothing for bytes without the marker (so an ordinary test image
    still parses to no text and goes to the human queue)."""
    _, marker, rest = bytes(content).partition(OCR_MARKER)
    return rest.decode("utf-8", "ignore").split("\f") if marker else []


LLM_MARKER = b"FAKE-LLM:"


def fake_transcribe(content: bytes, mime_type: str) -> list[str]:
    """Model-transcription double: the text after ``FAKE-LLM:`` (up to any
    ``FAKE-OCR:``), one page per form feed; nothing without the marker, so the
    chain falls through to the Tesseract double."""
    _, marker, rest = bytes(content).partition(LLM_MARKER)
    return rest.partition(OCR_MARKER)[0].decode("utf-8", "ignore").split("\f") if marker else []


def fake_ocr(content: bytes, mime_type: str) -> dict:
    text = content.decode("utf-8", "ignore") if isinstance(content, bytes | bytearray) else str(content)
    tokens = []
    for i, word in enumerate(text.split()):
        row, col = divmod(i, 10)
        x0 = round(0.05 + col * 0.09, 5)
        y0 = round(0.05 + row * 0.03, 5)
        tokens.append({"page": 1, "text": word, "bbox": [x0, y0, round(x0 + 0.08, 5), round(y0 + 0.02, 5)]})
    return {
        "pages": [{"page": 1, "width": 612, "height": 792, "image": _PNG_1x1, "image_mime": "image/png"}],
        "tokens": tokens,
    }
