from __future__ import annotations

RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "RATE_LIMITED",
        "UPSTREAM_TIMEOUT",
        "UPSTREAM_5XX",
        "NETWORK_TRANSIENT",
    }
)

TERMINAL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CONTENT_MODERATION",
        "INVALID_API_KEY",
        "INSUFFICIENT_QUOTA",
        "INVALID_PARAMS",
        "MODEL_NOT_FOUND",
        "PROVIDER_ERROR",
        "UNSUPPORTED_CAPABILITY",
        "UNKNOWN_SUBMIT_STATE",
        "LEASE_RECOVERY_EXHAUSTED",
    }
)


class ProviderError(RuntimeError):
    """Structured provider failure. Never triggers silent model switching."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        if retryable is None:
            self.retryable = error_code in RETRYABLE_ERROR_CODES
        else:
            self.retryable = retryable
