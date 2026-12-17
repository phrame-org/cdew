"""documents/preview.py: the HTML preview of DOCX / XLSX / Markdown / text originals."""
import io
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.documents import preview
from apps.documents.preview import MARKDOWN, TEXT, XLSX, PreviewTooLarge, render_preview


def _xlsx(build) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    build(wb.active)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class PageTests(SimpleTestCase):
    def test_the_page_allows_nothing_remote(self):
        page = render_preview(b"![x](https://example.org/beacon.png) [link](https://example.org)", MARKDOWN)
        assert "default-src 'none'; img-src data:" in page
        assert '<base target="_blank">' in page and 'content="no-referrer"' in page

    def test_an_oversized_page_is_refused(self):
        with patch.object(preview, "MAX_PAGE_CHARS", 100), self.assertRaises(PreviewTooLarge):
            render_preview(b"x" * 500, TEXT)


class TextDecodingTests(SimpleTestCase):
    def test_utf16_with_a_bom(self):
        assert "Hémoglobine" in render_preview("Hémoglobine 9.1".encode("utf-16"), TEXT)

    def test_cp1252(self):
        assert "38.5 °C" in render_preview("Temp 38.5 °C, résumé".encode("cp1252"), TEXT)


class XlsxTests(SimpleTestCase):
    def test_floats_keep_their_precision(self):
        def build(ws):
            ws["A1"], ws["A2"] = 1234567.89, 0.0123456789

        page = render_preview(_xlsx(build), XLSX)
        assert ">1234567.89<" in page and ">0.0123456789<" in page

    def test_percent_format(self):
        def build(ws):
            ws["A1"] = 0.155
            ws["A1"].number_format = "0.0%"

        assert ">15.5%<" in render_preview(_xlsx(build), XLSX)

    def test_an_uncached_formula_shows_the_formula(self):
        def build(ws):
            ws["A1"], ws["B1"], ws["C1"] = 2, 3, "=A1*B1"

        assert '<td class="formula">=A1*B1</td>' in render_preview(_xlsx(build), XLSX)

    def test_row_cut_note_only_when_data_is_cut(self):
        def build(ws):
            ws["A1"], ws["A30"] = "a", "b"

        with patch.object(preview, "MAX_ROWS", 10):
            assert "Showing the first 10 rows" in render_preview(_xlsx(build), XLSX)
        with patch.object(preview, "MAX_ROWS", 40):
            assert "Showing the first" not in render_preview(_xlsx(build), XLSX)

    def test_what_the_preview_adds_is_marked(self):
        """Column letters, row numbers and notes aren't in the document, so the
        review's fact boxes skip them (review/locate.ts)."""
        with patch.object(preview, "MAX_ROWS", 1):
            page = render_preview(_xlsx(lambda ws: ws.append(["a"]) or ws.append(["b"])), XLSX)
        assert "<thead data-chrome>" in page
        assert '<th class="rownum" data-chrome>1</th>' in page
        assert '<p class="note" data-chrome>Showing the first 1 rows.</p>' in page
        assert "<td>a</td>" in page

    def test_a_markdown_table_has_no_chrome(self):
        assert "data-chrome" not in render_preview(b"| a | b |\n|---|---|\n| 1 | 2 |", MARKDOWN).split("</style>")[1]

    def test_column_cut_is_noted(self):
        def build(ws):
            ws["A1"], ws["H1"] = "a", "h"

        with patch.object(preview, "MAX_COLS", 3):
            page = render_preview(_xlsx(build), XLSX)
        assert "Showing the first 3 columns" in page and ">h<" not in page

    def test_a_zip_bomb_is_refused_before_parsing(self):
        data = _xlsx(lambda ws: ws.__setitem__("A1", "x"))
        with patch.object(preview, "MAX_UNZIPPED_BYTES", 10), self.assertRaises(PreviewTooLarge):
            render_preview(data, XLSX)
