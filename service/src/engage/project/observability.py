"""Observability helpers: log scrubbing, structured logging, Sentry, and Prometheus metrics."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from django.conf import settings
from django.db.models import Count

from engage.audit.context import get_audit_context
from engage.project.request_redaction import redact_secret_paths

_SENSITIVE_KEY_PART = (
    r"[A-Za-z0-9_]*(?:token|secret|password|pin|assertion|signature|"
    r"samlresponse|relaystate|sessionid|csrftoken)"
)

_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(Authorization\s*:\s*[a-z][\w-]*\s+)[^\s\"',;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    # "JWT" and "Basic" are also ordinary words, so what follows must look like a credential: a
    # digit, a "=" or a capital inside the word.
    (
        re.compile(
            r"\b((?i:JWT|Basic)\s+)(?=[A-Za-z0-9._~+/=-]*(?:[0-9=]|[a-z][A-Z]))"
            r"[A-Za-z0-9._~+/=-]{8,}"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            rf"(?i)({_SENSITIVE_KEY_PART}|\bcode)(\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^&\s\"',;]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(
            rf'(?i)(["\']?(?:{_SENSITIVE_KEY_PART}|authorization|cookie|\bcode)["\']?\s*:\s*)'
            r'(?:"[^"]*"|\'[^\']*\'|[^"\',}\s]+)'
        ),
        r'\1"[REDACTED]"',
    ),
)

_ALLOWED_PROVIDER_KINDS: frozenset[str] = frozenset(
    {"openedx", "moodle", "moodle_core", "canvas", "oidc", "saml"}
)
_ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
_HTTP_DURATION_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_METRICS_LOCK = threading.Lock()
_login_failures: dict[str, int] = {}
_http_durations: dict[tuple[str, str], dict[str, Any]] = {}


def scrub_sensitive_text(text: str) -> str:
    """Redact bearer tokens, secrets, PINs, SAML payloads, and session cookies from text.

    Token path segments of the invite, SAML hand-off, LTI continue, and deep-link picker routes
    are redacted too. Django logs ``request.path`` on 4xx and 5xx responses, and Sentry records the
    request URL, so both need the same redaction as the gunicorn access log.

    Args:
        text: Raw log or exception message text.

    Returns:
        Scrubbed string safe to emit to logs or error telemetry.
    """
    result = redact_secret_paths(text)
    for pattern, replacement in _SCRUB_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def _is_sensitive_arg_key(key: object) -> bool:
    """Return whether a log or Sentry dictionary key indicates sensitive material."""
    lowered = str(key).lower()
    if lowered == "code":
        return True
    return any(
        tok in lowered
        for tok in (
            "secret",
            "token",
            "password",
            "pin",
            "assertion",
            "signature",
            "authorization",
            "cookie",
            "x-csrftoken",
            "samlresponse",
            "relaystate",
            "sessionid",
            "csrftoken",
        )
    )


def _scrub_arg(value: Any) -> Any:
    """Recursively scrub log formatting arguments."""
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if _is_sensitive_arg_key(k) else _scrub_arg(v) for k, v in value.items()
        }
    if isinstance(value, tuple):
        return tuple(_scrub_arg(item) for item in value)
    if isinstance(value, list):
        return [_scrub_arg(item) for item in value]
    return value


class SensitiveDataFilter(logging.Filter):
    """Logging filter that scrubs sensitive values and attaches ``request_id``."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Sanitize record messages/arguments and populate ``record.request_id``.

        Args:
            record: Log record about to be formatted and emitted.

        Returns:
            ``True`` so the record is always kept after scrubbing.
        """
        request_id, _ = get_audit_context()
        record.request_id = request_id or "-"

        if record.args:
            record.args = _scrub_arg(record.args)
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)
        record.msg = scrub_sensitive_text(formatted)
        record.args = None

        if record.exc_text:
            record.exc_text = scrub_sensitive_text(record.exc_text)
        return True


class TextLogFormatter(logging.Formatter):
    """Readable single-line text log formatter that enforces final sensitive-data scrubbing."""

    # UTC, like the JSON formatter. Django sets the process time zone from TIME_ZONE, and these
    # times carry no offset.
    converter = staticmethod(time.gmtime)

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record and scrub any remaining sensitive patterns.

        Args:
            record: Log record to format.

        Returns:
            Formatted, scrubbed log line.
        """
        if not hasattr(record, "request_id"):
            request_id, _ = get_audit_context()
            record.request_id = request_id or "-"
        return scrub_sensitive_text(super().format(record))


