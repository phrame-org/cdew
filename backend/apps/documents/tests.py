import base64
import io
import shutil
import unittest
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import Identity
from apps.documents.ingest import sniff_mime
from apps.documents.models import DocumentStatus, SourceDocument

# 1x1 transparent PNG (valid PNG magic signature).
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _xlsx_bytes() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws["A1"], ws["B1"] = "Sodium", 140
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _docx_bytes(text: str) -> bytes:
    """A minimal valid DOCX (one paragraph), built without python-docx."""
    import zipfile

    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8"?><w:document '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
        ),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


class DocumentUploadTests(APITestCase):
    def setUp(self):
        from apps.accounts.models import Role, RoleAssignment

        self.identity = Identity.objects.create(issuer="urn:local", sub="u1", email="cdm@x.org")
        # CDM staff: any CDEW role opens document data (design §11; role-less → 403).
        RoleAssignment.objects.create(identity=self.identity, role=Role.REVIEWER)
        token = RefreshToken.for_user(self.identity).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _upload(self, name, content, ctype, patient="P1"):
        f = SimpleUploadedFile(name, content, content_type=ctype)
        return self.client.post("/api/v1/documents/", {"file": f, "patient_ref": patient}, format="multipart")

    def test_upload_requires_auth(self):
        self.client.credentials()  # drop token
        r = self._upload("a.txt", b"hello world text", "text/plain")
        assert r.status_code == 401

    def test_txt_upload_parses_text(self):
        r = self._upload("labs.txt", b"Hemoglobin 9.1 g/dL (Low)\nPatient stable.", "text/plain")
        assert r.status_code == 201, r.content
        assert r.json()["has_text"] is True  # status advances past parsed once classified
        doc_id = r.json()["id"]
        t = self.client.get(f"/api/v1/documents/{doc_id}/text/")
        assert t.status_code == 200
        assert "Hemoglobin" in t.json()["content"]
        assert t.json()["pages"][0]["char_end"] == t.json()["char_len"]

    def test_file_endpoint_streams_original(self):
        r = self._upload("orig.txt", b"raw original bytes", "text/plain")
        doc_id = r.json()["id"]
        f = self.client.get(f"/api/v1/documents/{doc_id}/file/")
        assert f.status_code == 200
        assert f["Content-Type"].startswith("text/plain")
        assert b"".join(f.streaming_content) == b"raw original bytes"

    def test_preview_renders_text_escaped(self):
        doc_id = self._upload("n.txt", b"Hb <b>9.1</b> & low", "text/plain").json()["id"]
        r = self.client.get(f"/api/v1/documents/{doc_id}/preview/")
        assert r.status_code == 200
        assert "Hb &lt;b&gt;9.1&lt;/b&gt; &amp; low" in r.json()["html"]

    def test_preview_renders_markdown_without_raw_html(self):
        md = b"# Labs\n\n| Test | Value |\n|---|---|\n| Na | 140 |\n\n<script>alert(1)</script>\n"
        doc_id = self._upload("n.md", md, "text/markdown").json()["id"]
        page = self.client.get(f"/api/v1/documents/{doc_id}/preview/").json()["html"]
        assert "<h1>Labs</h1>" in page and "<td>140</td>" in page
        assert "<script>" not in page and "&lt;script&gt;" in page

    def test_preview_renders_xlsx_as_a_table(self):
        doc_id = self._upload(
            "t.xlsx", _xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ).json()["id"]
        page = self.client.get(f"/api/v1/documents/{doc_id}/preview/").json()["html"]
        assert "<td>Sodium</td>" in page and '<td class="num">140</td>' in page

    def test_preview_renders_docx(self):
        doc_id = self._upload(
            "n.docx", _docx_bytes("Progress note: stable."),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ).json()["id"]
        r = self.client.get(f"/api/v1/documents/{doc_id}/preview/")
        assert r.status_code == 200, r.content
        assert "Progress note: stable." in r.json()["html"]

    def test_preview_rejects_pdf_and_images(self):
        doc_id = self._upload("p.png", _PNG, "image/png").json()["id"]
        assert self.client.get(f"/api/v1/documents/{doc_id}/preview/").status_code == 415

    def test_preview_of_a_broken_file_fails_cleanly(self):
        from apps.documents.preview import XLSX

        doc_id = self._upload("t.txt", b"not a workbook", "text/plain").json()["id"]
        SourceDocument.objects.filter(id=doc_id).update(mime=XLSX)
        r = self.client.get(f"/api/v1/documents/{doc_id}/preview/")
        assert r.status_code == 422 and r.json()["code"] == "preview_failed"

    def test_preview_requires_auth(self):
        doc_id = self._upload("orig.txt", b"x", "text/plain").json()["id"]
        self.client.credentials()
        assert self.client.get(f"/api/v1/documents/{doc_id}/preview/").status_code == 401

    def test_list_includes_latest_job_stage(self):
        self._upload("j.txt", b"Hemoglobin 9.1 g/dL", "text/plain")
        results = self.client.get("/api/v1/documents/").json()["results"]
        job = results[0]["job"]
        assert job is not None and "status" in job and "stage" in job

    def test_file_endpoint_requires_auth(self):
        doc_id = self._upload("orig.txt", b"x", "text/plain").json()["id"]
        self.client.credentials()  # drop token
        assert self.client.get(f"/api/v1/documents/{doc_id}/file/").status_code == 401

    def test_xlsx_upload_parses_cells(self):
        r = self._upload(
            "sheet.xlsx", _xlsx_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        assert r.status_code == 201, r.content
        doc_id = r.json()["id"]
        content = self.client.get(f"/api/v1/documents/{doc_id}/text/").json()["content"]
        assert "Sodium" in content

    def test_dedup_same_bytes_same_patient(self):
        payload = b"Sodium 140 mmol/L reference range."
        r1 = self._upload("a.txt", payload, "text/plain", patient="P9")
        r2 = self._upload("a-again.txt", payload, "text/plain", patient="P9")
        assert r1.status_code == 201 and r1.json()["deduplicated"] is False
        assert r2.status_code == 200 and r2.json()["deduplicated"] is True
        assert r1.json()["id"] == r2.json()["id"]
        assert SourceDocument.objects.filter(patient_ref="P9").count() == 1

    def test_same_bytes_different_patient_not_deduped(self):
        payload = b"Calcium 9.5 mg/dL within range."
        self._upload("a.txt", payload, "text/plain", patient="A")
        r2 = self._upload("a.txt", payload, "text/plain", patient="B")
        assert r2.status_code == 201
        assert SourceDocument.objects.filter(sha256=r2.json()["sha256"]).count() == 2

    def test_mime_sniff_beats_extension(self):
        # PNG bytes named .pdf must be detected as image/png, not trusted as pdf.
        r = self._upload("evil.pdf", _PNG, "application/pdf")
        assert r.status_code == 201, r.content
        assert r.json()["mime"] == "image/png"

    def test_image_with_no_text_flags_for_classification(self):
        r = self._upload("scan.png", _PNG, "image/png")
        assert r.status_code == 201
        assert r.json()["status"] == DocumentStatus.NEEDS_CLASSIFICATION

    def test_scan_is_ocrd_with_a_span_per_page(self):
        # G1: no text layer → OCR at parse; each page keeps its own char span.
        scan = _PNG + b"FAKE-OCR:  Page one: Hemoglobin 9.1 g/dL \fPage two: Platelets 140 K/uL"
        r = self._upload("scan.png", scan, "image/png")
        assert r.status_code == 201, r.content
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert t["content"] == "Page one: Hemoglobin 9.1 g/dL\n\nPage two: Platelets 140 K/uL"
        assert t["parser"] == "tesseract"
        p1, p2 = t["pages"]
        assert t["content"][p1["char_start"]:p1["char_end"]] == "Page one: Hemoglobin 9.1 g/dL"
        assert t["content"][p2["char_start"]:p2["char_end"]] == "Page two: Platelets 140 K/uL"
        assert p2["char_end"] == t["char_len"]

    @override_settings(PARSE_OCR_ENABLED=False)
    def test_scan_without_ocr_goes_to_the_queue(self):
        r = self._upload("scan.png", _PNG + b"FAKE-OCR:Hemoglobin 9.1 g/dL low", "image/png")
        assert r.json()["status"] == DocumentStatus.NEEDS_CLASSIFICATION
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert (t["parser"], t["content"]) == ("markitdown", "")

    def test_text_document_is_never_ocrd(self):
        # OCR is only the fallback for a PDF/image; a short text file stays short.
        r = self._upload("n.txt", b"FAKE-OCR:Hemoglobin 9.1 g/dL low", "text/plain")
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert t["parser"] == "markitdown"

    def test_image_metadata_text_does_not_block_ocr(self):
        # markitdown may emit EXIF metadata for an image (exiftool installed); that
        # isn't the page's content, so the image is still OCR'd.
        meta = ("ImageSize: 1x1\nMIMEType: image/png\nBitDepth: 8", True)
        with patch("apps.documents.parsing._extract_text", return_value=meta):
            r = self._upload("photo.png", _PNG + b"FAKE-OCR:Hemoglobin 9.1 g/dL low value", "image/png")
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert (t["parser"], t["content"]) == ("tesseract", "Hemoglobin 9.1 g/dL low value")

    def test_pdf_with_a_thin_text_layer_is_ocrd(self):
        # A 5-page scan whose only text layer is a stamp: too thin per page → OCR.
        stamp = ("Received by fax 2026-12-01", True)
        with patch("apps.documents.parsing._extract_text", return_value=stamp), \
             patch("apps.documents.parsing._pdf_page_count", return_value=5):
            r = self._upload("scan.pdf", b"%PDF-1.4\nFAKE-OCR:Hemoglobin 9.1 g/dL low value", "application/pdf")
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert t["parser"] == "tesseract"

    def test_pdf_with_a_real_text_layer_is_not_ocrd(self):
        body = ("Hemoglobin 9.1 g/dL (L) Platelets 140 K/uL Creatinine 1.6 mg/dL (H)", True)
        with patch("apps.documents.parsing._extract_text", return_value=body), \
             patch("apps.documents.parsing._pdf_page_count", return_value=1):
            r = self._upload("labs.pdf", b"%PDF-1.4\nFAKE-OCR:something else entirely", "application/pdf")
        t = self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()
        assert (t["parser"], t["content"]) == ("markitdown", body[0])

    def _text(self, r):
        return self.client.get(f"/api/v1/documents/{r.json()['id']}/text/").json()

    def test_model_transcription_wins_over_tesseract(self):
        scan = _PNG + b"FAKE-LLM:Hemoglobin 9.1 g/dL\fPlatelets 140 K/uL FAKE-OCR:Hem0globin 91 g/dL junk"
        t = self._text(self._upload("scan.png", scan, "image/png"))
        assert t["parser"] == "llm:gemini-2.5-flash"
        assert t["content"] == "Hemoglobin 9.1 g/dL\n\nPlatelets 140 K/uL"
        assert len(t["pages"]) == 2

    @override_settings(PARSE_TRANSCRIBE_FN="")
    def test_model_failure_falls_back_to_tesseract(self):
        scan = _PNG + b"FAKE-OCR:Hemoglobin 9.1 g/dL low value"
        with patch("apps.prompts.agents.transcribe_pages", side_effect=RuntimeError("quota")):
            t = self._text(self._upload("scan.png", scan, "image/png"))
        assert (t["parser"], t["content"]) == ("tesseract", "Hemoglobin 9.1 g/dL low value")

    @override_settings(PARSE_OCR_ENGINES=["tesseract"])
    def test_engine_order_is_configurable(self):
        scan = _PNG + b"FAKE-LLM:Hemoglobin 9.1 g/dL model FAKE-OCR:Hemoglobin 9.1 g/dL tesseract"
        assert self._text(self._upload("scan.png", scan, "image/png"))["parser"] == "tesseract"

    def test_unsupported_type_rejected(self):
        r = self._upload("x.bin", b"\x00\x01\x02not a real document\x03", "application/octet-stream")
        assert r.status_code == 400

    def test_phi_text_not_in_logs(self):
        with self.assertLogs("apps.documents", level="INFO") as cm:
            self._upload("labs.txt", b"Hemoglobin 9.1 g/dL SECRETVALUE42", "text/plain")
        joined = "\n".join(cm.output)
        assert "SECRETVALUE42" not in joined


@override_settings(PARSE_OCR_FN="", PARSE_OCR_MAX_PAGES=2)
class OcrPagesBoundaryTests(SimpleTestCase):
    """``ocr_pages`` with Tesseract mocked: per-page failures and the page cap."""

    def _run(self, texts):
        pages = iter([(1, "img1", None), (2, "img2", None), (3, "img3", None)])
        rendered = []

        def page_images(content, mime):
            for p in pages:
                rendered.append(p[0])
                yield p

        with patch("pytesseract.get_tesseract_version"), \
             patch("pytesseract.image_to_string", side_effect=texts), \
             patch("apps.documents.geometry.engines.page_images", page_images):
            from apps.documents.parsing import ocr_pages

            return ocr_pages(b"x", "application/pdf"), rendered

    def test_a_failed_page_reads_empty_and_the_rest_survive(self):
        pages, _ = self._run([RuntimeError("Tesseract process timeout"), "page two"])
        assert pages == ["", "page two"]

    def test_stops_at_the_cap_without_rendering_past_it(self):
        pages, rendered = self._run(["one", "two", "three"])
        assert pages == ["one", "two"] and rendered == [1, 2]


@unittest.skipUnless(shutil.which("tesseract"), "tesseract binary not installed")
class RealTesseractParseTests(SimpleTestCase):
    """The real OCR boundary on a rendered image (runs where Tesseract exists)."""

    @override_settings(PARSE_OCR_FN="")
    def test_reads_a_rendered_line(self):
        from PIL import Image, ImageDraw, ImageFont

        from apps.documents.parsing import ocr_pages

        image = Image.new("RGB", (1400, 200), "white")
        ImageDraw.Draw(image).text((40, 60), "Hemoglobin 9.1 g/dL", fill="black",
                                   font=ImageFont.load_default(size=64))
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        (page,) = ocr_pages(buf.getvalue(), "image/png")
        assert "Hemoglobin" in page and "9.1" in page


class SniffMimeUnitTests(APITestCase):
    def test_png_detected_from_bytes(self):
        assert sniff_mime(_PNG, "whatever.pdf") == "image/png"

    def test_markdown_by_extension(self):
        assert sniff_mime(b"# Title\n\nbody", "notes.md") == "text/markdown"

    def test_xlsx_disambiguated_from_zip(self):
        assert sniff_mime(_xlsx_bytes(), "s.xlsx").endswith("spreadsheetml.sheet")


class DocumentDeleteTests(APITestCase):
    """DELETE /documents/{id}/ — reviewer-gated, cascades (design §13)."""

    def setUp(self):
        from apps.accounts.models import Role, RoleAssignment

        self.reviewer = Identity.objects.create(issuer="urn:local", sub="rev", email="rev@x.org")
        RoleAssignment.objects.create(identity=self.reviewer, role=Role.REVIEWER)
        # Staff without the reviewer role (can upload, can't delete).
        self.plain = Identity.objects.create(issuer="urn:local", sub="plain", email="plain@x.org")
        RoleAssignment.objects.create(identity=self.plain, role=Role.PROMPT_AUTHOR)

    def _auth(self, identity):
        token = RefreshToken.for_user(identity).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _make_doc(self):
        self._auth(self.plain)  # upload needs a CDEW role, not specifically reviewer
        f = SimpleUploadedFile("labs.txt", b"Hemoglobin 9.1 g/dL", content_type="text/plain")
        r = self.client.post("/api/v1/documents/", {"file": f, "patient_ref": "P9"}, format="multipart")
        assert r.status_code == 201, r.content
        return r.json()["id"]

    def test_non_reviewer_cannot_delete(self):
        doc_id = self._make_doc()
        self._auth(self.plain)
        r = self.client.delete(f"/api/v1/documents/{doc_id}/")
        assert r.status_code == 403
        assert SourceDocument.objects.filter(id=doc_id).exists()

    def test_reviewer_deletes_and_cascades(self):
        from apps.documents.models import DocumentText

        doc_id = self._make_doc()
        assert DocumentText.objects.filter(document_id=doc_id).exists()
        self._auth(self.reviewer)
        r = self.client.delete(f"/api/v1/documents/{doc_id}/")
        assert r.status_code == 204, r.content
        assert not SourceDocument.objects.filter(id=doc_id).exists()
        assert not DocumentText.objects.filter(document_id=doc_id).exists()  # cascaded
