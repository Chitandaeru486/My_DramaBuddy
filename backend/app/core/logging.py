from __future__ import annotations

import logging
import re
from typing import Any

from app.core.trace import get_active_secrets, get_trace_id

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # OpenAI / Anthropic / common sk- tokens
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}\b"), "sk-***REDACTED***"),
    # Bearer tokens
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1***REDACTED***"),
    # Key-value pairs in text/JSON/query logs
    (
        re.compile(
            r'(?i)("?(?:api_key|apikey|secret_key|password|access_token|authorization|encrypted_api_key)"?\s*[:=]\s*"?)([^",\s&}]+)'
        ),
        r"\1***REDACTED***",
    ),
)


def redact_text(value: str) -> str:
    result = value
    for secret in get_active_secrets():
        if secret and secret in result:
            result = result.replace(secret, "***REDACTED***")
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_redact_obj(v) for v in value)
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    return value


class SecretRedactionFilter(logging.Filter):
    """Attach trace_id and scrub secrets from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = get_trace_id()
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if record.args:
            record.args = _redact_obj(record.args)
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | trace_id=%(trace_id)s | %(name)s | %(message)s"
    )
    redaction_filter = SecretRedactionFilter()

    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        handler.addFilter(redaction_filter)
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(formatter)
            if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
                handler.addFilter(redaction_filter)
