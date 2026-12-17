import logging

from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.permissions import HasAnyRole, IsAdmin, IsReviewer
from apps.patients import directory
from apps.patients.directory import DirectoryError
from apps.patients.views import directory_error_response
from apps.pipeline.dispatch import dispatch_extract, dispatch_geometry
from apps.pipeline.models import ExtractionJob, JobStatus, Stage

from .ingest import IngestError, ingest_upload
from .models import DocumentGeometry, DocumentText, ExtractionStatus, GeometryStatus, SourceDocument
from .serializers import (
    DocumentGeometrySerializer,
    DocumentTextSerializer,
    ExtractionRecordSerializer,
    SourceDocumentSerializer,
)

logger = logging.getLogger("apps.documents")


def _busy_or_unparsed(doc):
    """A 409 for a reviewer-started job on a document that can't take one, else None."""
    if not hasattr(doc, "text"):
        return Response({"detail": "Parse the document first."}, status=status.HTTP_409_CONFLICT)
    if doc.jobs.filter(status__in=[JobStatus.QUEUED, JobStatus.RUNNING]).exists():
        return Response({"detail": "This document is already being processed."}, status=status.HTTP_409_CONFLICT)
    return None


def _start(job):
    """Dispatch a reviewer-started job; if dispatch itself fails (e.g. deployment
    mode with no worker), fail the job cleanly instead of 500-ing or orphaning it."""
    try:
        dispatch_extract(job.id)
    except Exception:
        logger.warning("pipeline: dispatch failed job=%s", job.id)  # safe code only, never PHI
        job.status, job.stage, job.progress = JobStatus.FAILED, Stage.DONE, 1.0
        job.errors = [{"code": "dispatch_failed"}]
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "stage", "progress", "errors", "finished_at", "updated_at"])
    job.refresh_from_db()
    return job


