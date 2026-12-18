"""The geometry engine chain (engines.py) with the real engines — the test double
(GEOMETRY_OCR_FN) is switched off. PDFs are generated in-test; Tesseract is mocked
except for one test that needs the real binary (skipped where it isn't installed).
"""
import io
import shutil
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image, ImageDraw, ImageFont

from apps.documents.geometry import engines
from apps.documents.geometry.engines import NoGeometry, compute

REAL_CHAIN = override_settings(GEOMETRY_OCR_FN="", DOCAI_ENABLED=False)


def make_pdf(lines) -> bytes:
    """A one-page 612×792 pt PDF with Helvetica text at ``[(x, y, text)]`` (PDF
    coordinates, origin bottom-left). ``[]`` gives a blank page — like a scan."""
    ops = " ".join(f"1 0 0 1 {x} {y} Tm ({t}) Tj" for x, y, t in lines)
    content = f"BT /F1 12 Tf {ops} ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


LAB_PDF = make_pdf([(72, 700, "Hemoglobin 9.1 g/dL"), (72, 680, "Sodium 140 mmol/L")])
SCAN_PDF = make_pdf([])


def png(width=400, height=200) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


def fake_tesseract(words):
    """pytesseract.image_to_data(DICT) for ``[(text, left, top, width, height)]``."""
    return {"text": [w[0] for w in words], "conf": ["95"] * len(words), "left": [w[1] for w in words],
            "top": [w[2] for w in words], "width": [w[3] for w in words], "height": [w[4] for w in words]}


@REAL_CHAIN
class PdfTextLayerTests(SimpleTestCase):
    def test_digital_pdf_uses_its_text_layer(self):
        result = compute(LAB_PDF, "application/pdf")
        assert result["engine"] == "pdf_text"
        assert [t["text"] for t in result["tokens"]] == ["Hemoglobin", "9.1", "g/dL", "Sodium", "140", "mmol/L"]
        page = result["pages"][0]
        assert (page["width"], page["height"]) == (612, 792)
        assert page["image"].startswith(b"\x89PNG")
        x0, y0, x1, y1 = result["tokens"][0]["bbox"]
        assert 0.11 < x0 < 0.13 and 0.08 < y0 < 0.12  # x=72pt, top near y=700+12pt, top-left origin
        assert x0 < x1 and y0 < y1
        # the second line sits below the first
        assert result["tokens"][3]["bbox"][1] > result["tokens"][0]["bbox"][1]

    def test_scanned_pdf_is_left_to_ocr(self):
        assert engines.pdf_text(SCAN_PDF, "application/pdf") is None
        assert engines.pdf_text(b"not a pdf", "text/plain") is None


