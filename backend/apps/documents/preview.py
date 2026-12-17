"""Inline preview of an original the browser can't show itself (DOCX, XLSX,
Markdown, plain text) as a self-contained HTML page.

The review panel's Document view shows PDFs and images as they are; every other
accepted type comes here. The page is built from an uploaded (PHI) file, so it is
kept inert:

- returned as JSON, never served as ``text/html`` from the API origin;
- rendered by the SPA in an ``<iframe sandbox="">`` (no scripts, no same-origin,
  no popups);
- its own CSP allows nothing remote — images only as ``data:`` URIs, inline
  styles only — so a Markdown ``![](https://…)`` can't beacon out;
- links open in a new window (``<base target="_blank">``), which the sandbox
  blocks, so a click can't navigate the frame away either;
- every text or cell value is escaped, and raw HTML in Markdown is escaped too.

Zipped types (DOCX, XLSX) are checked for their uncompressed size first, and the
finished page is capped, so a zip bomb or an image-heavy file fails cleanly.
"""
import datetime
import html
import io
import zipfile

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MARKDOWN = "text/markdown"
TEXT = "text/plain"

MAX_ROWS = 2000  # per sheet; a longer sheet is cut with a note
MAX_COLS = 100
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024  # a DOCX/XLSX's contents, uncompressed
MAX_PAGE_CHARS = 30 * 1024 * 1024  # the rendered page (DOCX images are inlined)

_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"

# Marks what the preview adds that isn't in the document (column letters, row
# numbers, notes): the review's fact boxes skip it when matching the parsed text
# (frontend review/locate.ts). Neither mammoth nor markdown-it emits it.
CHROME = "data-chrome"

_STYLE = """
:root { color-scheme: light dark; }
body { margin: 0; padding: 24px 28px; font: 14px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif;
       background: Canvas; color: CanvasText; }
h1, h2, h3 { line-height: 1.25; }
p { margin: 0.4em 0; }
h2.sheet { font-size: 15px; margin: 24px 0 8px; }
h2.sheet:first-child { margin-top: 0; }
table { border-collapse: collapse; margin: 8px 0 16px; font-size: 13px; }
th, td { border: 1px solid color-mix(in srgb, CanvasText 22%, transparent); padding: 4px 8px;
         text-align: left; vertical-align: top; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
td.formula { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px;
             color: color-mix(in srgb, CanvasText 65%, transparent); }
thead th, th.rownum { background: color-mix(in srgb, CanvasText 6%, transparent); font-weight: 500; }
th.rownum { color: color-mix(in srgb, CanvasText 55%, transparent); text-align: right; }
pre { white-space: pre-wrap; word-wrap: break-word; font: 13px/1.5 ui-monospace, Menlo, Consolas, monospace; margin: 0; }
code { font-family: ui-monospace, Menlo, Consolas, monospace; }
img { max-width: 100%; height: auto; }
.note { color: color-mix(in srgb, CanvasText 60%, transparent); font-size: 12px; }
"""


class PreviewUnavailable(Exception):
    """This type has no HTML preview (PDFs and images are shown as they are)."""


class PreviewTooLarge(Exception):
    """The file, unpacked or rendered, is over the preview's size caps."""


def supports(mime: str) -> bool:
    return mime in _RENDERERS


def render_preview(data: bytes, mime: str) -> str:
    """The original's bytes → a complete HTML page. Raises PreviewUnavailable for
    a type without a renderer, PreviewTooLarge over the caps; any other exception
    means the file didn't parse."""
    renderer = _RENDERERS.get(mime)
    if renderer is None:
        raise PreviewUnavailable(mime)
    page = _page(renderer(data))
    if len(page) > MAX_PAGE_CHARS:
        raise PreviewTooLarge(mime)
    return page


def _page(body: str) -> str:
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">'
        '<meta name="referrer" content="no-referrer"><base target="_blank">'
        f"<style>{_STYLE}</style></head><body>{body}</body></html>"
    )


