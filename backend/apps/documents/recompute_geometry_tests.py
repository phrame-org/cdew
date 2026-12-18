"""manage.py recompute_geometry — refresh cached geometry and fact boxes with the
current engines and mapping. Test settings point GEOMETRY_OCR_FN at a double
that tokenizes the uploaded text, so "OCR" is hermetic."""
from io import StringIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase

from apps.documents.ingest import ingest_upload
from apps.documents.models import DocumentGeometry, ExtractionRecord, ExtractionStatus, GeometryStatus


def upload(text: bytes, ref: str):
    doc, _ = ingest_upload(SimpleUploadedFile(f"{ref}.txt", text, content_type="text/plain"), ref)
    return doc


def fact(doc, snippet):
    return ExtractionRecord.objects.create(
        document=doc, extractor_key="lab_report", domain="labs", payload={},
        provenance={"snippet": snippet, "bbox": None}, extractor_version_id=1, status=ExtractionStatus.STAGED)


def run(*args) -> str:
    out = StringIO()
    call_command("recompute_geometry", *args, stdout=out)
    return out.getvalue()


class RecomputeGeometryTests(TestCase):
    def test_recomputes_a_documents_geometry_and_boxes(self):
        doc = upload(b"Sodium 140 mmol/L", "RG1")
        rec = fact(doc, "Sodium 140")
        # Stale cache: geometry from an older engine, and a fact with no box.
        DocumentGeometry.objects.create(document=doc, status=GeometryStatus.READY, engine="old",
                                        tokens=[{"page": 1, "text": "x", "bbox": [0, 0, 0.1, 0.1]}])
        out = run("--doc", str(doc.id))
        geom = DocumentGeometry.objects.get(document=doc)
        assert (geom.status, geom.engine) == (GeometryStatus.READY, "test")
        assert [t["text"] for t in geom.tokens] == ["Sodium", "140", "mmol/L"]
        rec.refresh_from_db()
        assert rec.provenance["bbox"] is not None
        assert f"doc {doc.id}: ready engine=test boxed=1/1" in out

    def test_all_means_every_document_that_has_geometry(self):
        seen, unseen = upload(b"Calcium 9.4 mg/dL", "RG2"), upload(b"Potassium 4.1", "RG3")
        DocumentGeometry.objects.create(document=seen, status=GeometryStatus.READY, engine="old")
        out = run("--all")
        assert f"doc {seen.id}:" in out
        assert f"doc {unseen.id}:" not in out  # never opened: computed on demand, with the current code
        assert not DocumentGeometry.objects.filter(document=unseen).exists()

    def test_remap_only_reboxes_from_stored_words_without_ocr(self):
        doc = upload(b"ignored", "RG4")
        rec = fact(doc, "Sodium 140")
        tokens = [{"page": 1, "text": w, "bbox": [0.1 * i, 0.1, 0.1 * i + 0.08, 0.12]}
                  for i, w in enumerate(["Sodium", "140"])]
        DocumentGeometry.objects.create(document=doc, status=GeometryStatus.READY, engine="tesseract", tokens=tokens)
        out = run("--doc", str(doc.id), "--remap-only")
        geom = DocumentGeometry.objects.get(document=doc)
        assert geom.engine == "tesseract" and geom.tokens == tokens  # OCR not rerun
        rec.refresh_from_db()
        assert rec.provenance["bbox"]["rects"] == [t["bbox"] for t in tokens]
        assert "1 document(s) re-mapped" in out

    def test_remap_only_skips_a_document_without_ready_geometry(self):
        doc = upload(b"Sodium 140", "RG5")
        assert "skipped" in run("--doc", str(doc.id), "--remap-only")

    def test_an_unknown_document_is_an_error(self):
        with pytest.raises(CommandError, match="no such document: 999999"):
            run("--doc", "999999")

    def test_doc_or_all_is_required(self):
        with pytest.raises(CommandError):
            run()

    def test_never_prints_document_text(self):
        doc = upload(b"Sodium 140 mmol/L", "RG6")
        fact(doc, "Sodium 140")
        assert "Sodium" not in run("--doc", str(doc.id))