@REAL_CHAIN
class TesseractTests(SimpleTestCase):
    def ocr(self, words=(("Calcium", 40, 20, 100, 20),)):
        return (mock.patch("pytesseract.get_tesseract_version", return_value="5"),
                mock.patch("pytesseract.image_to_data", return_value=fake_tesseract(list(words))))

    def test_scan_falls_through_to_tesseract(self):
        version, data = self.ocr()
        with version, data:
            result = compute(SCAN_PDF, "application/pdf")
        assert result["engine"] == "tesseract"
        assert result["tokens"][0]["text"] == "Calcium"
        assert (result["pages"][0]["width"], result["pages"][0]["height"]) == (612, 792)  # PDF points kept

    def test_image_is_ocrd_with_normalized_boxes(self):
        version, data = self.ocr([("Calcium", 40, 20, 100, 20), ("", 0, 0, 0, 0)])
        with version, data:
            result = compute(png(400, 200), "image/png")
        assert result["engine"] == "tesseract"
        assert result["tokens"] == [{"page": 1, "text": "Calcium", "bbox": [0.1, 0.1, 0.35, 0.2]}]

    def test_passes_are_merged_and_a_word_read_twice_is_kept_once(self):
        layout = fake_tesseract([("Calcium", 40, 20, 100, 20)])
        sparse = fake_tesseract([("Ca1cium", 41, 20, 100, 20), ("9.1", 300, 20, 40, 20)])  # + a value layout missed
        sparse["conf"] = ["40", "90"]
        with mock.patch("pytesseract.get_tesseract_version", return_value="5"), \
                mock.patch("pytesseract.image_to_data", side_effect=[layout, sparse]) as data:
            result = compute(png(400, 200), "image/png")
        assert [c.kwargs["config"] for c in data.call_args_list] == ["--psm 3", "--psm 11"]
        assert [t["text"] for t in result["tokens"]] == ["Calcium", "9.1"]  # the more confident reading wins

    def test_a_more_confident_later_reading_replaces_the_first(self):
        merged = engines._merge_passes([
            [{"text": "Ca1cium", "conf": 40.0, "bbox": [0.1, 0.1, 0.35, 0.2]}],
            [{"text": "Calcium", "conf": 95.0, "bbox": [0.1, 0.1, 0.34, 0.2]}],
        ])
        assert [w["text"] for w in merged] == ["Calcium"]

    @staticmethod
    def word(text, conf, x0, x1, y0=0.1, y1=0.12):
        return {"text": text, "conf": conf, "bbox": [x0, y0, x1, y1]}

    def test_a_fragment_never_replaces_the_whole_word(self):
        """Review #154: "Proges" + "terone" from the second pass must not replace
        "Progesterone" — the name would no longer match."""
        merged = engines._merge_passes([
            [self.word("Progesterone", 60.0, 0.10, 0.34)],
            [self.word("Proges", 80.0, 0.10, 0.22), self.word("terone", 80.0, 0.22, 0.34)],
        ])
        assert [w["text"] for w in merged] == ["Progesterone"]

    def test_a_garbled_guess_yields_to_the_words_read_one_by_one(self):
        """Photo 09: the layout pass read "clonotypes detected" as one guess,
        "cenatbesceleced" at confidence 0; the sparse pass read both words (91, 96).
        The words replace the guess — the fact's name is "residual myeloma clonotypes"."""
        merged = engines._merge_passes([
            [self.word("myeloma", 90.0, 0.21, 0.26), self.word("cenatbesceleced", 0.0, 0.264, 0.398)],
            [self.word("clonotypes", 91.0, 0.268, 0.337), self.word("detected", 96.0, 0.341, 0.396)],
        ])
        assert [w["text"] for w in merged] == ["myeloma", "clonotypes", "detected"]

    def test_a_fragment_never_replaces_even_a_guess(self):
        """Review #156: the later words must cover the guess — "Proges" alone would
        leave the row without its name."""
        merged = engines._merge_passes([
            [self.word("Progesterone", 40.0, 0.10, 0.34)],
            [self.word("Proges", 70.0, 0.10, 0.22)],
        ])
        assert [w["text"] for w in merged] == ["Progesterone"]

    def test_a_word_found_inside_a_confident_joined_token_is_kept(self):
        """Review #156: "Glucose:95" read whole (conf 80); the sparse pass finds "95"
        inside it — that stays as a word of its own."""
        merged = engines._merge_passes([
            [self.word("Glucose:95", 80.0, 0.10, 0.30)],
            [self.word("Glucose:", 85.0, 0.10, 0.24), self.word("95", 90.0, 0.25, 0.30)],
        ])
        assert [w["text"] for w in merged] == ["Glucose:95", "95"]

    def test_a_stray_mark_does_not_block_a_better_reading(self):
        """Review #156: a "," read inside "Ca1cium" must not stop "Calcium" replacing
        it. The "," is judged on its own — a punctuation token, which matching skips."""
        merged = engines._merge_passes([
            [self.word("Ca1cium", 60.0, 0.10, 0.35)],
            [self.word("Calcium", 95.0, 0.10, 0.34), self.word(",", 70.0, 0.34, 0.35)],
        ])
        assert [w["text"] for w in merged] == ["Calcium", ","]

    def test_a_reading_running_into_the_next_word_does_not_repeat_it(self):
        """Review #156: one wide later word over a guess and the next word would
        replace the guess and repeat the next word's text."""
        merged = engines._merge_passes([
            [self.word("myel0ma", 30.0, 0.10, 0.20), self.word("clonotypes", 90.0, 0.22, 0.36)],
            [self.word("myeloma clonotypes", 60.0, 0.10, 0.30)],
        ])
        assert [w["text"] for w in merged] == ["myel0ma", "clonotypes"]

    def test_a_word_alone_on_its_line_keeps_reading_order(self):
        """Review #158: a value printed under its label and read only by the sparse
        pass went to the end of the page; it goes before the next word below it in
        its column, so "Height / 5 ft 8 in" still reads in order."""
        merged = engines._merge_passes([
            [self.word("Height", 90.0, 0.40, 0.46, 0.30, 0.32), self.word("Weight", 90.0, 0.40, 0.46, 0.40, 0.42),
             self.word("Footer", 90.0, 0.05, 0.12, 0.90, 0.92)],
            [self.word("5", 90.0, 0.40, 0.41, 0.33, 0.35), self.word("ft", 90.0, 0.42, 0.44, 0.33, 0.35)],
        ])
        assert [w["text"] for w in merged] == ["Height", "5", "ft", "Weight", "Footer"]

    def test_one_pass_keeps_its_own_overlapping_words(self):
        """Only later passes are deduplicated against earlier ones: two words one
        pass reads overlapping (a stamp over a value) both stay."""
        words = [self.word("47", 90.0, 0.10, 0.14), self.word("REVIEWED", 70.0, 0.09, 0.16)]
        assert engines._merge_passes([words]) == words

    def test_a_new_word_goes_after_its_left_neighbour(self):
        """A value only the second pass reads is placed in reading order, so a
        snippet "Calcium 9.1" is still a run of consecutive words."""
        from apps.documents.geometry.mapping import snippet_to_bbox

        merged = engines._merge_passes([
            [self.word("Calcium", 90.0, 0.10, 0.20), self.word("Sodium", 90.0, 0.10, 0.20, 0.20, 0.22)],
            [self.word("9.1", 90.0, 0.30, 0.34), self.word("mg/dL", 90.0, 0.40, 0.48)],
        ])
        assert [w["text"] for w in merged] == ["Calcium", "9.1", "mg/dL", "Sodium"]
        tokens = [{"page": 1, "text": w["text"], "bbox": w["bbox"]} for w in merged]
        assert snippet_to_bbox("Calcium 9.1", tokens) is not None

    @override_settings(GEOMETRY_TESSERACT_PASSES=[])
    def test_an_empty_passes_setting_still_reads_the_page(self):
        with mock.patch("pytesseract.get_tesseract_version", return_value="5"), \
                mock.patch("pytesseract.image_to_data", return_value=fake_tesseract([])) as data:
            compute(png(400, 200), "image/png")
        assert [c.kwargs["config"] for c in data.call_args_list] == ["--psm 3"]

    @override_settings(GEOMETRY_TESSERACT_PASSES=["--psm 6"])
    def test_passes_are_configurable(self):
        with mock.patch("pytesseract.get_tesseract_version", return_value="5"), \
                mock.patch("pytesseract.image_to_data", return_value=fake_tesseract([])) as data:
            compute(png(400, 200), "image/png")
        assert [c.kwargs["config"] for c in data.call_args_list] == ["--psm 6"]

    def test_no_tesseract_binary_means_no_geometry(self):
        import pytesseract

        with mock.patch("pytesseract.get_tesseract_version", side_effect=pytesseract.TesseractNotFoundError()):
            with pytest.raises(NoGeometry):
                compute(SCAN_PDF, "application/pdf")

    @pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract binary not installed")
    def test_real_tesseract_reads_an_image(self):
        image = Image.new("RGB", (900, 160), "white")
        ImageDraw.Draw(image).text((30, 40), "Hemoglobin 9.1 g/dL", fill="black",
                                   font=ImageFont.load_default(size=64))
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        result = compute(buf.getvalue(), "image/png")
        assert result["engine"] == "tesseract"
        assert any("hemoglobin" in t["text"].lower() for t in result["tokens"])


