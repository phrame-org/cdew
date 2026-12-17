"""Prefect tasks for the LLM steps (design §6, #54).

Imported **only** by ``flows.py`` so the hermetic ``local``/test path never loads
a Prefect runtime. Each gemini call is its own task — retried, and capped by the
``gemini`` global concurrency limit (the ``gemini`` tag; the limit itself is
created via ``make prefect-concurrency`` from ``PREFECT_GEMINI_CONCURRENCY``).

Errors are sanitised to a safe code and re-raised **without the original chain**
(``from None``) so no PHI — exception text or model output — reaches Prefect's
logs (design §13). Retries fire on any failure except a provider 4xx a retry
won't fix (``PermanentTaskError``: a spent credit balance, a bad key); after
that the failure propagates to ``service.execute_pipeline``, which records a
safe error code on the job.
"""
import logging

from django.conf import settings
from prefect import task

from apps.core.logsafe import is_permanent, safe_error

logger = logging.getLogger("apps.pipeline")

GEMINI_TAG = "gemini"
_RETRIES = getattr(settings, "PREFECT_TASK_RETRIES", 2)
_RETRY_DELAY = getattr(settings, "PREFECT_TASK_RETRY_DELAY_SECONDS", 10)


class PermanentTaskError(RuntimeError):
    """A sanitised failure a retry won't fix (a provider 4xx such as a spent
    credit balance or a bad key) — ends the task without its retries."""


def _sanitised(code: str, exc: BaseException) -> RuntimeError:
    """The safe-code error to raise (``from None``) in place of ``exc``."""
    return PermanentTaskError(code) if is_permanent(exc) else RuntimeError(code)


def _retry_unless_permanent(task, task_run, state) -> bool:
    """Prefect ``retry_condition_fn``: retry anything but a PermanentTaskError."""
    try:
        exc = state.result(raise_on_failure=False)
    except Exception:
        return True
    return not isinstance(exc, PermanentTaskError)


_RETRY = {"retries": _RETRIES, "retry_delay_seconds": _RETRY_DELAY, "retry_condition_fn": _retry_unless_permanent}


@task(name="classify", tags={GEMINI_TAG}, **_RETRY)
def classify_task(doc_id: int) -> list[str]:
    from apps.documents.models import SourceDocument

    from .classify import classify_document

    try:
        doc = SourceDocument.objects.get(id=doc_id)
        return classify_document(doc).routed_types
    except Exception as exc:
        # Log the class (+ a provider's HTTP status/type) only — never the
        # message/chain, which can carry PHI (core.logsafe).
        logger.warning("task: classify failed doc=%s err=%s", doc_id, safe_error(exc))
        raise _sanitised("classify_failed", exc) from None


@task(name="extract-one", tags={GEMINI_TAG}, **_RETRY)
def extract_one_task(doc_id: int, definition_id: int, version_id: int | None = None) -> int:
    """Run one extractor: its active version, or a pinned ``version_id`` (ad-hoc, #114)."""
    from apps.documents.models import SourceDocument
    from apps.prompts.models import PromptDefinition

    from .extract import ExtractionContext, run_extractor

    try:
        doc = SourceDocument.objects.get(id=doc_id)
        definition = PromptDefinition.objects.select_related("active_version").get(id=definition_id)
        version = definition.versions.get(id=version_id) if version_id else definition.active_version
        if version is None:
            return 0
        # Tasks take ids (Prefect serializes arguments); P2b passes its pinned
        # relevance snapshot id here and rebuilds the context the same way.
        return len(run_extractor(ExtractionContext(document=doc), definition, version))
    except Exception as exc:
        logger.warning("task: extract failed doc=%s def=%s err=%s", doc_id, definition_id, safe_error(exc))
        raise _sanitised("extract_failed", exc) from None


@task(name="dry-run-sample", tags={GEMINI_TAG}, **_RETRY)
def dry_run_one_task(version_id: int, sample_id: int) -> dict:
    from apps.prompts.models import PromptTestSample, PromptVersion

    from .dryrun import dry_run_sample

    try:
        version = PromptVersion.objects.select_related("definition").get(id=version_id)
        sample = PromptTestSample.objects.select_related("document").get(id=sample_id)
        return dry_run_sample(version, sample)
    except Exception as exc:
        logger.warning("task: dry-run failed sample=%s err=%s", sample_id, safe_error(exc))
        raise _sanitised("dry_run_failed", exc) from None


class PrefectRunner:
    """Step runner that executes each LLM step as a Prefect task — retries + the
    ``gemini`` concurrency limit. Injected by the flow; never used on the ``local``
    path. Extractors fan out (one task each) and run concurrently under the limit."""

    def classify(self, doc) -> list[str]:
        return classify_task(doc.id)

    def extract(self, context) -> int:
        from apps.prompts.resolve import resolve_extractors

        definitions = [d for d in resolve_extractors(context.routed_types) if d.active_version_id]
        futures = [extract_one_task.submit(context.document.id, d.id) for d in definitions]
        return sum(f.result() for f in futures)

    def extract_version(self, context, version) -> int:
        return extract_one_task(context.document.id, version.definition_id, version.id)


class DryRunPrefectRunner:
    """Dry-run runner (#55): one gemini task per test sample, run concurrently
    under the limit. Injected by dry_run_flow; never used on the ``local`` path."""

    def run(self, version, samples) -> list[dict]:
        futures = [dry_run_one_task.submit(version.id, s.id) for s in samples]
        return [f.result() for f in futures]


@task(name="geometry", tags={"geometry"}, **_RETRY)
def geometry_task(doc_id: int) -> dict:
    """The geometry engine chain (PDF text layer → Tesseract → Document AI) for one
    document; ``{engine: None}`` when no engine applies (not retried)."""
    from apps.documents.models import SourceDocument

    from apps.documents.geometry.service import compute_for

    try:
        return compute_for(SourceDocument.objects.get(id=doc_id))
    except Exception as exc:
        logger.warning("task: geometry failed doc=%s err=%s", doc_id, safe_error(exc))
        raise _sanitised("geometry_failed", exc) from None


class GeometryPrefectRunner:
    """Geometry runner (#67): the engine chain as a retried, `geometry`-tagged
    task. Injected by geometry_flow; never used on the ``local`` path."""

    def ocr(self, doc) -> dict:
        return geometry_task(doc.id)