def _directory_patient(request):
    """The directory patient named by ``request.data["person_id"]``, looked up as
    the requesting admin — or the error ``Response`` to return."""
    try:
        person_id = int(str(request.data.get("person_id") or "").strip())
    except ValueError:
        person_id = 0
    if person_id <= 0:
        return Response({"detail": "person_id must be a positive integer."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        patient = directory.lookup(request.user, person_id)
    except DirectoryError as exc:
        return directory_error_response(exc)
    if patient is None:
        return Response({"detail": "No such patient in your directory."}, status=status.HTTP_400_BAD_REQUEST)
    return patient


class DocumentViewSet(mixins.DestroyModelMixin, viewsets.ReadOnlyModelViewSet):
    """List/retrieve documents; upload via POST; read parsed text via /text/;
    delete via DELETE (reviewer-gated)."""

    queryset = SourceDocument.objects.all().order_by("-created_at")
    serializer_class = SourceDocumentSerializer
    permission_classes = [HasAnyRole]

    def get_permissions(self):
        if self.action in ("verify", "unverify", "destroy", "geometry", "page_image", "extract_ad_hoc", "classify",
                           "retry"):
            return [IsReviewer()]
        if self.action == "patient":
            return [IsAdmin()]
        return super().get_permissions()

    def perform_destroy(self, instance):
        """Remove a document. Deletes the stored original from object storage
        (PHI hygiene — Django won't auto-delete a FileField) then the row, which
        cascades to text / classification / extractions / jobs (design §13)."""
        if instance.file:
            instance.file.delete(save=False)
        instance.delete()

    def get_queryset(self):
        from django.db.models import OuterRef, Subquery

        from apps.pipeline.models import ExtractionJob

        latest = ExtractionJob.objects.filter(document=OuterRef("pk")).order_by("-created_at")
        qs = (
            super()
            .get_queryset()
            .select_related("classification", "text")
            .annotate(
                job_status=Subquery(latest.values("status")[:1]),
                job_stage=Subquery(latest.values("stage")[:1]),
                job_updated_at=Subquery(latest.values("updated_at")[:1]),
            )
        )
        patient = self.request.query_params.get("patient_ref")
        if patient:
            qs = qs.filter(patient_ref=patient)
        status_filter = self.request.query_params.get("status")  # e.g. needs_classification (queue)
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs

    def create(self, request):
        """Upload a document (multipart: file, and patient_ref or person_id).
        Ingest, then dispatch the extract-document flow (which parses;
        classify/extract added in Phase 3/4).

        ``person_id`` (admins only) names a patient from the admin's directory
        (#31 Part B); it is confirmed with the directory before ingest, so a
        patient outside the admin's access can't be attached.

        Returns 201 for a new document, 200 when deduplicated to an existing one.
        With the `local` dispatch backend the flow runs synchronously, so the
        document is already parsed in the response; with `thread`/`deployment` it
        runs in the background and the client polls the job.
        """
        uploaded = request.FILES.get("file")
        patient_ref = request.data.get("patient_ref", "").strip()
        if uploaded is None:
            return Response({"detail": "file is required."}, status=status.HTTP_400_BAD_REQUEST)

        patient = None
        if str(request.data.get("person_id") or "").strip():
            if not request.user.is_admin:
                return Response({"detail": "Only admins can pick a directory patient."},
                                status=status.HTTP_403_FORBIDDEN)
            patient = _directory_patient(request)
            if isinstance(patient, Response):
                return patient

        try:
            doc, created = ingest_upload(uploaded, patient_ref, author=request.user, patient=patient)
        except IngestError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if created:
            job = ExtractionJob.objects.create(document=doc)
            try:
                dispatch_extract(job.id)
            except Exception:
                # e.g. deployment mode with no worker/server — mark the job failed,
                # don't 500 the upload or orphan a queued job. Safe code only, never PHI.
                logger.warning("pipeline: dispatch failed job=%s", job.id)
                job.status = JobStatus.FAILED
                job.stage = Stage.DONE
                job.progress = 1.0
                job.errors = [{"code": "dispatch_failed"}]
                job.finished_at = timezone.now()
                job.save(
                    update_fields=["status", "stage", "progress", "errors", "finished_at", "updated_at"]
                )
            doc.refresh_from_db()
            job_id = job.id
        else:
            latest = doc.jobs.order_by("-created_at").first()
            job_id = latest.id if latest else None

        data = SourceDocumentSerializer(doc).data
        data["deduplicated"] = not created
        data["job_id"] = job_id
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def patient(self, request, pk=None):
        """Assign the document to a directory patient (admin-gated, #31 Part B):
        ``{person_id}``, confirmed with the admin's directory. Not once verified —
        the reviewed facts were approved for the current patient."""
        doc = self.get_object()
        if doc.verified_at is not None:
            return Response({"detail": "Unverify the document before changing its patient."},
                            status=status.HTTP_409_CONFLICT)
        patient = _directory_patient(request)
        if isinstance(patient, Response):
            return patient
        clash = (SourceDocument.objects.filter(patient_ref=patient["patient_ref"], sha256=doc.sha256)
                 .exclude(pk=doc.pk).first())
        if clash is not None:
            return Response({"detail": f"This patient already has this document (doc#{clash.pk})."},
                            status=status.HTTP_409_CONFLICT)
        doc.link_patient(patient, by=request.user)
        doc.save(update_fields=["patient_ref", "person_id", "patient_name",
                                "patient_linked_by", "patient_linked_at", "updated_at"])
        logger.info("documents: patient linked doc=%s person=%s", doc.id, doc.person_id)
        return Response(SourceDocumentSerializer(self.get_queryset().get(pk=doc.pk)).data)

    @action(detail=True, methods=["post"], url_path="extract-ad-hoc")
    def extract_ad_hoc(self, request, pk=None):
        """Extract this document for the object types a reviewer picks (#114,
        alignment §6.2): ``{object_types: [...]}``. No authored extractor — the run
        pins a transient version on the system-owned ``ad_hoc`` definition and is
        a normal job; its facts join this document's review queue. Earlier facts
        are untouched. Returns the job (202) for polling."""
        from apps.pipeline.serializers import ExtractionJobSerializer
        from apps.prompts.adhoc import AdHocSelectionError, ad_hoc_version

        doc = self.get_object()
        refusal = _busy_or_unparsed(doc)
        if refusal:
            return refusal
        try:
            version = ad_hoc_version(request.data.get("object_types"), user=request.user)
        except AdHocSelectionError as exc:
            return Response({"detail": "; ".join(f.message for f in exc.findings),
                             "findings": [{"code": f.code, "message": f.message} for f in exc.findings]},
                            status=status.HTTP_400_BAD_REQUEST)

        job = ExtractionJob.objects.create(document=doc, ad_hoc_version=version, requested_by=request.user)
        return Response(ExtractionJobSerializer(_start(job)).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["post"])
    def classify(self, request, pk=None):
        """"Classify now" (reviewer): classify this parsed document and run the
        extractors it routes to — for documents waiting in needs_classification
        (the classifier couldn't route them, a prompt changed since, or
        PIPELINE_AUTO_CLASSIFY is off). Re-running replaces
        the routed extractors' facts, so a verified document is refused (unverify
        first). Returns the job (202) for polling."""
        from apps.pipeline.serializers import ExtractionJobSerializer

        doc = self.get_object()
        refusal = _busy_or_unparsed(doc)
        if refusal:
            return refusal
        if doc.verified_at is not None:
            return Response({"detail": "Unverify the document before classifying it again."},
                            status=status.HTTP_409_CONFLICT)
        job = ExtractionJob.objects.create(document=doc, classify_requested=True, requested_by=request.user)
        return Response(ExtractionJobSerializer(_start(job)).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        """Retry (reviewer): run a document's failed or stalled latest job again
        (stalled: in flight but untouched for PIPELINE_STALE_MINUTES — its thread
        died; it is failed first). Same kind of job once parsed, else the full
        pipeline (service.retry_document). A verified document is refused
        (unverify first). Returns the new job (202)."""
        from apps.pipeline.serializers import ExtractionJobSerializer
        from apps.pipeline.service import retry_document

        doc = self.get_object()
        if doc.verified_at is not None:
            return Response({"detail": "Unverify the document before running it again."},
                            status=status.HTTP_409_CONFLICT)
        try:
            job = retry_document(doc, requested_by=request.user)
        except ValueError:
            return Response({"detail": "Only a failed or stalled job can be retried."},
                            status=status.HTTP_409_CONFLICT)
        return Response(ExtractionJobSerializer(_start(job)).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["get"])
    def text(self, request, pk=None):
        doc = self.get_object()
        try:
            return Response(DocumentTextSerializer(doc.text).data)
        except DocumentText.DoesNotExist:
            return Response({"detail": "No parsed text for this document."}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=["get"])
    def extractions(self, request, pk=None):
        from .review import review_order

        doc = self.get_object()
        return Response(ExtractionRecordSerializer(review_order(doc.extractions.all()), many=True).data)

    @action(detail=True, methods=["get", "post"])
    def geometry(self, request, pk=None):
        """Reviewer-gated geometry for the overlay (#69). POST computes on-demand
        (via the engine) unless already ready; GET returns the current status for
        polling. Facts' provenance.bbox is populated when it becomes ready (#68)."""
        doc = self.get_object()
        geom, _ = DocumentGeometry.objects.get_or_create(document=doc)

        if request.method == "POST" and geom.status != GeometryStatus.READY:
            geom.status = GeometryStatus.PENDING
            geom.errors = []
            geom.save(update_fields=["status", "errors", "updated_at"])
            try:
                dispatch_geometry(doc.id)  # local runs inline → ready; deployment/thread → poll
            except Exception:
                # e.g. deployment mode with no worker — fail cleanly, don't 500.
                logger.warning("geometry: dispatch failed doc=%s", doc.id)  # safe code only
                geom.status = GeometryStatus.FAILED
                geom.errors = [{"code": "dispatch_failed"}]
                geom.save(update_fields=["status", "errors", "updated_at"])
            geom.refresh_from_db()

        return Response(DocumentGeometrySerializer(geom).data)

    @action(detail=True, methods=["get"], url_path=r"pages/(?P<page>\d+)/image")
    def page_image(self, request, pk=None, page=None):
        """Stream a cached page image (reviewer-gated, #69)."""
        from django.core.files.storage import default_storage
        from django.http import FileResponse

        doc = self.get_object()
        geom = DocumentGeometry.objects.filter(document=doc).first()
        pg = next((p for p in (geom.pages if geom else []) if str(p.get("page")) == str(page)), None)
        if not pg or not pg.get("image_path") or not default_storage.exists(pg["image_path"]):
            return Response({"detail": "no image for this page."}, status=status.HTTP_404_NOT_FOUND)
        return FileResponse(default_storage.open(pg["image_path"], "rb"), content_type=pg.get("image_mime") or "image/png")

    @action(detail=True, methods=["get"])
    def file(self, request, pk=None):
        """Stream the original uploaded document (PDF/image/etc.) for inline preview.
        Same access level as the parsed `text` (authenticated); PHI stays behind auth."""
        from django.http import FileResponse

        doc = self.get_object()
        if not doc.file:
            return Response({"detail": "no original file."}, status=status.HTTP_404_NOT_FOUND)
        resp = FileResponse(doc.file.open("rb"), content_type=doc.mime or "application/octet-stream")
        resp["Content-Disposition"] = f'inline; filename="{doc.original_filename or f"doc-{doc.id}"}"'
        return resp

    @action(detail=True, methods=["get"])
    def preview(self, request, pk=None):
        """The original as an HTML page for the Document view, for the types a
        browser can't show itself (DOCX, XLSX, Markdown, text). Returned as JSON;
        the SPA renders it in a script-less sandboxed iframe (preview.py)."""
        from .preview import PreviewTooLarge, render_preview, supports

        doc = self.get_object()
        if not supports(doc.mime):
            return Response({"detail": "No preview for this type.", "code": "unsupported"},
                            status=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)
        if not doc.file:
            return Response({"detail": "no original file."}, status=status.HTTP_404_NOT_FOUND)
        try:
            with doc.file.open("rb") as f:
                page = render_preview(f.read(), doc.mime)
        except PreviewTooLarge:
            return Response({"detail": "The file is too large to preview.", "code": "too_large"},
                            status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except Exception:
            logger.warning("preview: render failed doc=%s", doc.id)  # safe code only, never PHI
            return Response({"detail": "The file couldn't be previewed.", "code": "preview_failed"},
                            status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response({"mime": doc.mime, "html": page})

    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        """Mark a document verified (design §6). Gated: every fact must be resolved
        (approved/rejected) — no staged or flagged extractions may remain."""
        doc = self.get_object()
        if doc.extractions.filter(status__in=[ExtractionStatus.STAGED, ExtractionStatus.FLAGGED]).exists():
            return Response(
                {"detail": "Resolve all staged/flagged facts before verifying."},
                status=status.HTTP_409_CONFLICT,
            )
        category = request.data.get("category", "")
        if category:
            doc.category = category
        doc.verified_at = timezone.now()
        doc.verified_by = request.user if request.user.is_authenticated else None
        doc.save(update_fields=["category", "verified_at", "verified_by", "updated_at"])
        return Response(SourceDocumentSerializer(doc).data)

    @action(detail=True, methods=["post"])
    def unverify(self, request, pk=None):
        """Undo verification (design §6) — clears the verified stamp so the
        reviewer can revise facts and re-verify. No gate."""
        doc = self.get_object()
        doc.verified_at = None
        doc.verified_by = None
        doc.save(update_fields=["verified_at", "verified_by", "updated_at"])
        return Response(SourceDocumentSerializer(doc).data)
