"""Request-scoped audit and observability context backed by ``ContextVar``."""

from __future__ import annotations

from contextvars import ContextVar, Token

_request_id_var: ContextVar[str] = ContextVar("engage_audit_request_id", default="")
_client_ip_var: ContextVar[str] = ContextVar("engage_audit_client_ip", default="")


def set_audit_context(request_id: str, client_ip: str) -> tuple[Token[str], Token[str]]:
    """Bind request ID and client IP for the current execution context.

    Args:
        request_id: Correlation identifier for the active request.
        client_ip: Resolved client IP address string.

    Returns:
        Token pair to pass to :func:`reset_audit_context`.
    """
    req_token = _request_id_var.set(request_id)
    ip_token = _client_ip_var.set(client_ip)
    return req_token, ip_token


def reset_audit_context(token: tuple[Token[str], Token[str]]) -> None:
    """Restore previous request ID and client IP bindings.

    Args:
        token: Token pair returned by :func:`set_audit_context`.
    """
    req_token, ip_token = token
    _request_id_var.reset(req_token)
    _client_ip_var.reset(ip_token)


def get_audit_context() -> tuple[str, str]:
    """Return the active ``(request_id, client_ip)`` tuple for this context.

    Returns:
        Two-element tuple ``(request_id, client_ip)``; empty strings when unbound.
    """
    return _request_id_var.get(), _client_ip_var.get()