def _check_unzipped_size(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_BYTES:
            raise PreviewTooLarge("unzipped")


def _text(data: bytes) -> str:
    """Decode a text original, never failing: a BOM wins, then UTF-8. Otherwise
    NUL bytes mean BOM-less UTF-16 (left to charset detection); without them it is
    a single-byte export, read as cp1252 (Windows), the common case."""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if b"\x00" in data:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    return data.decode("cp1252", errors="replace")


def _render_text(data: bytes) -> str:
    return f"<pre>{html.escape(_text(data))}</pre>"


def _render_markdown(data: bytes) -> str:
    from markdown_it import MarkdownIt

    # html=False: raw HTML in the file is shown as text, not rendered.
    md = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough")
    return md.render(_text(data))


def _render_docx(data: bytes) -> str:
    import mammoth

    _check_unzipped_size(data)
    # mammoth escapes text and inlines images as data: URIs.
    return mammoth.convert_to_html(io.BytesIO(data)).value


def _number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    return f"{value:.15g}"  # Excel's precision; no 6-digit rounding


def _cell(value, number_format: str = "General") -> tuple[str, str]:
    """A cell's display text and its CSS class ("num" right-aligns)."""
    if value is None:
        return "", ""
    if isinstance(value, bool):
        return str(value).upper(), ""
    if isinstance(value, (int, float)):
        if number_format.endswith("%"):
            return f"{_number(round(value * 100, 10))}%", "num"
        return _number(value), "num"
    if isinstance(value, datetime.datetime):
        return (value.date().isoformat() if value.time() == datetime.time() else value.isoformat(sep=" ")), ""
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat(), ""
    return str(value), ""


def _render_xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    _check_unzipped_size(data)
    values = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    # Formulas too: a workbook saved by a tool that doesn't cache results has no
    # values for its formula cells — show the formula rather than a blank.
    formulas = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    parts = []
    try:
        for ws, wf in zip(values.worksheets, formulas.worksheets, strict=True):
            parts.extend(_sheet(ws, wf))
    finally:
        values.close()
        formulas.close()
    return "".join(parts) or f'<p class="note" {CHROME}>No sheets.</p>'


def _sheet(ws, wf) -> list[str]:
    rows: list[list[tuple[str, str]]] = []
    rows_cut = cols_cut = False
    for i, (vrow, frow) in enumerate(zip(ws.iter_rows(), wf.iter_rows(), strict=False)):
        cells = []
        for j, (v, f) in enumerate(zip(vrow, frow, strict=False)):
            value = getattr(v, "value", None)
            if j >= MAX_COLS:
                cols_cut = cols_cut or value is not None
                continue
            formula = getattr(f, "value", None)
            if value is None and isinstance(formula, str) and formula.startswith("="):
                cells.append((formula, "formula"))
            else:
                cells.append(_cell(value, getattr(v, "number_format", "General") or "General"))
        if i >= MAX_ROWS:
            if any(text for text, _ in cells):
                rows_cut = True
                break
            continue
        rows.append(cells)
    # Drop trailing empty rows and columns (read-only sheets often report extra).
    while rows and not any(text for text, _ in rows[-1]):
        rows.pop()
    width = max((max((j + 1 for j, (text, _) in enumerate(r) if text), default=0) for r in rows), default=0)

    from openpyxl.utils import get_column_letter

    out = [f'<h2 class="sheet">{html.escape(ws.title)}</h2>']
    if not width:
        return [*out, f'<p class="note" {CHROME}>Empty sheet.</p>']
    head = "".join(f"<th>{get_column_letter(j + 1)}</th>" for j in range(width))
    body = []
    for n, r in enumerate(rows, start=1):
        tds = []
        for j in range(width):
            text, cls = r[j] if j < len(r) else ("", "")
            tds.append(f'<td class="{cls}">{html.escape(text)}</td>' if cls else f"<td>{html.escape(text)}</td>")
        body.append(f'<tr><th class="rownum" {CHROME}>{n}</th>{"".join(tds)}</tr>')
    out.append(f'<table><thead {CHROME}><tr><th></th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>')
    if rows_cut:
        out.append(f'<p class="note" {CHROME}>Showing the first {MAX_ROWS} rows.</p>')
    if cols_cut:
        out.append(f'<p class="note" {CHROME}>Showing the first {MAX_COLS} columns.</p>')
    return out


_RENDERERS = {
    DOCX: _render_docx,
    XLSX: _render_xlsx,
    MARKDOWN: _render_markdown,
    TEXT: _render_text,
}
