"""Inline preview of an original the browser can't show itself (DOCX, XLSX,
Markdown, plain text) as a self-contained HTML page.

The review panel's Document view shows PDFs and images as they are; every other
accepted type comes here. The page is returned as JSON (never served as
``text/html`` from the API origin) and the SPA renders it in a sandboxed iframe
with scripts disabled. Raw HTML in Markdown is escaped as well, and every cell
or text value is escaped, so the original's content never runs as markup.
"""
import datetime
import html
import io

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MARKDOWN = "text/markdown"
TEXT = "text/plain"

MAX_ROWS = 2000  # per sheet; a longer sheet is cut with a note
MAX_COLS = 100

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
thead th, th.rownum { background: color-mix(in srgb, CanvasText 6%, transparent); font-weight: 500; }
th.rownum { color: color-mix(in srgb, CanvasText 55%, transparent); text-align: right; }
pre { white-space: pre-wrap; word-wrap: break-word; font: 13px/1.5 ui-monospace, Menlo, Consolas, monospace; margin: 0; }
code { font-family: ui-monospace, Menlo, Consolas, monospace; }
img { max-width: 100%; height: auto; }
.note { color: color-mix(in srgb, CanvasText 60%, transparent); font-size: 12px; }
"""


class PreviewUnavailable(Exception):
    """This type has no HTML preview (PDFs and images are shown as they are)."""


def supports(mime: str) -> bool:
    return mime in _RENDERERS


def render_preview(data: bytes, mime: str) -> str:
    """The original's bytes → a complete HTML page. Raises PreviewUnavailable for
    a type without a renderer; any other exception means the file didn't parse."""
    renderer = _RENDERERS.get(mime)
    if renderer is None:
        raise PreviewUnavailable(mime)
    return _page(renderer(data))


def _page(body: str) -> str:
    return f'<!doctype html><html><head><meta charset="utf-8"><style>{_STYLE}</style></head><body>{body}</body></html>'


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _render_text(data: bytes) -> str:
    return f"<pre>{html.escape(_text(data))}</pre>"


def _render_markdown(data: bytes) -> str:
    from markdown_it import MarkdownIt

    # html=False: raw HTML in the file is shown as text, not rendered.
    md = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough")
    return md.render(_text(data))


def _render_docx(data: bytes) -> str:
    import mammoth

    # mammoth escapes text and inlines images as data: URIs.
    return mammoth.convert_to_html(io.BytesIO(data)).value


def _cell(value) -> tuple[str, bool]:
    """A cell's display text and whether it's numeric (right-aligned)."""
    if value is None:
        return "", False
    if isinstance(value, bool):
        return str(value).upper(), False
    if isinstance(value, (int, float)):
        return (f"{value:g}" if isinstance(value, float) else str(value)), True
    if isinstance(value, datetime.datetime):
        return (value.date().isoformat() if value.time() == datetime.time() else value.isoformat(sep=" ")), False
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat(), False
    return str(value), False


def _render_xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts = []
    try:
        for ws in wb.worksheets:
            rows, cut = [], False
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i == MAX_ROWS:
                    cut = True
                    break
                rows.append(row[:MAX_COLS])
            # Drop trailing empty rows and columns (read-only sheets often report extra).
            while rows and all(v is None for v in rows[-1]):
                rows.pop()
            width = max((max((j + 1 for j, v in enumerate(r) if v is not None), default=0) for r in rows), default=0)
            parts.append(f'<h2 class="sheet">{html.escape(ws.title)}</h2>')
            if not width:
                parts.append('<p class="note">Empty sheet.</p>')
                continue
            head = "".join(f"<th>{_column_letter(j)}</th>" for j in range(width))
            body = []
            for n, r in enumerate(rows, start=1):
                cells = []
                for j in range(width):
                    text, num = _cell(r[j] if j < len(r) else None)
                    cells.append(f'<td class="num">{html.escape(text)}</td>' if num else f"<td>{html.escape(text)}</td>")
                body.append(f'<tr><th class="rownum">{n}</th>{"".join(cells)}</tr>')
            parts.append(f'<table><thead><tr><th></th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>')
            if cut:
                parts.append(f'<p class="note">Showing the first {MAX_ROWS} rows.</p>')
    finally:
        wb.close()
    return "".join(parts) or '<p class="note">No sheets.</p>'


def _column_letter(j: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(j + 1)


_RENDERERS = {
    DOCX: _render_docx,
    XLSX: _render_xlsx,
    MARKDOWN: _render_markdown,
    TEXT: _render_text,
}