@REAL_CHAIN
class ChainTests(SimpleTestCase):
    def test_text_files_have_no_geometry(self):
        with pytest.raises(NoGeometry):
            compute(b"Sodium 140 mmol/L", "text/plain")

    def test_document_ai_only_when_configured(self):
        with mock.patch("apps.documents.geometry.docai.ocr") as docai_ocr:
            with mock.patch("pytesseract.get_tesseract_version", side_effect=OSError()):
                with pytest.raises(NoGeometry):
                    compute(SCAN_PDF, "application/pdf")
        docai_ocr.assert_not_called()

    @override_settings(DOCAI_ENABLED=True, DOCAI_PROCESSOR_ID="proc")
    def test_document_ai_last_when_configured(self):
        geometry = {"pages": [{"page": 1, "width": 1, "height": 1, "image": None, "image_mime": None}], "tokens": []}
        with mock.patch("apps.documents.geometry.docai.ocr", return_value=geometry) as docai_ocr:
            with mock.patch("pytesseract.get_tesseract_version", side_effect=OSError()):
                assert compute(SCAN_PDF, "application/pdf")["engine"] == "docai"
            assert compute(LAB_PDF, "application/pdf")["engine"] == "pdf_text"  # the text layer still wins
        assert docai_ocr.call_count == 1

    @override_settings(GEOMETRY_ENGINES=["tesseract"])
    def test_engine_order_is_configurable(self):
        with mock.patch("pytesseract.get_tesseract_version", side_effect=OSError()):
            with pytest.raises(NoGeometry):
                compute(LAB_PDF, "application/pdf")  # pdf_text not in the chain


@REAL_CHAIN
class GeometryServiceTests(TestCase):
    def upload(self, name, content, mime):
        from apps.documents.ingest import ingest_upload

        doc, _ = ingest_upload(SimpleUploadedFile(name, content, content_type=mime), "GEO")
        return doc

    def test_text_layer_geometry_boxes_a_staged_fact(self):
        from apps.documents.geometry.service import execute_geometry
        from apps.documents.models import ExtractionRecord, GeometryStatus

        doc = self.upload("labs.pdf", LAB_PDF, "application/pdf")
        fact = ExtractionRecord.objects.create(
            document=doc, extractor_key="lab_report", object_type="measurement", payload={},
            provenance={"snippet": "Sodium 140 mmol/L", "char_start": 0, "char_end": 0}, extractor_version_id=1)
        geom = execute_geometry(doc.id)
        assert (geom.status, geom.engine) == (GeometryStatus.READY, "pdf_text")
        assert geom.pages[0]["image_path"]
        fact.refresh_from_db()
        assert fact.provenance["bbox"]["page"] == 1

    def test_no_engine_is_unavailable_not_failed(self):
        from apps.documents.geometry.service import execute_geometry
        from apps.documents.models import GeometryStatus

        doc = self.upload("note.txt", b"Patient doing well.", "text/plain")
        geom = execute_geometry(doc.id)
        assert (geom.status, geom.engine, geom.pages) == (GeometryStatus.UNAVAILABLE, "", [])
        assert geom.errors == [{"code": "no_geometry_engine"}]
