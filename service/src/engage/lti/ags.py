"""LTI Advantage Assignment and Grade Services (AGS 2.0) attendance passback.

Attendance passback treats LMS gradebook cells as binary presence indicators on a 0..1 scale
(``scoreMaximum`` = 1.0 by default): checking in submits ``scoreGiven: 1.0`` and voiding a
check-in submits ``scoreGiven: 0.0`` (``void = 0``) rather than deleting the LMS gradebook column
or score cell, preserving an explicit audit trail and monotonic timestamp ordering on the LMS.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.http import _extract_next_link
from engage.connectors.models import Enrollment
from engage.events.models import Attendance, ContextEvent, Event, RecordSource
from engage.http_guard import origin_of
from engage.organizations.models import Membership

from .advantage import (
    LTIAdvantageError,
    LTIAdvantageTokenError,
    advantage_request,
    is_allowed_service_url,
)
from .models import (
    AgsScoreJob,
    DeepLinkSession,
    EventLineItem,
    LaunchGrant,
    LTIContext,
    LTIIdentity,
    LTIRegistration,
)

logger = logging.getLogger(__name__)

AGS_LINEITEM_SCOPE = "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem"
AGS_LINEITEM_READONLY_SCOPE = "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly"
AGS_SCORE_SCOPE = "https://purl.imsglobal.org/spec/lti-ags/scope/score"
LINEITEM_CONTAINER_MEDIA_TYPE = "application/vnd.ims.lis.v2.lineitemcontainer+json"
LINEITEM_MEDIA_TYPE = "application/vnd.ims.lis.v2.lineitem+json"
SCORE_MEDIA_TYPE = "application/vnd.ims.lis.v1.score+json"

HUNG_JOB_TIMEOUT = timedelta(minutes=30)
MAX_SCORE_ATTEMPTS = 5
MAX_ERROR_DETAIL_LEN = 255
MAX_LINEITEMS_PAGES = 50
RETRYABLE_STATUS_CODES = frozenset({408, 409, 429})
TERMINAL_SKIP_STATUS_CODES = frozenset({400, 403, 404, 415, 422})

_LINEITEM_LOCKS_MUTEX = threading.Lock()
_LINEITEM_LOCKS: dict[uuid.UUID, threading.Lock] = {}


@contextmanager
def _lineitem_resolution_lock(line_item_pk: uuid.UUID) -> Iterator[None]:
    """Serialize AGS lineitem resolution per ``EventLineItem`` without holding open transactions.

    Uses session-level PostgreSQL advisory locks on PostgreSQL connections and a process-local
    mutex on non-PostgreSQL backends (such as SQLite in tests).

    Args:
        line_item_pk: Primary key of the ``EventLineItem`` being resolved.

    Yields:
        Control while holding the per-lineitem lock.
    """
    if connection.vendor == "postgresql":
        digest = hashlib.sha256(f"ags_lineitem:{line_item_pk}".encode()).digest()[:8]
        lock_key = int.from_bytes(digest, "big", signed=True)
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [lock_key])
        try:
            yield
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_key])
        return

    with _LINEITEM_LOCKS_MUTEX:
        lock = _LINEITEM_LOCKS.setdefault(line_item_pk, threading.Lock())
    with lock:
        yield


class _LineItemResolutionError(Exception):
    """Internal signal that lineitem discovery/creation hit a transient, auth, or terminal error."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        retryable: bool = True,
        auth_failed: bool = False,
    ) -> None:
        self.code = code
        self.detail = detail[:MAX_ERROR_DETAIL_LEN]
        self.retryable = retryable
        self.auth_failed = auth_failed
        super().__init__(self.detail)


def build_scores_url(lineitem_url: str) -> str:
    """Append ``/scores`` to a lineitem URL path while preserving query parameters.

    Args:
        lineitem_url: Validated AGS lineitem resource URL.

    Returns:
        The scores endpoint URL for posting AGS score submissions.
    """
    parts = urlsplit(lineitem_url)
    base_path = parts.path.rstrip("/")
    scores_path = f"{base_path}/scores" if base_path else "/scores"
    return urlunsplit((parts.scheme, parts.netloc, scores_path, parts.query, ""))


def _build_lineitems_query_url(
    base_url: str,
    *,
    resource_link_id: str,
    resource_id: str,
    tag: str,
) -> str:
    """Merge non-empty AGS filter parameters into ``base_url`` preserving existing query args."""
    parts = urlsplit(base_url)
    filter_keys = {"resource_link_id", "resource_id", "tag"}
    query_pairs = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in filter_keys
    ]
    for key, val in (
        ("resource_link_id", resource_link_id),
        ("resource_id", resource_id),
        ("tag", tag),
    ):
        if val:
            query_pairs.append((key, val))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), ""))


def can_create_lineitem_for_session(session: DeepLinkSession) -> bool:
    """Return whether ``session`` supports declarative AGS lineitem creation.

    Platforms that omit AGS scopes on Deep Linking requests (such as Moodle on initial
    selection) are permitted when ``accept_lineitem`` is true, while platforms that explicitly
    provide AGS scopes must include ``score``.

    Args:
        session: Active ``DeepLinkSession`` to inspect.

    Returns:
        ``True`` if gradebook line item creation may be offered and requested.
    """
    if session.context_id is None or session.context is None or not session.accept_lineitem:
        return False
    scopes = session.context.ags_scopes or []
    return not scopes or AGS_SCORE_SCOPE in scopes


