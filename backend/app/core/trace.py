from __future__ import annotations

import uuid
from contextvars import ContextVar

_trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
_active_secrets_var: ContextVar[tuple[str, ...]] = ContextVar("active_secrets", default=())


def generate_trace_id() -> str:
    return f"tr_{uuid.uuid4().hex}"


def get_trace_id() -> str:
    trace_id = _trace_id_var.get()
    if not trace_id:
        trace_id = generate_trace_id()
        _trace_id_var.set(trace_id)
    return trace_id


def set_trace_id(trace_id: str | None) -> str:
    value = (trace_id or "").strip() or generate_trace_id()
    _trace_id_var.set(value)
    return value


def clear_trace_context() -> None:
    _trace_id_var.set("")
    _active_secrets_var.set(())


def register_sensitive_secret(secret: str) -> None:
    """Register a decrypted secret in the current execution context so logs scrub it."""
    if not secret or len(secret) < 6:
        return
    current = _active_secrets_var.get()
    if secret not in current:
        _active_secrets_var.set((*current, secret))


def get_active_secrets() -> tuple[str, ...]:
    return _active_secrets_var.get()