class JsonLogFormatter(logging.Formatter):
    """Structured single-line JSON log formatter with sensitive-data scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record as a JSON object string.

        Args:
            record: Log record to serialize.

        Returns:
            Single-line JSON string with timestamp, level, logger, request_id, and message.
        """
        request_id = getattr(record, "request_id", "") or get_audit_context()[0] or "-"
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id,
            "message": scrub_sensitive_text(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = scrub_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def _scrub_sentry_value(value: Any) -> Any:
    """Recursively scrub strings, lists, tuples, and mappings for Sentry payloads."""
    if isinstance(value, dict):
        _scrub_sentry_mapping(value)
        return value
    if isinstance(value, list):
        for idx, item in enumerate(value):
            value[idx] = _scrub_sentry_value(item)
        return value
    if isinstance(value, tuple):
        return tuple(_scrub_sentry_value(item) for item in value)
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    return value


def _scrub_sentry_mapping(mapping: dict[str, Any]) -> None:
    """Scrub sensitive keys and nested values inside a Sentry event mapping in place."""
    for key in list(mapping.keys()):
        if _is_sensitive_arg_key(key):
            mapping[key] = "[REDACTED]"
        else:
            mapping[key] = _scrub_sentry_value(mapping[key])


def _drop_frame_variables(event: dict[str, Any]) -> None:
    """Remove the local variables of every stack frame in a Sentry event, in place.

    A local can hold a decrypted key or a PIN under any name, so scrubbing by name is not enough.
    """
    holders: list[Any] = [event]
    for section in ("exception", "threads"):
        interface = event.get(section)
        if isinstance(interface, dict) and isinstance(interface.get("values"), list):
            holders.extend(interface["values"])
    for holder in holders:
        stacktrace = holder.get("stacktrace") if isinstance(holder, dict) else None
        frames = stacktrace.get("frames") if isinstance(stacktrace, dict) else None
        for frame in frames if isinstance(frames, list) else ():
            if isinstance(frame, dict):
                frame.pop("vars", None)


def _sentry_before_send(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """Strip cookies, auth headers, tokens, PINs, local variables, and breadcrumbs before Sentry."""
    _drop_frame_variables(event)
    req = event.get("request")
    if isinstance(req, dict):
        for section in ("headers", "cookies", "data", "env"):
            sub = req.get(section)
            if isinstance(sub, dict):
                _scrub_sentry_mapping(sub)
            elif isinstance(sub, str):
                req[section] = scrub_sensitive_text(sub)
        if isinstance(req.get("query_string"), str):
            req["query_string"] = scrub_sensitive_text(req["query_string"])
        if isinstance(req.get("url"), str):
            req["url"] = scrub_sensitive_text(req["url"])

    # A log entry repeats its message in "formatted" and carries the arguments in "params".
    if isinstance(event.get("logentry"), dict):
        # A bare parameter has no name to recognise a secret by, and the log line repeats it anyway.
        event["logentry"].pop("params", None)
    for section in ("extra", "tags", "contexts", "logentry"):
        if section in event:
            event[section] = _scrub_sentry_value(event[section])
    if isinstance(event.get("message"), str):
        event["message"] = scrub_sensitive_text(event["message"])

    exception = event.get("exception")
    if isinstance(exception, dict) and isinstance(exception.get("values"), list):
        for exc_val in exception["values"]:
            if isinstance(exc_val, dict) and isinstance(exc_val.get("value"), str):
                exc_val["value"] = scrub_sensitive_text(exc_val["value"])

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict) and isinstance(breadcrumbs.get("values"), list):
        for crumb in breadcrumbs["values"]:
            if isinstance(crumb, dict):
                if isinstance(crumb.get("message"), str):
                    crumb["message"] = scrub_sensitive_text(crumb["message"])
                if isinstance(crumb.get("data"), dict):
                    _scrub_sentry_mapping(crumb["data"])
    return event


def init_sentry(dsn: str | None = None) -> bool:
    """Initialize Sentry SDK when ``ENGAGE_SENTRY_DSN`` is configured and ``sentry-sdk`` exists.

    Args:
        dsn: Optional explicit Sentry DSN override; defaults to ``settings.ENGAGE_SENTRY_DSN``.

    Returns:
        ``True`` if Sentry was initialized, ``False`` if skipped or ``sentry-sdk`` is absent.
    """
    resolved_dsn = (
        dsn if dsn is not None else str(getattr(settings, "ENGAGE_SENTRY_DSN", "") or "")
    ).strip()
    if not resolved_dsn:
        return False
    try:
        import sentry_sdk  # type: ignore[import-not-found]
    except ImportError:
        logging.getLogger(__name__).warning(
            "ENGAGE_SENTRY_DSN is set but sentry-sdk is not installed; skipping Sentry setup."
        )
        return False
    sentry_sdk.init(
        dsn=resolved_dsn,
        send_default_pii=False,
        include_local_variables=False,
        before_send=_sentry_before_send,
    )
    return True


def record_login_failure(provider_kind: str) -> None:
    """Increment the thread-safe login failure counter for a bounded provider kind.

    Args:
        provider_kind: Raw provider kind string (normalized to a bounded allowlist).
    """
    normalized = provider_kind.strip().lower()
    label = normalized if normalized in _ALLOWED_PROVIDER_KINDS else "unknown"
    with _METRICS_LOCK:
        _login_failures[label] = _login_failures.get(label, 0) + 1


def observe_http_request(method: str, status_code: int, duration_seconds: float) -> None:
    """Record an HTTP request latency sample in the thread-safe Prometheus histogram.

    Args:
        method: HTTP request method (normalized to standard verbs or ``"OTHER"``).
        status_code: HTTP response status code (bucketed to ``"2xx"``, ``"4xx"``, etc.).
        duration_seconds: Observed elapsed wall-clock seconds.
    """
    norm_method = method.strip().upper()
    method_label = norm_method if norm_method in _ALLOWED_HTTP_METHODS else "OTHER"
    if 100 <= status_code < 600:
        status_label = f"{status_code // 100}xx"
    else:
        status_label = "other"
    elapsed = max(0.0, float(duration_seconds))

    key = (method_label, status_label)
    with _METRICS_LOCK:
        entry = _http_durations.get(key)
        if entry is None:
            entry = {
                "buckets": [0 for _ in _HTTP_DURATION_BUCKETS],
                "sum": 0.0,
                "count": 0,
            }
            _http_durations[key] = entry
        for idx, bound in enumerate(_HTTP_DURATION_BUCKETS):
            if elapsed <= bound:
                entry["buckets"][idx] += 1
        entry["sum"] += elapsed
        entry["count"] += 1


def reset_metrics() -> None:
    """Clear in-process Prometheus counters and histograms (intended for tests)."""
    with _METRICS_LOCK:
        _login_failures.clear()
        _http_durations.clear()


def _prom_escape(value: str) -> str:
    """Escape a Prometheus label value according to exposition format 0.0.4."""
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render_metrics_text() -> str:
    """Render Engage queue, sync, login, and HTTP latency metrics in Prometheus text format.

    Note:
        Database-backed metrics (``engage_queue_depth``, ``engage_queue_oldest_age_seconds``,
        and ``engage_sync_failures_total``) reflect cluster-wide state across all workers.
        In-process counters and histograms (``engage_login_failures_total`` and
        ``engage_http_request_duration_seconds``) are per-worker unless running
        ``GUNICORN_WORKERS=1``.

    Returns:
        Prometheus 0.0.4 exposition text payload.
    """
    from engage.connectors.models import SyncJob
    from engage.jobs.health import get_queue_health

    lines: list[str] = []

    queue_health = get_queue_health()
    lines.append("# HELP engage_queue_depth Number of background jobs by queue and status.")
    lines.append("# TYPE engage_queue_depth gauge")
    for queue_name, summary in queue_health.items():
        q_label = _prom_escape(queue_name)
        for status_name in ("queued", "running", "failed"):
            lines.append(
                f'engage_queue_depth{{queue="{q_label}",status="{status_name}"}} '
                f"{summary[status_name]}"
            )

    lines.append(
        "# HELP engage_queue_oldest_age_seconds Age in seconds of the oldest due queued item."
    )
    lines.append("# TYPE engage_queue_oldest_age_seconds gauge")
    for queue_name, summary in queue_health.items():
        q_label = _prom_escape(queue_name)
        oldest = summary["oldest_queued_age_seconds"]
        age_val = 0.0 if oldest is None else oldest
        lines.append(f'engage_queue_oldest_age_seconds{{queue="{q_label}"}} {age_val}')

    sync_failure_rows = (
        SyncJob.objects.filter(status=SyncJob.Status.FAILED)
        .values("error_code")
        .annotate(total=Count("pk"))
        .order_by("error_code")
    )
    sync_failure_counts: dict[str, int] = {}
    for row in sync_failure_rows:
        code = str(row["error_code"] or "unknown")
        sync_failure_counts[code] = sync_failure_counts.get(code, 0) + int(row["total"])
    lines.append("# HELP engage_sync_failures_total Failed sync jobs grouped by error code.")
    lines.append("# TYPE engage_sync_failures_total counter")
    for code, total in sorted(sync_failure_counts.items()):
        lines.append(f'engage_sync_failures_total{{error_code="{_prom_escape(code)}"}} {total}')

    with _METRICS_LOCK:
        login_snapshot = dict(_login_failures)
        hist_snapshot: dict[tuple[str, str], tuple[list[int], float, int]] = {
            key: (list(val["buckets"]), float(val["sum"]), int(val["count"]))
            for key, val in _http_durations.items()
        }

    lines.append("# HELP engage_login_failures_total External login failures by provider kind.")
    lines.append("# TYPE engage_login_failures_total counter")
    for provider, count in sorted(login_snapshot.items()):
        lines.append(f'engage_login_failures_total{{provider="{_prom_escape(provider)}"}} {count}')

    lines.append("# HELP engage_http_request_duration_seconds HTTP request duration in seconds.")
    lines.append("# TYPE engage_http_request_duration_seconds histogram")
    for (method, status_class), (buckets, total_sum, total_count) in sorted(hist_snapshot.items()):
        m_label = _prom_escape(method)
        s_label = _prom_escape(status_class)
        for idx, bound in enumerate(_HTTP_DURATION_BUCKETS):
            lines.append(
                f'engage_http_request_duration_seconds_bucket{{method="{m_label}",'
                f'status_class="{s_label}",le="{bound}"}} {buckets[idx]}'
            )
        lines.append(
            f'engage_http_request_duration_seconds_bucket{{method="{m_label}",'
            f'status_class="{s_label}",le="+Inf"}} {total_count}'
        )
        lines.append(
            f'engage_http_request_duration_seconds_sum{{method="{m_label}",'
            f'status_class="{s_label}"}} {total_sum:.6f}'
        )
        lines.append(
            f'engage_http_request_duration_seconds_count{{method="{m_label}",'
            f'status_class="{s_label}"}} {total_count}'
        )

    return "\n".join(lines) + "\n"