def upsert_event_line_item_intent(
    *,
    event: Event,
    context: LTIContext,
    created_by: User | None,
) -> EventLineItem:
    """Create or refresh a Deep Linking ``EventLineItem`` intent without touching disabled rows.

    Args:
        event: Selected event.
        context: Target LTI context.
        created_by: Optional Engage user when known.

    Returns:
        The existing or newly created ``EventLineItem``.
    """
    existing = (
        EventLineItem.objects.select_for_update()
        .filter(event=event, context=context)
        .order_by("created_at", "pk")
        .first()
    )
    resource_id = f"engage:event:{event.id}"
    label = event.title[:255]
    if existing is None:
        try:
            with transaction.atomic():
                return EventLineItem.objects.create(
                    event=event,
                    context=context,
                    label=label,
                    score_maximum=1.0,
                    resource_id=resource_id,
                    tag="attendance",
                    status=EventLineItem.Status.PENDING_LINK,
                    created_by=created_by,
                )
        except IntegrityError:
            existing = (
                EventLineItem.objects.select_for_update()
                .filter(event=event, context=context)
                .order_by("created_at", "pk")
                .first()
            )
            if existing is None:
                raise
    if existing.status != EventLineItem.Status.DISABLED:
        existing.label = label
        existing.resource_id = resource_id
        existing.tag = "attendance"
        existing.save(update_fields=["label", "resource_id", "tag", "updated_at"])
    return existing


