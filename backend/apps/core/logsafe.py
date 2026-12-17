"""PHI-safe description of an exception for logs (design §13).

Exception text can carry PHI (a model's output, a document's text), so logs get
the class name only — plus, for a provider HTTP error (pydantic-ai's
``ModelHTTPError``, a Google ``api_core`` error), its status code and the
provider's own error type, which come from a fixed vocabulary
(``rate_limit_error``, ``RESOURCE_EXHAUSTED``, …) and are logged only when they
are a bare token. The message is never logged; a few known account conditions are
recognized in it and reported as a fixed ``reason`` token, so a spent credit
balance or a usage cap is visible without reading the text.
"""
import re

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")  # used with fullmatch

# Substring of the provider's message (lower-cased) → the token logged instead.
_REASONS = (
    ("credit balance", "credit_balance"),
    ("usage limit", "usage_limit"),
    ("quota", "quota"),
)

# 4xx statuses worth retrying: request timeout, conflict, too early, rate limit.
_RETRYABLE_4XX = {408, 409, 425, 429}


def http_status(exc: BaseException) -> int | None:
    """The HTTP status of a provider error: ``status_code`` (pydantic-ai,
    httpx), else an HTTP-range int ``code`` (Google ``api_core``)."""
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None


def is_permanent(exc: BaseException) -> bool:
    """A client error a retry won't fix — a spent credit balance, a bad key, an
    invalid request: 4xx other than timeouts/rate limits."""
    status = http_status(exc)
    return status is not None and 400 <= status < 500 and status not in _RETRYABLE_4XX


def _error_dict(body) -> dict | None:
    """The provider's error object: ``{"error": {...}}`` (Anthropic, Google) or
    the bare dict (OpenAI-compatible SDKs put the inner error in ``body``)."""
    if not isinstance(body, dict):
        return None
    inner = body.get("error")
    if isinstance(inner, dict):
        return inner
    return body if ("type" in body or "message" in body) else None


def safe_error(exc: BaseException) -> str:
    """``ClassName`` or ``ClassName status=429 type=rate_limit_error reason=…``."""
    out = type(exc).__name__
    status = http_status(exc)
    if status is None:
        return out
    out += f" status={status}"
    error = _error_dict(getattr(exc, "body", None))
    if error is None:
        return out
    kind = next(
        (v for v in (error.get("type"), error.get("status"), error.get("code"))
         if isinstance(v, str) and _TOKEN.fullmatch(v)),
        None,
    )
    if kind:
        out += f" type={kind}"
    message = error.get("message")
    if isinstance(message, str):
        lowered = message.lower()
        reason = next((token for needle, token in _REASONS if needle in lowered), None)
        if reason:
            out += f" reason={reason}"
    return out
