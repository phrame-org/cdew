"""Test settings — inherits base. SQLite in-memory so tests run offline
(no Postgres), and LLM/Prefect are never invoked in Phase 0 unit tests."""
import tempfile

from .base import *  # noqa: F401, F403

DEBUG = False
ALLOWED_HOSTS = ["localhost", "testserver"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Keep uploaded test files out of the repo.
MEDIA_ROOT = tempfile.mkdtemp(prefix="cdew-test-media-")

# Deterministic classifier + extractor doubles — no gemini calls in CI (design §10).
CLASSIFIER_SCORES_FN = "apps.prompts.testing.keyword_scores"
EXTRACT_FACTS_FN = "apps.prompts.testing.canned_facts"
# Document AI double — no Doc AI calls in CI (design §9, #66).
GEOMETRY_OCR_FN = "apps.documents.geometry.testing.fake_ocr"
# OCR-at-parse double — no Tesseract in CI; reads text planted after an OCR marker.
PARSE_OCR_FN = "apps.documents.geometry.testing.fake_parse_ocr"
# Model-transcription double — no LLM in CI; reads text planted after FAKE-LLM:.
PARSE_TRANSCRIBE_FN = "apps.documents.geometry.testing.fake_transcribe"

# Pin pipeline toggles regardless of a dev `.env` so tests are hermetic: dispatch
# inline, and — unlike the product default — don't auto-classify on upload, so
# tests that upload only to parse don't also classify and extract. Tests of the
# full upload → review path use @override_settings(PIPELINE_AUTO_CLASSIFY=True).
PREFECT_DISPATCH = "local"
PIPELINE_AUTO_CLASSIFY = False

# Partner auth off by default (tests enable it with @override_settings); a high
# sign-in throttle so the suite's many logins never trip it.
PARTNER_AUTH_PROVIDERS = []
PARTNER_AUTH_ISSUERS = []
REST_FRAMEWORK = {**REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {"auth": "100000/min"}}  # noqa: F405
