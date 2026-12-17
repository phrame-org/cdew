from django.test import SimpleTestCase
from rest_framework.test import APITestCase


class HealthTests(APITestCase):
    def test_health_ok_unauthenticated(self):
        resp = self.client.get("/api/v1/health/")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "service": "cdew"}


class SafeErrorTests(SimpleTestCase):
    """core.logsafe: class + provider status/type, never the message."""

    def test_plain_exception_is_the_class_only(self):
        from apps.core.logsafe import safe_error

        assert safe_error(ValueError("Jane Doe, MRN 123")) == "ValueError"

    def test_provider_http_error_adds_status_type_and_reason(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        body = {"type": "error", "error": {"type": "invalid_request_error",
                                           "message": "Your credit balance is too low to access the API."}}
        assert safe_error(ModelHTTPError(400, "claude-opus-5", body)) == (
            "ModelHTTPError status=400 type=invalid_request_error reason=credit_balance"
        )

    def test_the_message_never_leaks(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        body = {"error": {"type": "bad type with spaces <Jane>", "message": "patient Jane Doe"}}
        out = safe_error(ModelHTTPError(422, "m", body))
        assert out == "ModelHTTPError status=422" and "Jane" not in out

    def test_google_style_status(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}}
        assert safe_error(ModelHTTPError(429, "m", body)) == (
            "ModelHTTPError status=429 type=RESOURCE_EXHAUSTED reason=quota"
        )

    def test_a_trailing_newline_is_not_a_token(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        out = safe_error(ModelHTTPError(429, "m", {"error": {"type": "rate_limit_error\nFAKE LINE"}}))
        assert out == "ModelHTTPError status=429" and "\n" not in out
        out = safe_error(ModelHTTPError(429, "m", {"error": {"type": "rate_limit_error\n"}}))
        assert out == "ModelHTTPError status=429"

    def test_an_invalid_type_falls_back_to_status(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        body = {"error": {"type": "Bad Type", "status": "RESOURCE_EXHAUSTED"}}
        assert safe_error(ModelHTTPError(429, "m", body)) == "ModelHTTPError status=429 type=RESOURCE_EXHAUSTED"

    def test_a_bare_openai_style_body(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import safe_error

        body = {"type": "insufficient_quota", "message": "You exceeded your current quota"}
        assert safe_error(ModelHTTPError(429, "m", body)) == (
            "ModelHTTPError status=429 type=insufficient_quota reason=quota"
        )

    def test_a_google_api_core_style_code(self):
        from apps.core.logsafe import safe_error

        class ResourceExhausted(Exception):
            code = 429

        assert safe_error(ResourceExhausted()) == "ResourceExhausted status=429"

        class NotHttp(Exception):
            code = "E42"

        assert safe_error(NotHttp()) == "NotHttp"

    def test_is_permanent(self):
        from pydantic_ai.exceptions import ModelHTTPError

        from apps.core.logsafe import is_permanent

        assert [is_permanent(ModelHTTPError(s, "m")) for s in (400, 401, 403, 404, 408, 429, 500, 529)] == [
            True, True, True, True, False, False, False, False,
        ]
        assert not is_permanent(ValueError("x"))
