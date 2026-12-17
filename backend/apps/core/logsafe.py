"""PHI-safe description of an exception for logs (design §13).

Exception text can carry PHI (a model's output, a document's text), so logs get
the class name only — plus, for a provider HTTP error (pydantic-ai's
``ModelHTTPError`` and the like), its status code and the provider's own error
type, which come from a fixed vocabulary (``rate_limit_error``,
``RESOURCE_EXHAUSTED``, …). The message is never logged; a few known account
conditions are recognized in it and reported as a fixed ``reason`` token, so a
spent credit balance or a usage cap is visible without reading the text.
"""
import re

_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")

# Substring of the provider's message (lower-cased) → the token logged instead.
_REASONS = (
    ("credit balance", "credit_balance"),
    ("usage limit", "usage_limit"),
    ("quota", "quota"),
)


def safe_error(exc: BaseException) -> str:
    """``ClassName`` or ``ClassName status=429 type=rate_limit_error reason=…``."""
    out = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int) or isinstance(status, bool):
        return out
    out += f" status={status}"
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        kind = error.get("type") or error.get("status")
        if isinstance(kind, str) and _TOKEN.match(kind):
            out += f" type={kind}"
        message = error.get("message")
        if isinstance(message, str):
            lowered = message.lower()
            reason = next((token for needle, token in _REASONS if needle in lowered), None)
            if reason:
                out += f" reason={reason}"
    return out