def bind_coupled_event_line_item(
    *,
    context: LTIContext,
    engage_target: str,
    resource_link_id: str,
    ags_lineitem_url: str,
    recognized_roles: Sequence[str] | tuple[str, ...],
) -> EventLineItem | None:
    """Bind per-launch ``resource_link_id`` and ``ags_lineitem_url`` to an ``EventLineItem``.

    Must be called inside ``transaction.atomic()``. Never reads ``ags_lineitem_url`` from
    ``LTIContext`` and never lets learner launches create a brand-new ``EventLineItem``.

    Args:
        context: Launch ``LTIContext``.
        engage_target: Launch custom target (expected ``event:<uuid>``).
        resource_link_id: Launch resource link ID.
        ags_lineitem_url: Validated per-launch AGS ``lineitem`` URL, or empty string.
        recognized_roles: Normalized LTI roles from the launch.

    Returns:
        Bound ``EventLineItem`` if one exists or was created for an elevated launch, else ``None``.
    """
    from .services import ELEVATED_ROLES

    if not engage_target.startswith("event:"):
        return None
    raw_event_id = engage_target.split(":", 1)[1]
    try:
        event_uuid = uuid.UUID(raw_event_id)
    except (ValueError, TypeError, AttributeError):
        return None

    line_item = (
        EventLineItem.objects.select_for_update()
        .filter(event_id=event_uuid, context=context, resource_link_id=resource_link_id)
        .first()
    )
    if line_item is None and resource_link_id:
        line_item = (
            EventLineItem.objects.select_for_update()
            .filter(event_id=event_uuid, context=context, resource_link_id="")
            .first()
        )
    if line_item is None:
        if not ags_lineitem_url or not ELEVATED_ROLES.intersection(recognized_roles):
            return None
        event = Event.objects.filter(pk=event_uuid).first()
        if event is None:
            return None
        is_associated = (
            ContextEvent.objects.filter(context=context, event_id=event_uuid).exists()
            or Event.objects.filter(
                pk=event_uuid, organization__course__lti_context=context
            ).exists()
        )
        if not is_associated:
            return None
        try:
            with transaction.atomic():
                return EventLineItem.objects.create(
                    event=event,
                    context=context,
                    resource_link_id=resource_link_id,
                    lineitem_url=ags_lineitem_url,
                    label=event.title[:255],
                    score_maximum=1.0,
                    resource_id=f"engage:event:{event.id}",
                    tag="attendance",
                    status=EventLineItem.Status.ACTIVE,
                )
        except IntegrityError:
            line_item = (
                EventLineItem.objects.select_for_update()
                .filter(event_id=event_uuid, context=context, resource_link_id=resource_link_id)
                .first()
            )
            if line_item is None:
                return None

    if line_item.status == EventLineItem.Status.DISABLED:
        return line_item

    changed: list[str] = []
    became_non_empty = False
    if resource_link_id and line_item.resource_link_id != resource_link_id:
        line_item.resource_link_id = resource_link_id
        changed.append("resource_link_id")
    if ags_lineitem_url and not line_item.lineitem_url:
        line_item.lineitem_url = ags_lineitem_url
        changed.append("lineitem_url")
        became_non_empty = True
    if line_item.status == EventLineItem.Status.PENDING_LINK and (
        ags_lineitem_url or resource_link_id
    ):
        line_item.status = EventLineItem.Status.ACTIVE
        changed.append("status")
    if changed:
        line_item.save(update_fields=[*changed, "updated_at"])

    if line_item.lineitem_url and (became_non_empty or ags_lineitem_url):
        now = timezone.now()
        skip_pks = list(
            AgsScoreJob.objects.select_for_update(of=("self",))
            .filter(
                line_item=line_item,
                status=AgsScoreJob.Status.SKIPPED,
                error_code="missing_lineitem",
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if skip_pks:
            AgsScoreJob.objects.filter(pk__in=skip_pks).update(
                status=AgsScoreJob.Status.QUEUED,
                attempts=0,
                claimed_at=None,
                finished_at=None,
                error_code="",
                error_detail="",
                not_before=now,
                updated_at=now,
            )

    return line_item


def enqueue_attendance_score_sync(
    event: Event,
    user_id: uuid.UUID,
    *,
    target_state: str,
    now: datetime | None = None,
) -> list[AgsScoreJob]:
    """Queue or coalesce AGS score sync jobs for all active/pending line items of ``event``.

    Must be called inside ``transaction.atomic()`` after locking ``Event -> Registration ->
    Attendance`` so the lock hierarchy ``Event -> Registration -> Attendance -> EventLineItem ->
    AgsScoreJob`` is preserved.

    Args:
        event: Locked event whose attendance changed.
        user_id: Primary key of the attendee user.
        target_state: ``AgsScoreJob.TargetState.PRESENT`` or ``VOIDED``.
        now: Optional reference timestamp.

    Returns:
        List of created or updated ``AgsScoreJob`` instances.
    """
    ref_now = now or timezone.now()
    line_items = list(
        EventLineItem.objects.select_for_update(of=("self",))
        .filter(
            event=event,
            status__in=[
                EventLineItem.Status.PENDING_LINK,
                EventLineItem.Status.ACTIVE,
            ],
            context__deployment__registration__enabled=True,
        )
        .order_by("pk")
    )
    if not line_items:
        return []

    jobs: list[AgsScoreJob] = []
    for line_item in line_items:
        job = (
            AgsScoreJob.objects.select_for_update(of=("self",))
            .filter(line_item=line_item, user_id=user_id)
            .first()
        )
        floor_last = (
            job.last_sent_timestamp.replace(microsecond=0) + timedelta(seconds=1)
            if job is not None and job.last_sent_timestamp is not None
            else ref_now
        )
        floor_prev = (
            job.event_timestamp.replace(microsecond=0) + timedelta(seconds=1)
            if job is not None
            else ref_now
        )
        event_ts = max(ref_now, floor_last, floor_prev)
        not_before = max(ref_now + timedelta(seconds=1), event_ts)

        if job is None:
            try:
                with transaction.atomic():
                    job = AgsScoreJob.objects.create(
                        line_item=line_item,
                        user_id=user_id,
                        revision=1,
                        target_state=target_state,
                        event_timestamp=event_ts,
                        observed_at=ref_now,
                        status=AgsScoreJob.Status.QUEUED,
                        not_before=not_before,
                    )
                    jobs.append(job)
                    continue
            except IntegrityError:
                job = AgsScoreJob.objects.select_for_update(of=("self",)).get(
                    line_item=line_item, user_id=user_id
                )
                floor_last = (
                    job.last_sent_timestamp.replace(microsecond=0) + timedelta(seconds=1)
                    if job.last_sent_timestamp is not None
                    else ref_now
                )
                floor_prev = job.event_timestamp.replace(microsecond=0) + timedelta(seconds=1)
                event_ts = max(ref_now, floor_last, floor_prev)
                not_before = max(ref_now + timedelta(seconds=1), event_ts)

        job.revision += 1
        job.target_state = target_state
        job.event_timestamp = event_ts
        job.observed_at = ref_now
        job.not_before = not_before
        if job.status == AgsScoreJob.Status.RUNNING:
            job.save(
                update_fields=[
                    "revision",
                    "target_state",
                    "event_timestamp",
                    "observed_at",
                    "not_before",
                    "updated_at",
                ]
            )
        else:
            job.status = AgsScoreJob.Status.QUEUED
            job.attempts = 0
            job.claimed_at = None
            job.finished_at = None
            job.error_code = ""
            job.error_detail = ""
            job.save(
                update_fields=[
                    "revision",
                    "target_state",
                    "event_timestamp",
                    "observed_at",
                    "not_before",
                    "status",
                    "attempts",
                    "claimed_at",
                    "finished_at",
                    "error_code",
                    "error_detail",
                    "updated_at",
                ]
            )
        jobs.append(job)
    return jobs


def _user_belongs_to_context(
    user_id: uuid.UUID,
    context: LTIContext,
    at_timestamp: datetime,
) -> bool:
    """Verify ``user_id`` belongs to ``context`` at ``at_timestamp``."""
    if Enrollment.objects.filter(
        course__lti_context=context,
        external_user__user_id=user_id,
        is_active=True,
    ).exists():
        return True
    if Membership.objects.filter(
        organization__course__lti_context=context,
        user_id=user_id,
        state=Membership.State.ACTIVE,
    ).exists():
        return True
    return (
        LaunchGrant.objects.filter(
            user_id=user_id,
            context=context,
            issued_at__lte=at_timestamp,
            expires_at__gte=at_timestamp,
        )
        .filter(Q(revoked_at__isnull=True) | Q(revoked_at__gt=at_timestamp))
        .exists()
    )


def _match_lineitem_candidate(
    items: list[Any],
    line_item: EventLineItem,
    registration: LTIRegistration,
) -> str:
    """Find a matching, URL-validated AGS lineitem ``id`` from a lineitemcontainer response."""
    for entry in items:
        if not isinstance(entry, dict):
            continue
        candidate_id = entry.get("id")
        if not isinstance(candidate_id, str) or not is_allowed_service_url(
            candidate_id, registration
        ):
            continue
        if line_item.resource_link_id and entry.get("resourceLinkId") == line_item.resource_link_id:
            return candidate_id
        entry_link_id = entry.get("resourceLinkId")
        if (
            line_item.resource_id
            and entry.get("resourceId") == line_item.resource_id
            and (not line_item.tag or entry.get("tag") == line_item.tag)
            and (
                not line_item.resource_link_id
                or not entry_link_id
                or entry_link_id == line_item.resource_link_id
            )
        ):
            return candidate_id
    return ""


def _handle_advantage_exception(exc: BaseException) -> tuple[bool, bool, str, str]:
    """Classify an outbound LTI Advantage exception safely without leaking secrets/PII.

    Returns:
        Tuple of ``(retryable, auth_failed, error_code, error_detail)``.
    """
    if isinstance(exc, LTIAdvantageTokenError):
        if exc.code in {
            "registration_disabled",
            "missing_token_url",
            "missing_client_id",
            "no_active_tool_key",
            "invalid_scope",
            "missing_granted_scope",
            "scope_mismatch",
        }:
            return False, True, "auth_failed", exc.detail[:MAX_ERROR_DETAIL_LEN]
        if exc.status_code in {400, 401, 403}:
            return (
                False,
                True,
                "auth_failed",
                f"Token endpoint rejected request ({exc.status_code}).",
            )
        return (
            True,
            False,
            exc.code[:64],
            (exc.detail or "Token request failed.")[:MAX_ERROR_DETAIL_LEN],
        )
    if isinstance(exc, LTIAdvantageError):
        if exc.code == "disallowed_service_url":
            return False, False, "disallowed_service_url", "Disallowed LTI service URL."
        return (
            True,
            False,
            exc.code[:64],
            (exc.detail or "AGS service request failed.")[:MAX_ERROR_DETAIL_LEN],
        )
    return (
        True,
        False,
        "unexpected_error",
        f"Unexpected {type(exc).__name__} during AGS request."[:MAX_ERROR_DETAIL_LEN],
    )


def _query_lineitems_and_match(
    registration: LTIRegistration,
    query_url: str,
    *,
    read_scope: str,
    line_item: EventLineItem,
) -> str:
    """Query an AGS lineitems endpoint across ``Link: rel=next`` pages and return a match."""
    try:
        initial_origin = origin_of(query_url)
    except ValueError as exc:
        raise _LineItemResolutionError(
            "disallowed_service_url",
            "Disallowed LTI service URL.",
            retryable=False,
        ) from exc

    current_url: str | None = query_url
    seen_urls: set[str] = set()
    page_count = 0

    while current_url is not None:
        page_count += 1
        if page_count > MAX_LINEITEMS_PAGES:
            raise _LineItemResolutionError(
                "too_many_pages",
                f"AGS lineitems lookup exceeded {MAX_LINEITEMS_PAGES} pages.",
                retryable=False,
            )
        seen_urls.add(current_url)

        try:
            resp = advantage_request(
                registration,
                "GET",
                current_url,
                scopes=[read_scope],
                headers={"Accept": LINEITEM_CONTAINER_MEDIA_TYPE},
            )
        except Exception as exc:
            retryable, auth_failed, code, detail = _handle_advantage_exception(exc)
            raise _LineItemResolutionError(
                code,
                detail,
                retryable=retryable and not auth_failed,
                auth_failed=auth_failed,
            ) from exc

        if resp.status_code == 401:
            raise _LineItemResolutionError(
                "auth_failed",
                "Platform rejected service token on lineitems lookup (HTTP 401).",
                retryable=False,
                auth_failed=True,
            )
        if resp.status_code in RETRYABLE_STATUS_CODES or resp.status_code >= 500:
            raise _LineItemResolutionError(
                f"http_{resp.status_code}",
                f"Platform returned transient HTTP {resp.status_code} on lineitems lookup.",
                retryable=True,
            )
        if not (200 <= resp.status_code < 300):
            raise _LineItemResolutionError(
                f"http_{resp.status_code}",
                f"Platform returned non-retryable HTTP {resp.status_code} on lineitems lookup.",
                retryable=False,
            )
        try:
            payload = json.loads(resp.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            payload = None
        if isinstance(payload, list):
            matched = _match_lineitem_candidate(payload, line_item, registration)
            if matched:
                return matched

        link_header = next(
            (val for key, val in resp.headers.items() if key.lower() == "link"),
            "",
        )
        raw_next = _extract_next_link(link_header)
        if raw_next is None:
            return ""
        if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in raw_next):
            raise _LineItemResolutionError(
                "disallowed_service_url",
                "AGS lineitems pagination next URL contains invalid characters.",
                retryable=False,
            )
        next_url = urljoin(current_url, raw_next)
        try:
            next_origin = origin_of(next_url)
        except ValueError as exc:
            raise _LineItemResolutionError(
                "disallowed_service_url",
                "AGS lineitems pagination next URL is malformed.",
                retryable=False,
            ) from exc
        if next_origin != initial_origin or not is_allowed_service_url(next_url, registration):
            raise _LineItemResolutionError(
                "disallowed_service_url",
                "AGS lineitems pagination next URL is outside allowed origin.",
                retryable=False,
            )
        if next_url in seen_urls:
            raise _LineItemResolutionError(
                "pagination_cycle",
                "AGS lineitems pagination cycle detected.",
                retryable=False,
            )
        current_url = next_url
    return ""


def _resolve_lineitem_url(line_item: EventLineItem) -> str:
    """Resolve and persist ``line_item.lineitem_url`` without holding ``AgsScoreJob`` locks.

    Args:
        line_item: Target ``EventLineItem`` with ``context__deployment__registration`` loaded.

    Returns:
        Validated ``lineitem_url`` string, or ``""`` when unavailable.

    Raises:
        _LineItemResolutionError: If lineitem lookup/creation hits a transient, auth, or terminal
            HTTP error.
    """
    if line_item.lineitem_url:
        return line_item.lineitem_url

    context = line_item.context
    registration = context.deployment.registration
    if not context.ags_lineitems_url or not is_allowed_service_url(
        context.ags_lineitems_url, registration
    ):
        return ""

    scopes = set(context.ags_scopes or ())
    read_scope = (
        AGS_LINEITEM_READONLY_SCOPE
        if AGS_LINEITEM_READONLY_SCOPE in scopes
        else (AGS_LINEITEM_SCOPE if AGS_LINEITEM_SCOPE in scopes else "")
    )
    if not read_scope:
        return ""

    with _lineitem_resolution_lock(line_item.pk):
        fresh = (
            EventLineItem.objects.filter(pk=line_item.pk).values("lineitem_url", "status").first()
        )
        if fresh is None or fresh["status"] == EventLineItem.Status.DISABLED:
            return ""
        if fresh["lineitem_url"]:
            return str(fresh["lineitem_url"])
        line_item_status = str(fresh["status"])

        resolved_url = ""
        if line_item.resource_link_id:
            by_link_url = _build_lineitems_query_url(
                context.ags_lineitems_url,
                resource_link_id=line_item.resource_link_id,
                resource_id="",
                tag="",
            )
            resolved_url = _query_lineitems_and_match(
                registration,
                by_link_url,
                read_scope=read_scope,
                line_item=line_item,
            )

        if not resolved_url and (line_item.resource_id or line_item.tag):
            by_resource_url = _build_lineitems_query_url(
                context.ags_lineitems_url,
                resource_link_id="",
                resource_id=line_item.resource_id,
                tag=line_item.tag,
            )
            resolved_url = _query_lineitems_and_match(
                registration,
                by_resource_url,
                read_scope=read_scope,
                line_item=line_item,
            )

        if (
            not resolved_url
            and AGS_LINEITEM_SCOPE in scopes
            and line_item_status != EventLineItem.Status.PENDING_LINK
        ):
            create_payload: dict[str, Any] = {
                "scoreMaximum": float(line_item.score_maximum),
                "label": line_item.label or line_item.event.title[:255],
                "tag": line_item.tag or "attendance",
            }
            if line_item.resource_id:
                create_payload["resourceId"] = line_item.resource_id
            if line_item.resource_link_id:
                create_payload["resourceLinkId"] = line_item.resource_link_id
            try:
                create_resp = advantage_request(
                    registration,
                    "POST",
                    context.ags_lineitems_url,
                    scopes=[AGS_LINEITEM_SCOPE],
                    headers={
                        "Content-Type": LINEITEM_MEDIA_TYPE,
                        "Accept": LINEITEM_MEDIA_TYPE,
                    },
                    json_body=create_payload,
                )
            except Exception as exc:
                retryable, auth_failed, code, detail = _handle_advantage_exception(exc)
                raise _LineItemResolutionError(
                    code,
                    detail,
                    retryable=retryable and not auth_failed,
                    auth_failed=auth_failed,
                ) from exc
            if create_resp.status_code == 401:
                raise _LineItemResolutionError(
                    "auth_failed",
                    "Platform rejected service token on lineitem creation (HTTP 401).",
                    retryable=False,
                    auth_failed=True,
                )
            if create_resp.status_code in RETRYABLE_STATUS_CODES or create_resp.status_code >= 500:
                raise _LineItemResolutionError(
                    f"http_{create_resp.status_code}",
                    (
                        f"Platform returned transient HTTP {create_resp.status_code} "
                        "on lineitem creation."
                    ),
                    retryable=True,
                )
            if not (200 <= create_resp.status_code < 300):
                raise _LineItemResolutionError(
                    f"http_{create_resp.status_code}",
                    (
                        f"Platform returned non-retryable HTTP {create_resp.status_code} "
                        "on lineitem creation."
                    ),
                    retryable=False,
                )
            try:
                created_data = json.loads(create_resp.body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                created_data = None
            if isinstance(created_data, dict):
                candidate_id = created_data.get("id")
                if isinstance(candidate_id, str) and is_allowed_service_url(
                    candidate_id, registration
                ):
                    resolved_url = candidate_id

        if not resolved_url:
            return ""

        with transaction.atomic():
            locked_item = EventLineItem.objects.select_for_update().filter(pk=line_item.pk).first()
            if locked_item is None or locked_item.status == EventLineItem.Status.DISABLED:
                return ""
            changed: list[str] = []
            if not locked_item.lineitem_url:
                locked_item.lineitem_url = resolved_url
                changed.append("lineitem_url")
            if locked_item.status == EventLineItem.Status.PENDING_LINK:
                locked_item.status = EventLineItem.Status.ACTIVE
                changed.append("status")
            if changed:
                locked_item.save(update_fields=[*changed, "updated_at"])
            return locked_item.lineitem_url


def recover_hung_ags_score_jobs(*, now: datetime | None = None) -> int:
    """Requeue (or fail if exhausted) ``AgsScoreJob`` rows stuck in ``RUNNING`` for >= 30 min.

    Args:
        now: Optional reference timestamp.

    Returns:
        Number of hung jobs recovered or failed.
    """
    current_now = now or timezone.now()
    hung_cutoff = current_now - HUNG_JOB_TIMEOUT
    count = 0
    with transaction.atomic():
        hung_jobs = list(
            AgsScoreJob.objects.select_for_update(of=("self",))
            .filter(
                status=AgsScoreJob.Status.RUNNING,
                claimed_at__lte=hung_cutoff,
            )
            .order_by("claimed_at", "created_at", "pk")
        )
        for hung_job in hung_jobs:
            hung_job.attempts += 1
            if hung_job.attempts >= MAX_SCORE_ATTEMPTS:
                hung_job.status = AgsScoreJob.Status.FAILED
                hung_job.error_code = "hung_timeout"
                hung_job.error_detail = "AGS score job exceeded 30-minute execution timeout."
                hung_job.finished_at = current_now
                hung_job.save(
                    update_fields=[
                        "status",
                        "error_code",
                        "error_detail",
                        "finished_at",
                        "attempts",
                        "updated_at",
                    ]
                )
            else:
                hung_job.status = AgsScoreJob.Status.QUEUED
                hung_job.claimed_at = None
                hung_job.not_before = current_now
                hung_job.save(
                    update_fields=[
                        "status",
                        "claimed_at",
                        "not_before",
                        "attempts",
                        "updated_at",
                    ]
                )
            count += 1
    return count


def claim_next_ags_score_job(*, now: datetime | None = None) -> AgsScoreJob | None:
    """Recover hung jobs and claim the next due ``AgsScoreJob`` using ``SKIP LOCKED``.

    Args:
        now: Optional reference timestamp.

    Returns:
        Claimed ``AgsScoreJob`` in ``RUNNING`` state, or ``None`` when no due job exists.
    """
    current_now = now or timezone.now()
    recover_hung_ags_score_jobs(now=current_now)
    with transaction.atomic():
        job = (
            AgsScoreJob.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related(
                "line_item",
                "line_item__event",
                "line_item__context",
                "line_item__context__deployment",
                "line_item__context__deployment__registration",
                "user",
            )
            .filter(
                status=AgsScoreJob.Status.QUEUED,
                not_before__lte=current_now,
                line_item__status__in=[
                    EventLineItem.Status.PENDING_LINK,
                    EventLineItem.Status.ACTIVE,
                ],
                line_item__context__deployment__registration__enabled=True,
            )
            .order_by("not_before", "created_at", "pk")
            .first()
        )
        if job is None:
            return None
        job.status = AgsScoreJob.Status.RUNNING
        job.claimed_at = current_now
        job.save(update_fields=["status", "claimed_at", "updated_at"])
        return job


def _requeue_if_superseded(
    locked: AgsScoreJob,
    *,
    claimed_revision: int,
    sent_timestamp: datetime | None = None,
) -> bool:
    """If ``locked.revision != claimed_revision``, requeue cleanly and return ``True``."""
    if sent_timestamp is not None:
        locked.last_sent_timestamp = sent_timestamp
    if locked.revision == claimed_revision:
        return False
    locked.status = AgsScoreJob.Status.QUEUED
    locked.claimed_at = None
    locked.attempts = 0
    locked.finished_at = None
    locked.error_code = ""
    locked.error_detail = ""
    update_fields = [
        "status",
        "claimed_at",
        "attempts",
        "finished_at",
        "error_code",
        "error_detail",
        "updated_at",
    ]
    if sent_timestamp is not None:
        update_fields.append("last_sent_timestamp")
    locked.save(update_fields=update_fields)
    return True


def _finalize_skip(
    job_id: uuid.UUID,
    *,
    claimed_revision: int,
    claimed_at: datetime | None,
    error_code: str,
    error_detail: str,
    now: datetime,
) -> AgsScoreJob | None:
    """Mark a job ``SKIPPED`` unless deleted, stale-claimed, or superseded mid-flight."""
    with transaction.atomic():
        locked = AgsScoreJob.objects.select_for_update(of=("self",)).filter(pk=job_id).first()
        if locked is None:
            return None
        if locked.status != AgsScoreJob.Status.RUNNING or locked.claimed_at != claimed_at:
            return locked
        if _requeue_if_superseded(locked, claimed_revision=claimed_revision):
            return locked
        locked.status = AgsScoreJob.Status.SKIPPED
        locked.finished_at = now
        locked.error_code = error_code[:64]
        locked.error_detail = error_detail[:MAX_ERROR_DETAIL_LEN]
        locked.save(
            update_fields=[
                "status",
                "finished_at",
                "error_code",
                "error_detail",
                "updated_at",
            ]
        )
        return locked


def _finalize_fail(
    job_id: uuid.UUID,
    *,
    claimed_revision: int,
    claimed_at: datetime | None,
    error_code: str,
    error_detail: str,
    now: datetime,
) -> AgsScoreJob | None:
    """Mark a job ``FAILED`` unless deleted, stale-claimed, or superseded mid-flight."""
    with transaction.atomic():
        locked = AgsScoreJob.objects.select_for_update(of=("self",)).filter(pk=job_id).first()
        if locked is None:
            return None
        if locked.status != AgsScoreJob.Status.RUNNING or locked.claimed_at != claimed_at:
            return locked
        if _requeue_if_superseded(locked, claimed_revision=claimed_revision):
            return locked
        locked.status = AgsScoreJob.Status.FAILED
        locked.finished_at = now
        locked.error_code = error_code[:64]
        locked.error_detail = error_detail[:MAX_ERROR_DETAIL_LEN]
        locked.save(
            update_fields=[
                "status",
                "finished_at",
                "error_code",
                "error_detail",
                "updated_at",
            ]
        )
        return locked


def _finalize_retry(
    job_id: uuid.UUID,
    *,
    claimed_revision: int,
    claimed_at: datetime | None,
    error_code: str,
    error_detail: str,
    now: datetime,
) -> AgsScoreJob | None:
    """Retry a job with exponential backoff or fail once ``MAX_SCORE_ATTEMPTS`` is reached."""
    with transaction.atomic():
        locked = AgsScoreJob.objects.select_for_update(of=("self",)).filter(pk=job_id).first()
        if locked is None:
            return None
        if locked.status != AgsScoreJob.Status.RUNNING or locked.claimed_at != claimed_at:
            return locked
        if _requeue_if_superseded(locked, claimed_revision=claimed_revision):
            return locked
        locked.attempts += 1
        locked.error_code = error_code[:64]
        locked.error_detail = error_detail[:MAX_ERROR_DETAIL_LEN]
        if locked.attempts >= MAX_SCORE_ATTEMPTS:
            locked.status = AgsScoreJob.Status.FAILED
            locked.finished_at = now
            locked.save(
                update_fields=[
                    "status",
                    "attempts",
                    "finished_at",
                    "error_code",
                    "error_detail",
                    "updated_at",
                ]
            )
            if error_code == "tool_key_unreadable":
                logger.warning(
                    "Grade job %s failed for good: the LTI signing key cannot be decrypted. Fix "
                    "ENGAGE_SECRETS_KEY, then send it again (docs/operations.md, LTI Signing Key).",
                    locked.pk,
                )
            return locked
        delay_seconds = min(30 * (2 ** (locked.attempts - 1)), 3600)
        locked.status = AgsScoreJob.Status.QUEUED
        locked.claimed_at = None
        locked.not_before = now + timedelta(seconds=delay_seconds)
        locked.save(
            update_fields=[
                "status",
                "attempts",
                "claimed_at",
                "not_before",
                "error_code",
                "error_detail",
                "updated_at",
            ]
        )
        return locked


def process_ags_score_job(job: AgsScoreJob, *, now: datetime | None = None) -> AgsScoreJob | None:
    """Execute one claimed ``AgsScoreJob`` outside row locks and finalize with claim checks.

    Args:
        job: Claimed ``AgsScoreJob`` in ``RUNNING`` state.
        now: Optional reference timestamp.

    Returns:
        Updated ``AgsScoreJob`` after delivery or transition, or ``None`` if deleted mid-flight.
    """
    current_now = now or timezone.now()
    claimed_revision = job.revision
    claimed_at = job.claimed_at
    claimed_timestamp = job.event_timestamp
    membership_at = min(claimed_timestamp, job.observed_at)
    claimed_target_state = job.target_state

    line_item = (
        EventLineItem.objects.select_related(
            "event",
            "context",
            "context__deployment",
            "context__deployment__registration",
        )
        .filter(pk=job.line_item_id)
        .first()
    )
    if line_item is None:
        return None
    context = line_item.context
    registration = context.deployment.registration

    if line_item.status == EventLineItem.Status.DISABLED:
        return _finalize_skip(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="line_item_disabled",
            error_detail="Event line item is disabled.",
            now=current_now,
        )

    if not registration.enabled:
        return _finalize_retry(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="registration_disabled",
            error_detail="LTI registration is disabled.",
            now=current_now,
        )

    identity = (
        LTIIdentity.objects.filter(
            registration=registration,
            user_id=job.user_id,
        )
        .order_by("-last_seen_at", "-created_at", "-pk")
        .first()
    )
    if identity is None:
        return _finalize_skip(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="no_lti_identity",
            error_detail="User has no LTI identity on this registration.",
            now=current_now,
        )

    if not _user_belongs_to_context(job.user_id, context, membership_at):
        return _finalize_skip(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="not_in_context",
            error_detail="User is not enrolled or active in this LTI context.",
            now=current_now,
        )

    try:
        lineitem_url = _resolve_lineitem_url(line_item)
    except _LineItemResolutionError as err:
        if err.auth_failed:
            return _finalize_fail(
                job.pk,
                claimed_revision=claimed_revision,
                claimed_at=claimed_at,
                error_code=err.code,
                error_detail=err.detail,
                now=current_now,
            )
        if not err.retryable:
            return _finalize_skip(
                job.pk,
                claimed_revision=claimed_revision,
                claimed_at=claimed_at,
                error_code=err.code,
                error_detail=err.detail,
                now=current_now,
            )
        return _finalize_retry(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code=err.code,
            error_detail=err.detail,
            now=current_now,
        )

    if not lineitem_url:
        return _finalize_skip(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="missing_lineitem",
            error_detail="No AGS lineitem URL is bound or discoverable for this event.",
            now=current_now,
        )

    scores_url = build_scores_url(lineitem_url)
    # Voiding attendance submits scoreGiven=0.0 (scoreMaximum=line_item.score_maximum) rather than
    # deleting the LMS gradebook column or score cell.
    score_given = (
        float(line_item.score_maximum)
        if claimed_target_state == AgsScoreJob.TargetState.PRESENT
        else 0.0
    )
    score_payload = {
        "scoreGiven": score_given,
        "scoreMaximum": float(line_item.score_maximum),
        "activityProgress": "Completed",
        "gradingProgress": "FullyGraded",
        "timestamp": claimed_timestamp.isoformat(),
        "userId": identity.subject,
    }

    try:
        resp = advantage_request(
            registration,
            "POST",
            scores_url,
            scopes=[AGS_SCORE_SCOPE],
            headers={"Content-Type": SCORE_MEDIA_TYPE},
            json_body=score_payload,
        )
    except Exception as exc:
        retryable, auth_failed, code, detail = _handle_advantage_exception(exc)
        if auth_failed:
            return _finalize_fail(
                job.pk,
                claimed_revision=claimed_revision,
                claimed_at=claimed_at,
                error_code=code,
                error_detail=detail,
                now=current_now,
            )
        if not retryable:
            return _finalize_skip(
                job.pk,
                claimed_revision=claimed_revision,
                claimed_at=claimed_at,
                error_code=code,
                error_detail=detail,
                now=current_now,
            )
        return _finalize_retry(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code=code,
            error_detail=detail,
            now=current_now,
        )

    if 200 <= resp.status_code < 300:
        with transaction.atomic():
            locked = AgsScoreJob.objects.select_for_update(of=("self",)).filter(pk=job.pk).first()
            if locked is None:
                return None
            if locked.status != AgsScoreJob.Status.RUNNING or locked.claimed_at != claimed_at:
                return locked
            if _requeue_if_superseded(
                locked,
                claimed_revision=claimed_revision,
                sent_timestamp=claimed_timestamp,
            ):
                return locked
            locked.status = AgsScoreJob.Status.SUCCEEDED
            locked.finished_at = current_now
            locked.error_code = ""
            locked.error_detail = ""
            locked.save(
                update_fields=[
                    "last_sent_timestamp",
                    "status",
                    "finished_at",
                    "error_code",
                    "error_detail",
                    "updated_at",
                ]
            )
            return locked

    if resp.status_code == 401:
        return _finalize_fail(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code="auth_failed",
            error_detail="Platform rejected service token (HTTP 401).",
            now=current_now,
        )

    if resp.status_code in TERMINAL_SKIP_STATUS_CODES:
        return _finalize_skip(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code=f"http_{resp.status_code}",
            error_detail=f"Platform returned non-retryable HTTP {resp.status_code}.",
            now=current_now,
        )

    if resp.status_code in RETRYABLE_STATUS_CODES or resp.status_code >= 500:
        return _finalize_retry(
            job.pk,
            claimed_revision=claimed_revision,
            claimed_at=claimed_at,
            error_code=f"http_{resp.status_code}",
            error_detail=f"Platform returned transient HTTP {resp.status_code}.",
            now=current_now,
        )

    return _finalize_skip(
        job.pk,
        claimed_revision=claimed_revision,
        claimed_at=claimed_at,
        error_code=f"http_{resp.status_code}",
        error_detail=f"Platform returned HTTP {resp.status_code}.",
        now=current_now,
    )


def process_next_ags_score_job(*, now: datetime | None = None) -> AgsScoreJob | None:
    """Claim and process the next due ``AgsScoreJob`` if one is ready.

    Args:
        now: Optional reference timestamp.

    Returns:
        Updated ``AgsScoreJob`` after processing, or ``None`` if queue is empty.
    """
    current_now = now or timezone.now()
    job = claim_next_ags_score_job(now=current_now)
    if job is None:
        return None
    return process_ags_score_job(job, now=current_now)


def _upsert_backfill_score_job(
    *,
    line_item_id: uuid.UUID,
    user_id: uuid.UUID,
    target_state: str,
    event_ts: datetime,
    now: datetime,
) -> bool:
    """Create or re-queue one ``AgsScoreJob`` inside a lock-ordered transaction."""
    with transaction.atomic():
        locked_li = (
            EventLineItem.objects.select_for_update(of=("self",))
            .filter(
                pk=line_item_id,
                status__in=[
                    EventLineItem.Status.PENDING_LINK,
                    EventLineItem.Status.ACTIVE,
                ],
            )
            .first()
        )
        if locked_li is None:
            return False

        job = (
            AgsScoreJob.objects.select_for_update(of=("self",))
            .filter(line_item=locked_li, user_id=user_id)
            .first()
        )
        if job is None:
            try:
                with transaction.atomic():
                    AgsScoreJob.objects.create(
                        line_item=locked_li,
                        user_id=user_id,
                        revision=1,
                        target_state=target_state,
                        event_timestamp=event_ts,
                        observed_at=now,
                        status=AgsScoreJob.Status.QUEUED,
                        not_before=max(now, event_ts),
                    )
                    return True
            except IntegrityError:
                job = AgsScoreJob.objects.select_for_update(of=("self",)).get(
                    line_item=locked_li, user_id=user_id
                )

        floor_last = (
            job.last_sent_timestamp.replace(microsecond=0) + timedelta(seconds=1)
            if job.last_sent_timestamp is not None
            else event_ts
        )
        floor_prev = job.event_timestamp.replace(microsecond=0) + timedelta(seconds=1)

        if job.status == AgsScoreJob.Status.RUNNING:
            if job.target_state == target_state:
                return False
            next_ts = max(event_ts, floor_last, floor_prev)
            job.revision += 1
            job.target_state = target_state
            job.event_timestamp = next_ts
            job.observed_at = now
            job.not_before = max(now, next_ts)
            job.save(
                update_fields=[
                    "revision",
                    "target_state",
                    "event_timestamp",
                    "observed_at",
                    "not_before",
                    "updated_at",
                ]
            )
            return True

        # Both are set on this server before anything is sent, so the LMS never saw the grade.
        blocked_here = job.error_code in {"registration_disabled", "tool_key_unreadable"} and (
            job.status
            in {
                AgsScoreJob.Status.QUEUED,
                AgsScoreJob.Status.FAILED,
                AgsScoreJob.Status.SKIPPED,
            }
        )
        state_changed = job.target_state != target_state
        attendance_advanced = event_ts > job.event_timestamp and (
            job.last_sent_timestamp is None
            or event_ts.replace(microsecond=0)
            >= job.last_sent_timestamp.replace(microsecond=0) + timedelta(seconds=1)
        )
        needs_requeue = blocked_here or state_changed or attendance_advanced
        if not needs_requeue:
            return False

        next_ts = max(event_ts, floor_last, floor_prev)
        job.revision += 1
        job.target_state = target_state
        job.event_timestamp = next_ts
        job.observed_at = now
        job.status = AgsScoreJob.Status.QUEUED
        job.attempts = 0
        job.claimed_at = None
        job.finished_at = None
        job.error_code = ""
        job.error_detail = ""
        job.not_before = max(now, next_ts)
        job.save(
            update_fields=[
                "revision",
                "target_state",
                "event_timestamp",
                "observed_at",
                "status",
                "attempts",
                "claimed_at",
                "finished_at",
                "error_code",
                "error_detail",
                "not_before",
                "updated_at",
            ]
        )
        return True


def backfill_ags_scores_for_registration(
    registration: LTIRegistration,
    *,
    now: datetime | None = None,
) -> int:
    """Queue or re-queue AGS score jobs that this server could not send for ``registration``.

    Covers attendance recorded while the registration was disabled, and grades that failed because
    the LTI signing key could not be decrypted. Runs when a disabled registration is enabled.
    Imported attendance is never sent as a grade.

    Args:
        registration: Enabled ``LTIRegistration`` to back-fill.
        now: Optional reference timestamp.

    Returns:
        Number of ``AgsScoreJob`` rows created or re-queued.
    """
    if not registration.enabled:
        return 0

    current_now = now or timezone.now()
    line_items = list(
        EventLineItem.objects.filter(
            context__deployment__registration=registration,
            status__in=[
                EventLineItem.Status.PENDING_LINK,
                EventLineItem.Status.ACTIVE,
            ],
        )
        .select_related("context", "event")
        .order_by("pk")
    )
    if not line_items:
        return 0

    identity_user_ids = set(
        LTIIdentity.objects.filter(registration=registration).values_list("user_id", flat=True)
    )
    if not identity_user_ids:
        return 0

    event_ids = {li.event_id for li in line_items}
    attendances_by_event: dict[uuid.UUID, list[Attendance]] = {}
    attendance_qs = (
        Attendance.objects.filter(registration__event_id__in=event_ids, source=RecordSource.ENGAGE)
        .filter(Q(checked_in_at__isnull=False) | Q(voided_at__isnull=False))
        .select_related("registration")
        .order_by("pk")
    )
    for att in attendance_qs:
        if att.registration.user_id in identity_user_ids:
            attendances_by_event.setdefault(att.registration.event_id, []).append(att)

    count = 0
    for line_item in line_items:
        for att in attendances_by_event.get(line_item.event_id, ()):
            user_id = att.registration.user_id
            timestamps = [
                ts for ts in (att.checked_in_at, att.voided_at, att.restored_at) if ts is not None
            ]
            if not timestamps:
                continue
            event_ts = max(timestamps)
            if not _user_belongs_to_context(user_id, line_item.context, event_ts):
                continue
            target_state = (
                AgsScoreJob.TargetState.VOIDED
                if att.voided_at is not None
                else AgsScoreJob.TargetState.PRESENT
            )
            if _upsert_backfill_score_job(
                line_item_id=line_item.pk,
                user_id=user_id,
                target_state=target_state,
                event_ts=event_ts,
                now=current_now,
            ):
                count += 1
    return count
