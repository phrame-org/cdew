"""Jobs never stay in flight forever: a crashed flow thread is recovered, and a
failed or stalled job can be retried (thread dispatch on staging)."""
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import Identity, Role, RoleAssignment
from apps.documents.ingest import ingest_upload
from apps.pipeline.dispatch import _run_flow
from apps.pipeline.models import ExtractionJob, JobStatus
from apps.pipeline.service import recover_crashed_flow


def _doc(name="labs.txt", content=b"Hemoglobin 9.1 g/dL low value here.", patient="P1"):
    doc, _ = ingest_upload(SimpleUploadedFile(name, content, content_type="text/plain"), patient)
    return doc


def _crashing_flows():
    def extract_document(job_id):
        raise RuntimeError("ephemeral Prefect API not ready")

    return patch.dict(sys.modules, {"apps.pipeline.flows": SimpleNamespace(extract_document=extract_document)})


class CrashedFlowRecoveryTests(TestCase):
    def test_a_flow_that_never_started_runs_without_prefect(self):
        job = ExtractionJob.objects.create(document=_doc())
        with _crashing_flows():
            _run_flow(job.id)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED and job.started_at is not None

    def test_a_flow_that_crashed_mid_run_is_failed(self):
        job = ExtractionJob.objects.create(document=_doc(), status=JobStatus.RUNNING, started_at=timezone.now())
        recover_crashed_flow(job.id)
        job.refresh_from_db()
        assert (job.status, job.errors) == (JobStatus.FAILED, [{"code": "flow_crashed"}])

    def test_a_dry_run_whose_flow_never_started_runs_without_prefect(self):
        from apps.pipeline.dispatch import _run_dry_run_flow
        from apps.pipeline.models import DryRunJob
        from apps.prompts.models import PromptDefinition

        lab = PromptDefinition.objects.get(key="lab_report")
        job = DryRunJob.objects.create(version=lab.active_version)

        def dry_run_flow(job_id):
            raise RuntimeError("ephemeral Prefect API not ready")

        with patch.dict(sys.modules, {"apps.pipeline.flows": SimpleNamespace(dry_run_flow=dry_run_flow)}):
            _run_dry_run_flow(job.id)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED

    def test_geometry_whose_flow_crashed_still_ends(self):
        from apps.documents.models import DocumentGeometry, GeometryStatus
        from apps.pipeline.dispatch import _run_geometry_flow

        doc = _doc()
        DocumentGeometry.objects.create(document=doc, status=GeometryStatus.PENDING)

        def geometry_flow(doc_id):
            raise RuntimeError("ephemeral Prefect API not ready")

        with patch.dict(sys.modules, {"apps.pipeline.flows": SimpleNamespace(geometry_flow=geometry_flow)}):
            _run_geometry_flow(doc.id)
        assert DocumentGeometry.objects.get(document=doc).status != GeometryStatus.PENDING

    def test_a_finished_job_is_left_alone(self):
        job = ExtractionJob.objects.create(document=_doc(), status=JobStatus.COMPLETED)
        recover_crashed_flow(job.id)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED and job.errors == []


class RetryEndpointTests(APITestCase):
    def setUp(self):
        self.reviewer = Identity.objects.create(issuer="urn:local", sub="r", email="r@x.org")
        RoleAssignment.objects.create(identity=self.reviewer, role=Role.REVIEWER)
        self._as(self.reviewer)

    def _as(self, identity):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(identity).access_token}")

    def _retry(self, doc):
        return self.client.post(f"/api/v1/documents/{doc.id}/retry/")

    def _job(self, doc, status, minutes_ago=0):
        job = ExtractionJob.objects.create(document=doc, status=status)
        ExtractionJob.objects.filter(id=job.id).update(updated_at=timezone.now() - timedelta(minutes=minutes_ago))
        return job

    def test_a_failed_job_is_retried_end_to_end(self):
        doc = _doc()
        self._job(doc, JobStatus.FAILED)
        r = self._retry(doc)
        assert r.status_code == 202, r.content
        assert r.json()["status"] == JobStatus.COMPLETED  # local dispatch runs inline
        assert doc.jobs.count() == 2

    def test_a_stalled_job_is_failed_then_retried_and_flagged_in_the_list(self):
        doc = _doc()
        stuck = self._job(doc, JobStatus.QUEUED, minutes_ago=30)
        row = next(d for d in self.client.get("/api/v1/documents/").json()["results"] if d["id"] == doc.id)
        assert row["job"] == {"status": "queued", "stage": "ingest", "stalled": True}
        assert self._retry(doc).status_code == 202
        stuck.refresh_from_db()
        assert (stuck.status, stuck.errors) == (JobStatus.FAILED, [{"code": "stalled"}])

    def test_retry_repeats_the_same_kind_of_job_once_parsed(self):
        from apps.documents.parsing import parse_document

        doc = _doc()
        parse_document(doc)
        ExtractionJob.objects.create(document=doc, status=JobStatus.FAILED, classify_requested=True)
        assert self._retry(doc).status_code == 202
        assert doc.jobs.order_by("-created_at").first().classify_requested is True

    def test_a_document_never_parsed_retries_the_full_pipeline(self):
        doc = _doc()
        self._job(doc, JobStatus.FAILED)
        ExtractionJob.objects.filter(document=doc).update(classify_requested=True)
        assert self._retry(doc).status_code == 202
        latest = doc.jobs.order_by("-created_at").first()
        assert latest.classify_requested is False and latest.status == JobStatus.COMPLETED

    def test_a_live_or_completed_job_is_not_retried(self):
        live, done = _doc(), _doc(patient="P2")
        self._job(live, JobStatus.RUNNING, minutes_ago=1)
        self._job(done, JobStatus.COMPLETED)
        assert self._retry(live).status_code == 409
        assert self._retry(done).status_code == 409

    def test_a_verified_document_is_refused(self):
        doc = _doc()
        self._job(doc, JobStatus.FAILED)
        doc.verified_at = timezone.now()
        doc.save(update_fields=["verified_at"])
        assert self._retry(doc).status_code == 409

    def test_retry_needs_the_reviewer_role(self):
        author = Identity.objects.create(issuer="urn:local", sub="a", email="a@x.org")
        RoleAssignment.objects.create(identity=author, role=Role.PROMPT_AUTHOR)
        doc = _doc()
        self._job(doc, JobStatus.FAILED)
        self._as(author)
        assert self._retry(doc).status_code == 403
