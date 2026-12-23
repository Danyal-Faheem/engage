"""Personal data export and tombstone erasure services (GDPR / FERPA)."""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from engage.accounts.models import ErasureRequest, User
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.badges.models import BadgeAward, BadgeClass
from engage.connectors.models import (
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SiteGroupMembership,
)
from engage.connectors.services import course_data_for
from engage.events.models import (
    Attendance,
    CalendarFeedToken,
    CheckInAttempt,
    ContextEvent,
    Event,
    EventInterest,
    EventReview,
    EventSeries,
    RecordSource,
    Registration,
    RegistrationAnswer,
)
from engage.events.services import _promote_waitlist
from engage.feedback.models import EventFeedback
from engage.health.models import HealthCheckRun, SetupAcknowledgement
from engage.identity.models import OAuthAttempt, ProviderAccount, SAMLAttempt
from engage.imports.erased import keep_out, lti_key, provider_key
from engage.imports.models import (
    ErasedImportKey,
    ImportBatch,
    ImportedPerson,
    ImportedRecord,
    ImportedSeat,
    ImportKind,
    ImportRow,
)
from engage.integrations.models import ApiToken, WebhookEndpoint
from engage.jobs.models import Job
from engage.lti.models import (
    AgsScoreJob,
    DeepLinkSession,
    EventLineItem,
    LaunchGrant,
    LTIIdentity,
    PendingLaunch,
    RegistrationInvite,
)
from engage.media.models import MediaAsset
from engage.moderation.models import ContentReport
from engage.notifications.models import (
    Notification,
    NotificationPreference,
    OutboundEmail,
    PushSubscription,
    ReminderDispatch,
)
from engage.notifications.push import PUSH_SEND_JOB
from engage.organizations.models import (
    Announcement,
    ApplicationFounder,
    ContextOrganization,
    Follow,
    Membership,
    OfficerTermRecord,
    Organization,
    OrganizationApplication,
    OrganizationRenewal,
    RecordShare,
)
from engage.organizations.services import clear_officer_seat, ensure_can_erase_account

logger = logging.getLogger(__name__)

TOMBSTONE_DISPLAY_NAME = "Former member"

# Explicit registry of every model relation targeting accounts.User.
# A model-enumeration test verifies every concrete FK/M2M pointing to User is registered here.
EXPORTED_USER_RELATIONS: dict[tuple[str, str], str] = {
    ("accounts.User", "groups"): "profile_permissions_excluded_from_personal_export",
    ("accounts.User", "user_permissions"): "profile_permissions_excluded_from_personal_export",
    ("accounts.User", "joined_into"): "joined_accounts",
    ("accounts.ErasureRequest", "user"): "erasure_requests",
    ("accounts.ErasureRequest", "requested_by"): "acted_references.erasure_requests_initiated",
    ("admin.LogEntry", "user"): "staff_admin_log_excluded_from_personal_export",
    ("identity.ProviderAccount", "user"): "provider_accounts",
    ("lti.RegistrationInvite", "created_by"): "acted_references.registration_invites_created",
    ("lti.LTIIdentity", "user"): "lti_identities",
    ("lti.LaunchGrant", "user"): "launch_grants",
    ("lti.DeepLinkSession", "user"): "deep_link_sessions",
    ("lti.EventLineItem", "created_by"): "acted_references.event_line_items_created",
    ("lti.AgsScoreJob", "user"): "ags_score_jobs",
    ("organizations.Organization", "created_by"): "acted_references.organizations_created",
    ("organizations.Membership", "user"): "memberships",
    ("organizations.Follow", "user"): "follows",
    ("organizations.OrganizationApplication", "submitted_by"): "club_applications",
    ("organizations.OrganizationApplication", "reviewer"): (
        "acted_references.club_applications_reviewed"
    ),
    ("organizations.ApplicationFounder", "user"): "club_application_founders",
    ("organizations.OrganizationRenewal", "submitted_by"): "club_renewals",
    ("organizations.OrganizationRenewal", "reviewer"): "acted_references.club_renewals_reviewed",
    # Never the link's token, which is a bearer credential.
    ("organizations.RecordShare", "user"): "record_shares",
    ("organizations.OfficerTermRecord", "user"): "officer_term_records",
    ("badges.BadgeAward", "user"): "badge_awards",
    ("badges.BadgeClass", "created_by"): "acted_references.badge_classes_created",
    ("organizations.Membership", "decision_by"): "acted_references.membership_decisions",
    ("organizations.Membership", "removed_by"): "acted_references.membership_removals",
    ("organizations.Membership", "role_changed_by"): "acted_references.membership_role_changes",
    ("organizations.Membership", "restored_by"): "acted_references.membership_restorations",
    ("organizations.Announcement", "author"): "announcements",
    ("organizations.Announcement", "removed_by"): "acted_references.announcements_removed",
    ("moderation.ContentReport", "reporter"): "content_reports",
    ("moderation.ContentReport", "handled_by"): "acted_references.content_reports_handled",
    (
        "organizations.ContextOrganization",
        "created_by",
    ): "acted_references.context_organizations_created",
    ("media.MediaAsset", "uploaded_by"): "acted_references.media_uploads",
    ("events.Event", "creator"): "acted_references.events_created",
    ("events.EventSeries", "created_by"): "acted_references.event_series_created",
    ("events.Event", "cancelled_by"): "acted_references.events_cancelled",
    ("events.EventReview", "reviewer"): "acted_references.event_reviews",
    ("events.Registration", "user"): "registrations",
    ("events.Registration", "cancelled_by"): "acted_references.registrations_cancelled",
    ("events.Attendance", "checked_in_by"): "acted_references.attendances_checked_in",
    ("events.Attendance", "voided_by"): "acted_references.attendances_voided",
    ("events.Attendance", "restored_by"): "acted_references.attendances_restored",
    ("events.CheckInAttempt", "user"): "checkin_attempts",
    ("events.EventInterest", "user"): "event_interests",
    ("feedback.EventFeedback", "user"): "event_feedback",
    ("events.ContextEvent", "created_by"): "acted_references.context_events_created",
    ("events.CalendarFeedToken", "user"): "calendar_feed_tokens",
    ("connectors.ExternalUser", "user"): "course_data.external_users",
    ("connectors.Program", "created_by"): "acted_references.programs_created",
    ("notifications.OutboundEmail", "user"): "outbound_emails",
    ("notifications.Notification", "user"): "notifications",
    ("notifications.NotificationPreference", "user"): "notification_preferences",
    # Browser and dates only. The endpoint lets anyone push to the device, so it is never exported.
    ("notifications.PushSubscription", "user"): "push_subscriptions",
    ("audit.AuditEvent", "actor"): "audit_events",
    ("integrations.ApiToken", "created_by"): "acted_references.api_tokens_created",
    ("integrations.WebhookEndpoint", "created_by"): ("acted_references.webhook_endpoints_created"),
    ("health.HealthCheckRun", "requested_by"): "acted_references.health_check_runs_requested",
    ("health.SetupAcknowledgement", "acknowledged_by"): "acted_references.setup_acknowledgements",
    ("imports.ImportBatch", "created_by"): "acted_references.imports_created",
    ("imports.ImportBatch", "applied_by"): "acted_references.imports_applied",
    ("imports.ImportedSeat", "decided_by"): "acted_references.imported_seats_decided",
}

ERASED_OR_ANONYMIZED_USER_RELATIONS: dict[tuple[str, str], str] = {
    ("accounts.User", "groups"): "cleared",
    ("accounts.User", "user_permissions"): "cleared",
    ("accounts.User", "joined_into"): "erased_with_the_other_account",
    ("accounts.ErasureRequest", "user"): "kept_tombstone_audit_trail",
    ("accounts.ErasureRequest", "requested_by"): "kept_anonymized_actor",
    # Entries about a person name the record by type and id (see engage.admin_log), so nothing in
    # them has to change.
    ("admin.LogEntry", "user"): "kept_anonymized_staff_admin_log",
    ("identity.ProviderAccount", "user"): "deleted",
    ("lti.RegistrationInvite", "created_by"): "kept_anonymized_actor",
    ("lti.LTIIdentity", "user"): "deleted",
    ("lti.LaunchGrant", "user"): "deleted",
    ("lti.DeepLinkSession", "user"): "deleted",
    ("lti.EventLineItem", "created_by"): "kept_anonymized_actor",
    ("lti.AgsScoreJob", "user"): "deleted",
    ("organizations.Organization", "created_by"): "kept_anonymized_actor",
    ("organizations.Membership", "user"): "kept_anonymized_tombstone",
    ("organizations.Follow", "user"): "deleted",
    # A draft is deleted with its founder rows. A submitted application keeps its record, and
    # only the link to the person who sent it goes.
    ("organizations.OrganizationApplication", "submitted_by"): "drafts_deleted_sent_unlinked",
    ("organizations.OrganizationApplication", "reviewer"): "kept_anonymized_actor",
    ("organizations.ApplicationFounder", "user"): "deleted",
    ("organizations.OrganizationRenewal", "submitted_by"): "kept_anonymized_actor",
    ("organizations.OrganizationRenewal", "reviewer"): "kept_anonymized_actor",
    ("organizations.RecordShare", "user"): "deleted",
    ("organizations.OfficerTermRecord", "user"): "deleted",
    ("badges.BadgeAward", "user"): "deleted",
    ("badges.BadgeClass", "created_by"): "kept_anonymized_actor",
    ("organizations.Membership", "decision_by"): "kept_anonymized_actor",
    ("organizations.Membership", "removed_by"): "kept_anonymized_actor",
    ("organizations.Membership", "role_changed_by"): "kept_anonymized_actor",
    ("organizations.Membership", "restored_by"): "kept_anonymized_actor",
    ("organizations.Announcement", "author"): "cleared_post_kept",
    ("organizations.Announcement", "removed_by"): "kept_anonymized_actor",
    # The report stays for staff. Only the link to the reporter and the details text go.
    ("moderation.ContentReport", "reporter"): "kept_unlinked_details_cleared",
    ("moderation.ContentReport", "handled_by"): "kept_anonymized_actor",
    ("organizations.ContextOrganization", "created_by"): "kept_anonymized_actor",
    ("media.MediaAsset", "uploaded_by"): "kept_asset_uploader_cleared",
    ("events.Event", "creator"): "kept_anonymized_actor",
    ("events.EventSeries", "created_by"): "kept_anonymized_actor",
    ("events.Event", "cancelled_by"): "kept_anonymized_actor",
    ("events.EventReview", "reviewer"): "kept_anonymized_actor",
    ("events.Registration", "user"): "kept_anonymized_tombstone",
    ("events.Registration", "cancelled_by"): "kept_anonymized_actor",
    ("events.Attendance", "checked_in_by"): "kept_anonymized_actor",
    ("events.Attendance", "voided_by"): "kept_anonymized_actor",
    ("events.Attendance", "restored_by"): "kept_anonymized_actor",
    ("events.CheckInAttempt", "user"): "deleted",
    ("events.EventInterest", "user"): "deleted",
    ("feedback.EventFeedback", "user"): "deleted",
    ("events.ContextEvent", "created_by"): "kept_anonymized_actor",
    ("events.CalendarFeedToken", "user"): "deleted",
    ("connectors.ExternalUser", "user"): "unlinked_and_username_cleared",
    ("connectors.Program", "created_by"): "kept_anonymized_actor",
    ("notifications.OutboundEmail", "user"): "deleted",
    ("notifications.Notification", "user"): "deleted",
    ("notifications.NotificationPreference", "user"): "deleted",
    ("notifications.PushSubscription", "user"): "deleted",
    ("audit.AuditEvent", "actor"): "kept_anonymized_actor",
    ("integrations.ApiToken", "created_by"): "kept_anonymized_actor",
    ("integrations.WebhookEndpoint", "created_by"): "kept_anonymized_actor",
    ("health.HealthCheckRun", "requested_by"): "kept_anonymized_actor",
    ("health.SetupAcknowledgement", "acknowledged_by"): "kept_anonymized_actor_note_cleared",
    ("imports.ImportBatch", "created_by"): "kept_anonymized_actor",
    ("imports.ImportBatch", "applied_by"): "kept_anonymized_actor",
    ("imports.ImportedSeat", "decided_by"): "kept_anonymized_actor",
}

# Models about a person that no relation above links to that person's account. The row is theirs
# through another row, an email address or a stored id. Each value is the export section, then what
# erasure does. A test checks that every model with personal data is here or above.
INDIRECT_PERSONAL_DATA: dict[str, tuple[str, str]] = {
    "accounts.User": ("profile", "anonymized_tombstone"),
    "identity.OAuthAttempt": ("oauth_attempts", "deleted"),
    "identity.SAMLAttempt": ("saml_attempts", "deleted"),
    "lti.PendingLaunch": ("pending_launches", "deleted"),
    "events.Attendance": ("attendances", "kept_anonymized_tombstone"),
    "events.RegistrationAnswer": ("registration_answers", "deleted"),
    # Copies of LMS data. The rows stay, but nothing links them to the account.
    "connectors.Enrollment": ("course_data.enrollments", "kept_unlinked"),
    "connectors.CourseGroupMembership": ("course_data.course_group_memberships", "kept_unlinked"),
    "connectors.SiteGroupMembership": ("course_data.site_group_memberships", "kept_unlinked"),
    # The mark is about the install and stays. Its note is free text, so it can name a person.
    "health.SetupAcknowledgement": (
        "acted_references.setup_acknowledgements",
        "note_cleared_with_its_author",
    ),
    "jobs.Job": ("push_notices", "push_notices_deleted_other_jobs_name_ids_only"),
    "notifications.ReminderDispatch": ("reminder_dispatches", "deleted"),
    # The file can name many people, so an erasure cannot take one person out of it.
    "imports.ImportUpload": ("imported_data.rows", "file_purged_within_7_days"),
    "imports.ImportRow": ("imported_data.rows", "deleted"),
    "imports.ImportedPerson": ("imported_data.people", "deleted"),
    "imports.ImportedSeat": ("imported_data.officer_seats", "deleted"),
    # Written by the erasure itself. The hash says nothing to anyone without the server's secret.
    "imports.ErasedImportKey": (
        "imported_data.erased_before",
        "keyed_hash_kept_to_refuse_later_imports",
    ),
}

# Every email address column, and what erasure does with a value equal to the person's address.
# Two of them are contact fields on records that are not about the person, so no relation above
# finds them. Free text is not searched. A test checks that every address column is here.
ERASED_EMAIL_FIELDS: dict[tuple[str, str], str] = {
    ("accounts.User", "email"): "cleared",
    ("lti.PendingLaunch", "email"): "row_deleted",
    ("notifications.OutboundEmail", "to"): "row_deleted",
    ("organizations.Organization", "contact_email"): "cleared",
    ("organizations.OrganizationApplication", "advisor_email"): "cleared_with_advisor_name",
}


# Accounts that one run of a purge erases. Each takes about a tenth of a second, and the worker
# does nothing else in that time. The next run takes the rest.
ACCOUNTS_PER_RUN = 500


def _iso(value: datetime | None) -> str | None:
    """Serialize an optional datetime to ISO 8601 format."""
    return value.isoformat() if value is not None else None


def _pending_launch_filter(user: User) -> Q | None:
    """Build a Q filter matching PendingLaunch rows linked to the user's LTI identities or email."""
    identities = list(
        LTIIdentity.objects.filter(user=user).values_list("registration_id", "subject")
    )
    query = Q()
    has_clause = False
    for reg_id, subject in identities:
        query |= Q(registration_id=reg_id, subject=subject)
        has_clause = True
    if user.email:
        query |= Q(email__iexact=user.email)
        has_clause = True
    return query if has_clause else None


def _saml_attempt_filter(user: User, pending_ids: list[Any]) -> Q | None:
    """Build a Q filter matching SAMLAttempt rows that belong to the user.

    A sign-in belongs to the user when it continues one of their pending launches, or when the
    profile it holds has the user's email or one of their provider accounts. An identity provider
    may release no email, so the email alone would miss some.
    """
    query = Q()
    has_clause = False
    if pending_ids:
        query |= Q(pending_launch_id__in=pending_ids)
        has_clause = True
    if user.email:
        query |= Q(resolved_profile_json__email__iexact=user.email)
        has_clause = True
    accounts = ProviderAccount.objects.filter(user=user).values_list(
        "provider_id", "external_user_id"
    )
    for provider_id, external_user_id in accounts:
        query |= Q(
            provider_id=provider_id, resolved_profile_json__external_user_id=external_user_id
        )
        has_clause = True
    return query if has_clause else None


def _imported_people_for(user: User) -> QuerySet[ImportedPerson]:
    """Return the people an import mapped to one of the user's sign-in identities."""
    query = Q(pk__in=[])
    for provider_id, subject in ProviderAccount.objects.filter(user=user).values_list(
        "provider_id", "external_user_id"
    ):
        query |= Q(login_provider_id=provider_id, subject=subject)
    for registration_id, subject in LTIIdentity.objects.filter(user=user).values_list(
        "registration_id", "subject"
    ):
        query |= Q(lti_registration_id=registration_id, subject=subject)
    return ImportedPerson.objects.filter(query)


def _erased_import_keys_for(user: User) -> list[str]:
    """Return the keys that the user's sign-in identities have on the list of erased people."""
    accounts = ProviderAccount.objects.filter(user=user)
    identities = LTIIdentity.objects.filter(user=user)
    return [
        *(provider_key(*pair) for pair in accounts.values_list("provider", "external_user_id")),
        *(lti_key(*pair) for pair in identities.values_list("registration__issuer", "subject")),
    ]


def _import_rows_for(user: User) -> QuerySet[ImportRow]:
    """Return the review rows about the user, from every kind of import file.

    A people file names a person by their sign-in identity and gives them a source id. The other
    files use only that source id. It is the user's when an import mapped it to them, or when only
    their own row in a people file has it. Two people rows can have one source id by mistake. Then
    nobody can tell who a row of the other files is about, and it is left out.
    """
    identities = Q(pk__in=[])
    for provider_id, subject in ProviderAccount.objects.filter(user=user).values_list(
        "provider_id", "external_user_id"
    ):
        identities |= Q(batch__login_provider_id=provider_id, values__subject=subject)
    for registration_id, subject in LTIIdentity.objects.filter(user=user).values_list(
        "registration_id", "subject"
    ):
        identities |= Q(batch__lti_registration_id=registration_id, values__subject=subject)
    people_rows = ImportRow.objects.filter(identities, batch__kind=ImportKind.PEOPLE)
    own = list(people_rows.values_list("pk", flat=True))
    source_ids = set(_imported_people_for(user).values_list("source_key", "source_id"))
    named = people_rows.exclude(person_source_id="").exclude(action=ImportRow.Action.ERROR)
    for source_key, source_id in set(
        named.values_list("batch__source_key", "person_source_id")
    ).difference(source_ids):
        claimed = (
            ImportedPerson.objects.filter(source_key=source_key, source_id=source_id).exists()
            or ImportRow.objects.filter(
                batch__kind=ImportKind.PEOPLE,
                batch__source_key=source_key,
                person_source_id=source_id,
            )
            .exclude(pk__in=own)
            .exists()
        )
        if not claimed:
            source_ids.add((source_key, source_id))
    query = Q(pk__in=own)
    for source_key, source_id in source_ids:
        query |= Q(batch__source_key=source_key, person_source_id=source_id) & ~Q(
            batch__kind=ImportKind.PEOPLE
        )
    return ImportRow.objects.filter(query)


def _forget_imported_contact(email: str) -> None:
    """Take a person's address out of the imported club data, so a later import cannot restore it.

    The value becomes null, which an import reads as "never write this field". An empty value would
    equal the club's own, and the next file would put the address back.

    Args:
        email: The address of the account being erased.
    """
    for imported in ImportedRecord.objects.select_for_update().filter(
        imported_values__contact_email__iexact=email
    ):
        imported.imported_values["contact_email"] = None
        imported.save(update_fields=["imported_values", "updated_at"])
    for row in ImportRow.objects.select_for_update().filter(values__contact_email__iexact=email):
        row.values["contact_email"] = None
        row.save(update_fields=["values"])


def _push_jobs_for(user: User) -> QuerySet[Job]:
    """Return the queued and finished jobs that push a notice to one of the user's devices.

    The payload repeats the notice's title and link. Webhook jobs are left out: they name people
    only by user id, which points to the tombstone once the account is erased.
    """
    return Job.objects.filter(kind=PUSH_SEND_JOB, payload__user_id=str(user.pk))


def _joined_accounts() -> QuerySet[User]:
    """Return the accounts that were joined to another one and are closed since.

    One that staff opened again can have a user of its own, so it no longer counts as part of the
    other account.
    """
    return User.objects.filter(
        joined_into__isnull=False, is_active=False, deleted_at__isnull=True
    ).order_by("pk")


def _checkin_method(attendance: Attendance, own_accounts: Collection[UUID]) -> str:
    """Name how a check-in was recorded, for the personal data export.

    Args:
        attendance: The check-in.
        own_accounts: The account of the person who asked for the export, and those joined to it.

    Returns:
        ``manager_override``, ``imported`` or ``self_checkin``.
    """
    checked_in_by = attendance.checked_in_by_id
    if checked_in_by is not None and checked_in_by not in own_accounts:
        return "manager_override"
    if checked_in_by is None and attendance.source == RecordSource.IMPORTED:
        return "imported"
    return "self_checkin"


def export_user_data(user: User) -> dict[str, Any]:
    """Assemble a JSON-serializable export of all personal data held for ``user``.

    The accounts that were joined into this one have the same sections, under ``joined_accounts``.

    Secrets, password hashes, token hashes, session digests, and ``ip_hash`` values are
    strictly excluded.

    Args:
        user: The Engage User requesting their data export.

    Returns:
        Dictionary ready for JSON serialization.
    """
    now = timezone.now()
    is_deleted = user.deleted_at is not None

    provider_accounts = [
        {
            "id": str(pa.id),
            "provider_name": pa.provider.name,
            "provider_kind": pa.provider.kind,
            "external_subject": pa.external_user_id,
            "username": pa.username,
            "last_login_at": _iso(pa.last_login_at),
            "created_at": _iso(pa.created_at),
            "updated_at": _iso(pa.updated_at),
        }
        for pa in ProviderAccount.objects.filter(user=user)
        .select_related("provider")
        .order_by("created_at", "id")
    ]

    lti_identities = [
        {
            "id": str(identity.id),
            "issuer": identity.registration.issuer,
            "client_id": identity.registration.client_id,
            "subject": identity.subject,
            "created_at": _iso(identity.created_at),
            "last_seen_at": _iso(identity.last_seen_at),
        }
        for identity in LTIIdentity.objects.filter(user=user)
        .select_related("registration")
        .order_by("created_at", "id")
    ]

    event_interests = [
        {
            "id": str(interest.id),
            "event_id": str(interest.event_id),
            "event_title": interest.event.title,
            "created_at": _iso(interest.created_at),
        }
        for interest in EventInterest.objects.filter(user=user)
        .select_related("event")
        .order_by("created_at", "id")
    ]

    event_feedback = [
        {
            "event_id": str(row.event_id),
            "event_title": row.event.title,
            "rating": row.rating,
            "comment": row.comment,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }
        for row in EventFeedback.objects.filter(user=user)
        .select_related("event")
        .order_by("created_at", "id")
    ]

    follows = [
        {
            "id": str(follow.id),
            "organization_slug": follow.organization.slug,
            "organization_name": follow.organization.name,
            "created_at": _iso(follow.created_at),
        }
        for follow in Follow.objects.filter(user=user)
        .select_related("organization")
        .order_by("created_at", "id")
    ]

    memberships = [
        {
            "id": str(m.id),
            "organization_slug": m.organization.slug,
            "organization_name": m.organization.name,
            "organization_kind": m.organization.kind,
            "role": m.role,
            "state": m.state,
            "origin": m.origin,
            "officer_title": m.officer_title,
            "decision_at": _iso(m.decision_at),
            "removed_at": _iso(m.removed_at),
            "role_changed_at": _iso(m.role_changed_at),
            "restored_at": _iso(m.restored_at),
            "created_at": _iso(m.created_at),
            "updated_at": _iso(m.updated_at),
        }
        for m in Membership.objects.filter(user=user)
        .select_related("organization")
        .order_by("created_at", "id")
    ]

    registrations = [
        {
            "id": str(r.id),
            "event_id": str(r.event_id),
            "event_title": r.event.title,
            "event_starts_at": _iso(r.event.starts_at),
            "status": r.status,
            "registered_at": _iso(r.registered_at),
            "waitlisted_at": _iso(r.waitlisted_at),
            "offer_expires_at": _iso(r.offer_expires_at),
            "cancelled_at": _iso(r.cancelled_at),
            "created_at": _iso(r.created_at),
            "updated_at": _iso(r.updated_at),
        }
        for r in Registration.objects.filter(user=user)
        .select_related("event")
        .order_by("registered_at", "id")
    ]

    # Answers are personal data in the attendee's hands too: they export with the question text.
    registration_answers = [
        {
            "registration_id": str(answer.registration_id),
            "event_id": str(answer.registration.event_id),
            "event_title": answer.registration.event.title,
            "question_label": answer.question.label,
            "question_kind": answer.question.kind,
            "value": answer.value,
            "answered_at": _iso(answer.created_at),
        }
        for answer in RegistrationAnswer.objects.filter(registration__user=user)
        .select_related("registration__event", "question")
        .order_by("registration__registered_at", "question__sort", "id")
    ]

    own_accounts = {
        user.pk,
        *_joined_accounts().filter(joined_into=user).values_list("pk", flat=True),
    }
    attendances = [
        {
            "id": str(att.id),
            "event_id": str(att.registration.event_id),
            "event_title": att.registration.event.title,
            "method": _checkin_method(att, own_accounts),
            "checked_in_at": _iso(att.checked_in_at),
            "time_is_assumed": att.time_is_assumed,
            "voided": att.is_voided,
            "voided_at": _iso(att.voided_at),
            "restored_at": _iso(att.restored_at),
            "note": "",
        }
        for att in Attendance.objects.filter(registration__user=user)
        .select_related("registration__event")
        .order_by("checked_in_at", "id")
    ]

    outbound_emails = [
        {
            "id": str(mail.id),
            "to": mail.to,
            "subject": mail.subject,
            "kind": mail.kind,
            "status": mail.status,
            "created_at": _iso(mail.created_at),
            "sent_at": _iso(mail.sent_at),
        }
        for mail in OutboundEmail.objects.filter(user=user).order_by("created_at", "id")
    ]

    notifications = [
        {
            "id": str(note.id),
            "kind": note.kind,
            "title": note.title,
            "body": note.body,
            "url": note.url,
            "read_at": _iso(note.read_at),
            "created_at": _iso(note.created_at),
        }
        for note in Notification.objects.filter(user=user).order_by("created_at", "id")
    ]

    notification_preferences = [
        {
            "kind": pref.kind,
            "email": pref.email,
            "in_app": pref.in_app,
            "push": pref.push,
            "updated_at": _iso(pref.updated_at),
        }
        for pref in NotificationPreference.objects.filter(user=user).order_by("kind")
    ]

    push_subscriptions = [
        {
            "id": str(sub.id),
            "user_agent": sub.user_agent,
            "created_at": _iso(sub.created_at),
            "last_success_at": _iso(sub.last_success_at),
        }
        for sub in PushSubscription.objects.filter(user=user).order_by("created_at", "id")
    ]

    push_notices = [
        {
            "id": str(job.id),
            "title": job.payload.get("title", ""),
            "url": job.payload.get("url", ""),
            "status": job.status,
            "created_at": _iso(job.created_at),
        }
        for job in _push_jobs_for(user).order_by("created_at", "id")
    ]

    reminder_dispatches = [
        {
            "id": str(dispatch.id),
            "event_id": str(dispatch.registration.event_id),
            "offset": dispatch.offset,
            "sent_at": _iso(dispatch.sent_at),
        }
        for dispatch in ReminderDispatch.objects.filter(registration__user=user)
        .select_related("registration")
        .order_by("sent_at", "id")
    ]

    ext_users = list(
        ExternalUser.objects.filter(user=user)
        .select_related("connector")
        .order_by("connector__name", "id")
    )
    enrollments = [
        {
            "id": str(enr.id),
            "course_id": str(enr.course_id),
            "course_title": enr.course.title or enr.course.short_code,
            "role": enr.role,
            "is_active": enr.is_active,
            "first_seen_at": _iso(enr.first_seen_at),
            "last_seen_at": _iso(enr.last_seen_at),
            "ended_at": _iso(enr.ended_at),
        }
        for enr in Enrollment.objects.filter(external_user__user=user)
        .select_related("course")
        .order_by("first_seen_at", "id")
    ]
    course_group_memberships = [
        {
            "id": str(cgm.id),
            "course_id": str(cgm.group.course_id),
            "group_kind": cgm.group.kind,
            "group_name": cgm.group.name,
        }
        for cgm in CourseGroupMembership.objects.filter(enrollment__external_user__user=user)
        .select_related("group")
        .order_by("group__name", "id")
    ]
    site_group_memberships = [
        {
            "id": str(sgm.id),
            "site_group_name": sgm.site_group.name,
            "connector_name": sgm.site_group.connector.name,
        }
        for sgm in SiteGroupMembership.objects.filter(external_user__user=user)
        .select_related("site_group", "site_group__connector")
        .order_by("site_group__name", "id")
    ]
    course_data = {
        "courses": [
            {
                "course_id": str(item["course_id"]),
                "title": item["title"],
                "role": item["role"],
                "is_active": item["is_active"],
                "synced_at": _iso(item["synced_at"]),
                "groups": item["groups"],
            }
            for item in course_data_for(user)
        ],
        "external_users": [
            {
                "id": str(eu.id),
                "connector_name": eu.connector.name,
                "connector_kind": eu.connector.kind,
                "external_user_id": eu.external_user_id,
                "username": eu.username,
                "last_seen_at": _iso(eu.last_seen_at),
            }
            for eu in ext_users
        ],
        "enrollments": enrollments,
        "course_group_memberships": course_group_memberships,
        "site_group_memberships": site_group_memberships,
    }

    calendar_feed_tokens = [
        {
            "id": str(tok.id),
            "created_at": _iso(tok.created_at),
            "revoked_at": _iso(tok.revoked_at),
        }
        for tok in CalendarFeedToken.objects.filter(user=user).order_by("created_at", "id")
    ]

    # The token is what makes a link work, so it is never exported.
    record_shares = [
        {
            "id": str(share.id),
            "include_unlisted": share.include_unlisted,
            "created_at": _iso(share.created_at),
            "expires_at": _iso(share.expires_at),
            "revoked_at": _iso(share.revoked_at),
        }
        for share in RecordShare.objects.filter(user=user).order_by("created_at", "id")
    ]

    # Past officer seats: the title and dates the student held the seat, for the involvement record.
    officer_term_records = [
        {
            "id": str(seat.id),
            "organization_id": str(seat.organization_id),
            "title": seat.title,
            "started_on": seat.started_on.isoformat(),
            "ended_on": seat.ended_on.isoformat(),
            "created_at": _iso(seat.created_at),
        }
        for seat in OfficerTermRecord.objects.filter(user=user).order_by(
            "started_on", "created_at", "id"
        )
    ]

    # Badges the student earned, revoked ones included. The evidence is the ids the rule counted.
    badge_awards = [
        {
            "id": str(award.id),
            "badge_id": str(award.badge_id),
            "badge_name": award.badge.name,
            "issuer_organization_id": (
                str(award.badge.issuer_id) if award.badge.issuer_id is not None else None
            ),
            "awarded_at": _iso(award.awarded_at),
            "revoked_at": _iso(award.revoked_at),
            "evidence": award.evidence,
        }
        for award in BadgeAward.objects.filter(user=user)
        .select_related("badge")
        .order_by("awarded_at", "id")
    ]

    launch_grants = [
        {
            "id": str(grant.id),
            "registration_issuer": grant.registration.issuer,
            "context_id": str(grant.context_id) if grant.context_id else None,
            "recognized_roles": list(grant.recognized_roles),
            "issued_at": _iso(grant.issued_at),
            "expires_at": _iso(grant.expires_at),
            "elevated_role_expires_at": _iso(grant.elevated_role_expires_at),
            "revoked_at": _iso(grant.revoked_at),
        }
        for grant in LaunchGrant.objects.filter(user=user)
        .select_related("registration")
        .order_by("issued_at", "id")
    ]

    deep_link_sessions = [
        {
            "id": str(dl.id),
            "registration_issuer": dl.registration.issuer,
            "context_id": str(dl.context_id) if dl.context_id else None,
            "accept_multiple": dl.accept_multiple,
            "accept_lineitem": dl.accept_lineitem,
            "framed": dl.framed,
            "expires_at": _iso(dl.expires_at),
            "consumed_at": _iso(dl.consumed_at),
            "created_at": _iso(dl.created_at),
        }
        for dl in DeepLinkSession.objects.filter(user=user)
        .select_related("registration")
        .order_by("created_at", "id")
    ]

    ags_score_jobs = [
        {
            "id": str(job.id),
            "line_item_id": str(job.line_item_id),
            "target_state": job.target_state,
            "status": job.status,
            "event_timestamp": _iso(job.event_timestamp),
            "created_at": _iso(job.created_at),
        }
        for job in AgsScoreJob.objects.filter(user=user).order_by("created_at", "id")
    ]

    checkin_attempts = [
        {
            "id": str(attempt.id),
            "event_id": str(attempt.event_id),
            "failed_count": attempt.failed_count,
            "window_start": _iso(attempt.window_start),
        }
        for attempt in CheckInAttempt.objects.filter(user=user).order_by("id")
    ]

    pending_filter = _pending_launch_filter(user)
    if pending_filter is not None:
        pending_launches_qs = PendingLaunch.objects.filter(pending_filter).select_related(
            "registration"
        )
        pending_launches = [
            {
                "id": str(pl.id),
                "registration_issuer": pl.registration.issuer,
                "subject": pl.subject,
                "message_type": pl.message_type,
                "document_target": pl.document_target,
                "expires_at": _iso(pl.expires_at),
                "consumed_at": _iso(pl.consumed_at),
                "created_at": _iso(pl.created_at),
            }
            for pl in pending_launches_qs.order_by("created_at", "id")
        ]
        oauth_attempts = [
            {
                "id": str(oa.id),
                "provider_name": oa.provider.name,
                "provider_kind": oa.provider.kind,
                "next_path": oa.next_path,
                "expires_at": _iso(oa.expires_at),
                "consumed_at": _iso(oa.consumed_at),
                "created_at": _iso(oa.created_at),
            }
            for oa in OAuthAttempt.objects.filter(pending_launch__in=pending_launches_qs)
            .select_related("provider")
            .order_by("created_at", "id")
        ]
        pending_ids = list(pending_launches_qs.values_list("pk", flat=True))
    else:
        pending_launches = []
        oauth_attempts = []
        pending_ids = []

    # The same rows that erasure deletes, so a sign-in started outside a launch is listed too.
    saml_filter = _saml_attempt_filter(user, pending_ids)
    saml_attempts = (
        [
            {
                "id": str(sa.id),
                "provider_name": sa.provider.name,
                "provider_kind": sa.provider.kind,
                "next_path": sa.next_path,
                "expires_at": _iso(sa.expires_at),
                "consumed_at": _iso(sa.consumed_at),
                "completed_at": _iso(sa.completed_at),
                "created_at": _iso(sa.created_at),
            }
            for sa in SAMLAttempt.objects.filter(saml_filter)
            .select_related("provider")
            .order_by("created_at", "id")
        ]
        if saml_filter is not None
        else []
    )

    audit_events = [
        {
            "id": str(ev.id),
            "at": _iso(ev.at),
            "action": ev.action,
            "object_type": ev.object_type,
            "object_id": ev.object_id,
            "organization_id": str(ev.organization_id) if ev.organization_id else None,
            "changes": ev.changes,
            "request_id": ev.request_id,
        }
        for ev in AuditEvent.objects.filter(actor=user).order_by("at", "id")
    ]

    erasure_requests = [
        {
            "id": str(req.id),
            "status": req.status,
            "reason": req.reason,
            "requested_at": _iso(req.requested_at),
            "completed_at": _iso(req.completed_at),
        }
        for req in ErasureRequest.objects.filter(user=user).order_by("requested_at", "id")
    ]

    imported_data = {
        "people": [
            {
                "source": person.source_key,
                "source_id": person.source_id,
                "subject": person.subject,
                "last_imported_at": _iso(person.last_imported_at),
            }
            for person in _imported_people_for(user).order_by("source_key", "source_id")
        ],
        "rows": [
            {
                "source": row.batch.source_label,
                "kind": row.batch.kind,
                "uploaded_at": _iso(row.batch.created_at),
                "values": row.values,
                "result": row.action,
            }
            for row in _import_rows_for(user)
            .select_related("batch")
            .order_by("batch__created_at", "row_number")
        ],
        "officer_seats": [
            {
                "organization_slug": seat.membership.organization.slug,
                "officer_title": seat.officer_title,
                "ends_on": seat.ends_on.isoformat() if seat.ends_on else None,
                "outcome": seat.outcome,
                "decided_at": _iso(seat.decided_at),
            }
            for seat in ImportedSeat.objects.filter(membership__user=user)
            .select_related("membership__organization")
            .order_by("id")
        ],
        # Only someone who signed in again after an erasure has any.
        "erased_before": [
            _iso(key.created_at)
            for key in ErasedImportKey.objects.filter(
                key_hash__in=_erased_import_keys_for(user)
            ).order_by("created_at")
        ],
    }

    acted_references = {
        "imports_created": [
            str(pk)
            for pk in ImportBatch.objects.filter(created_by=user)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        ],
        "imports_applied": [
            str(pk)
            for pk in ImportBatch.objects.filter(applied_by=user)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        ],
        "imported_seats_decided": [
            str(pk)
            for pk in ImportedSeat.objects.filter(decided_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "badge_classes_created": [
            str(pk)
            for pk in BadgeClass.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "api_tokens_created": [
            str(pk)
            for pk in ApiToken.objects.filter(created_by=user)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        ],
        "webhook_endpoints_created": [
            str(pk)
            for pk in WebhookEndpoint.objects.filter(created_by=user)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        ],
        "health_check_runs_requested": [
            {"requested_at": _iso(created_at)}
            for created_at in HealthCheckRun.objects.filter(requested_by=user)
            .order_by("created_at", "id")
            .values_list("created_at", flat=True)
        ],
        "setup_acknowledgements": [
            {"item": row.key, "note": row.note, "acknowledged_at": _iso(row.acknowledged_at)}
            for row in SetupAcknowledgement.objects.filter(acknowledged_by=user).order_by("key")
        ],
        "organizations_created": [
            str(pk)
            for pk in Organization.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "context_organizations_created": [
            str(pk)
            for pk in ContextOrganization.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "media_uploads": [
            {
                "id": str(asset.pk),
                "kind": asset.kind,
                "organization_id": str(asset.organization_id),
                "content_type": asset.content_type,
                "width": asset.width,
                "height": asset.height,
                "bytes": asset.bytes,
                "alt_text": asset.alt_text,
                "created_at": _iso(asset.created_at),
            }
            for asset in MediaAsset.objects.filter(uploaded_by=user).order_by("created_at", "id")
        ],
        "events_created": [
            str(pk)
            for pk in Event.objects.filter(creator=user).order_by("id").values_list("id", flat=True)
        ],
        "event_series_created": [
            str(pk)
            for pk in EventSeries.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "events_cancelled": [
            str(pk)
            for pk in Event.objects.filter(cancelled_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "registrations_cancelled": [
            str(pk)
            for pk in Registration.objects.filter(cancelled_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "event_reviews": [
            str(pk)
            for pk in EventReview.objects.filter(reviewer=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "attendances_checked_in": [
            str(pk)
            for pk in Attendance.objects.filter(checked_in_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "attendances_voided": [
            str(pk)
            for pk in Attendance.objects.filter(voided_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "attendances_restored": [
            str(pk)
            for pk in Attendance.objects.filter(restored_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "context_events_created": [
            str(pk)
            for pk in ContextEvent.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "membership_decisions": [
            str(pk)
            for pk in Membership.objects.filter(decision_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "membership_removals": [
            str(pk)
            for pk in Membership.objects.filter(removed_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "membership_role_changes": [
            str(pk)
            for pk in Membership.objects.filter(role_changed_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "membership_restorations": [
            str(pk)
            for pk in Membership.objects.filter(restored_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "programs_created": [
            str(pk)
            for pk in Program.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "registration_invites_created": [
            str(pk)
            for pk in RegistrationInvite.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "event_line_items_created": [
            str(pk)
            for pk in EventLineItem.objects.filter(created_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "erasure_requests_initiated": [
            str(pk)
            for pk in ErasureRequest.objects.filter(requested_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "announcements_removed": [
            str(pk)
            for pk in Announcement.objects.filter(removed_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "content_reports_handled": [
            str(pk)
            for pk in ContentReport.objects.filter(handled_by=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "club_applications_reviewed": [
            str(pk)
            for pk in OrganizationApplication.objects.filter(reviewer=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
        "club_renewals_reviewed": [
            str(pk)
            for pk in OrganizationRenewal.objects.filter(reviewer=user)
            .order_by("id")
            .values_list("id", flat=True)
        ],
    }

    club_applications = [
        {
            "id": str(application.pk),
            "proposed_name": application.proposed_name,
            "proposed_slug": application.proposed_slug,
            "purpose": application.purpose,
            "category": application.category,
            "advisor_name": application.advisor_name,
            "advisor_email": application.advisor_email,
            "status": application.status,
            "review_comment": application.review_comment,
            "submitted_at": _iso(application.submitted_at),
            "reviewed_at": _iso(application.reviewed_at),
            "created_at": _iso(application.created_at),
        }
        for application in OrganizationApplication.objects.filter(submitted_by=user).order_by(
            "created_at", "id"
        )
    ]

    club_application_founders = [
        {
            "id": str(founder.pk),
            "application_id": str(founder.application_id),
            "proposed_name": founder.application.proposed_name,
            "confirmed_at": _iso(founder.confirmed_at),
            "created_at": _iso(founder.created_at),
        }
        for founder in ApplicationFounder.objects.filter(user=user)
        .select_related("application")
        .order_by("created_at", "id")
    ]

    club_renewals = [
        {
            "id": str(renewal.pk),
            "organization_slug": renewal.organization.slug,
            "term": renewal.term.name,
            "status": renewal.status,
            "comment": renewal.comment,
            "submitted_at": _iso(renewal.submitted_at),
            "reviewed_at": _iso(renewal.reviewed_at),
        }
        for renewal in OrganizationRenewal.objects.filter(submitted_by=user)
        .select_related("organization", "term")
        .order_by("submitted_at", "id")
    ]

    announcements = [
        {
            "id": str(post.pk),
            "organization_id": str(post.organization_id),
            "title": post.title,
            "body": post.body,
            "audience": post.audience,
            "published_at": _iso(post.published_at),
            "edited_at": _iso(post.edited_at),
            "removed_at": _iso(post.removed_at),
        }
        for post in Announcement.objects.filter(author=user).order_by("published_at", "id")
    ]

    # Own reports only. Staff notes and who handled a report are not the reporter's data.
    content_reports = [
        {
            "id": str(report.pk),
            "target_type": report.target_type,
            "target_id": str(report.target_id),
            "reason": report.reason,
            "details": report.details,
            "status": report.status,
            "created_at": _iso(report.created_at),
            "handled_at": _iso(report.handled_at),
        }
        for report in ContentReport.objects.filter(reporter=user).order_by("created_at", "id")
    ]

    return {
        "exported_at": now.isoformat(),
        "profile": {
            "id": str(user.id),
            "email": None if is_deleted else user.email,
            "display_name": TOMBSTONE_DISPLAY_NAME if is_deleted else user.display_name,
            "date_joined": _iso(user.date_joined),
            "unclaimed_since": _iso(user.unclaimed_since),
            "deleted_at": _iso(user.deleted_at),
            "share_course_signals": user.share_course_signals,
            "is_active": user.is_active,
            "is_staff": user.is_staff,
        },
        "provider_accounts": provider_accounts,
        "lti_identities": lti_identities,
        "memberships": memberships,
        "follows": follows,
        "club_applications": club_applications,
        "club_application_founders": club_application_founders,
        "club_renewals": club_renewals,
        "event_interests": event_interests,
        "event_feedback": event_feedback,
        "registrations": registrations,
        "registration_answers": registration_answers,
        "attendances": attendances,
        "outbound_emails": outbound_emails,
        "notifications": notifications,
        "notification_preferences": notification_preferences,
        "push_subscriptions": push_subscriptions,
        "push_notices": push_notices,
        "announcements": announcements,
        "content_reports": content_reports,
        "reminder_dispatches": reminder_dispatches,
        "course_data": course_data,
        "calendar_feed_tokens": calendar_feed_tokens,
        "record_shares": record_shares,
        "officer_term_records": officer_term_records,
        "badge_awards": badge_awards,
        "imported_data": imported_data,
        "launch_grants": launch_grants,
        "deep_link_sessions": deep_link_sessions,
        "ags_score_jobs": ags_score_jobs,
        "checkin_attempts": checkin_attempts,
        "pending_launches": pending_launches,
        "oauth_attempts": oauth_attempts,
        "saml_attempts": saml_attempts,
        "audit_events": audit_events,
        "erasure_requests": erasure_requests,
        "acted_references": acted_references,
        "joined_accounts": [
            export_user_data(account) for account in _joined_accounts().filter(joined_into=user)
        ],
    }


def _lock_person(user: User) -> tuple[User, list[User]]:
    """Lock an account and the accounts that were joined into it, in primary-key order.

    A join locks two accounts in that order as well. One that ends between the read and the lock
    adds an account that can come first, so the locks are let go and taken again.

    Args:
        user: The account.

    Returns:
        The locked account, and the locked accounts that were joined into it.
    """
    joined = _joined_accounts().filter(joined_into=user)
    wanted = {user.pk, *joined.values_list("pk", flat=True)}
    while True:
        with transaction.atomic():
            rows = User.objects.select_for_update(no_key=True).filter(pk__in=wanted).order_by("pk")
            locked = {row.pk: row for row in rows}
            now_joined = list(joined.values_list("pk", flat=True))
            if wanted.issuperset(now_joined):
                return locked[user.pk], [locked[pk] for pk in now_joined]
            transaction.set_rollback(True)
        wanted.update(now_joined)


def _lock_erasure_scope(users: Sequence[User], *, now: datetime) -> None:
    """Lock the Event and Organization rows that an erasure of some accounts changes.

    The caller holds the User rows and must take this before any Membership or Registration row.
    Event rows come first, then Organization rows, each set in primary-key order. Event services
    lock an event together with its organization, so an erasure that locked a club before the
    events could wait on a registration that holds the event while that registration waits on the
    club. The sets are read before they are locked, so rows created after the read are not covered.
    The clubs are those of the users' open memberships, and any that show a user's email address
    as their contact.

    Args:
        users: The locked accounts being erased, all of one person.
        now: Erasure timestamp; events starting after it are treated as future. Pass the same
            value the erasure uses for its scans, so the lock set and the scans agree.
    """
    event_ids = list(
        Registration.objects.filter(
            user__in=users,
            status__in=(Registration.Status.REGISTERED, *Registration.WAITING_STATUSES),
            event__starts_at__gt=now,
        )
        .order_by()
        .values_list("event_id", flat=True)
        .distinct()
    )
    if event_ids:
        list(Event.objects.select_for_update().filter(pk__in=event_ids).order_by("pk"))
    org_ids = list(
        Membership.objects.filter(
            user__in=users,
            state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
        )
        .order_by()
        .values_list("organization_id", flat=True)
        .distinct()
    )
    clubs = Q(pk__in=org_ids)
    for user in users:
        if user.email:
            clubs |= Q(contact_email__iexact=user.email)
    list(Organization.objects.select_for_update().filter(clubs).order_by("pk"))


def _end_memberships_for_erasure(user: User, *, actor: User | None, now: datetime) -> int:
    """Set the user's active and pending memberships to LEFT and demote any officer role.

    The caller already holds the Organization rows from ``_lock_erasure_scope``, so the membership
    rows are locked after them, the order every membership writer uses. A concurrent leave or
    officer change cannot interleave. No email is queued.

    Args:
        user: The locked User being erased.
        actor: Acting user recorded on the audit event and role change, or None for a system run.
        now: Timestamp applied to rows whose role changed.

    Returns:
        Number of memberships changed.
    """
    open_states = [Membership.State.ACTIVE, Membership.State.PENDING]
    memberships = (
        Membership.objects.select_for_update(of=("self",))
        .select_related("organization")
        .filter(user=user, state__in=open_states)
        .order_by("pk")
    )
    changed = 0
    for membership in memberships:
        old_state = membership.state
        old_role = membership.role
        clear_officer_seat(membership)
        membership.state = Membership.State.LEFT
        membership.role = Membership.Role.MEMBER
        if old_role != membership.role:
            membership.role_changed_by = actor
            membership.role_changed_at = now
        membership.save()
        record(
            "membership.left",
            membership,
            actor=actor,
            organization=membership.organization,
            changes={
                "user_id": str(user.pk),
                "state": [old_state, Membership.State.LEFT],
                "role": [old_role, Membership.Role.MEMBER],
                "reason": "user_erased",
            },
        )
        changed += 1
    return changed


def _cancel_future_registrations_for_erasure(
    user: User, *, actor: User | None, now: datetime
) -> int:
    """Cancel the user's registered seats for events that have not started yet.

    The caller holds the Event rows from ``_lock_erasure_scope``, so the registrations are locked
    after them. A registration that already has live (checked in and not voided) attendance is
    kept, because check-in opens before the start time and cancelling it would orphan the
    attendance. Past registrations and every attendance row are left unchanged. No email is queued;
    this does not call ``cancel_registration``, which emails.

    Args:
        user: The locked User being erased.
        actor: Acting user recorded on the cancellation, or None for a system run.
        now: Erasure timestamp; events starting after it are treated as future.

    Returns:
        Number of registrations cancelled.
    """
    live_attendance = Attendance.objects.filter(
        registration=OuterRef("pk"),
        checked_in_at__isnull=False,
        voided_at__isnull=True,
    )
    registrations = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("event__organization")
        .filter(
            user=user,
            status__in=(Registration.Status.REGISTERED, *Registration.WAITING_STATUSES),
            event__starts_at__gt=now,
        )
        .filter(~Exists(live_attendance))
        .order_by("pk")
    )
    changed = 0
    freed_events: dict[Any, Event] = {}
    for registration in registrations:
        previous = registration.status
        registration.status = Registration.Status.CANCELLED
        registration.cancelled_by = actor
        registration.cancelled_at = now
        registration.waitlisted_at = None
        registration.offer_expires_at = None
        registration.save()
        record(
            "registration.cancelled",
            registration,
            actor=actor,
            changes={
                "user_id": str(user.pk),
                "event_id": str(registration.event_id),
                "status": [previous, Registration.Status.CANCELLED],
                "reason": "user_erased",
            },
        )
        if previous in (Registration.Status.REGISTERED, Registration.Status.OFFERED):
            freed_events[registration.event_id] = registration.event
        changed += 1
    # A freed seat goes to the next waitlisted person. The event rows are already locked above.
    for freed_event in freed_events.values():
        _promote_waitlist(freed_event)
    return changed


def _existing_erasure_record(
    locked: User, *, requested_by: User | None, reason: str
) -> ErasureRequest:
    """Return the completed erasure of an account that is already erased.

    Creates a completed record only when the account has none, which covers accounts erased
    before erasure records existed.

    Args:
        locked: The locked, already erased User.
        requested_by: Acting User recorded if a record must be created.
        reason: Reason recorded if a record must be created.

    Returns:
        The latest completed ErasureRequest for the account.
    """
    existing = (
        ErasureRequest.objects.filter(
            user=locked,
            status=ErasureRequest.Status.COMPLETED,
        )
        .order_by("-completed_at", "-requested_at")
        .first()
    )
    if existing is not None:
        return existing
    return ErasureRequest.objects.create(
        user=locked,
        requested_by=requested_by,
        reason=reason,
        status=ErasureRequest.Status.COMPLETED,
        completed_at=locked.deleted_at,
    )


_ERASED_SUBMITTER_COMMENT = "The applicant closed their account, so this application was closed."


def _tombstone_locked_user(
    locked: User,
    *,
    requested_by: User | None,
    reason: str,
    now: datetime,
    block_reimport: bool = True,
) -> ErasureRequest:
    """Tombstone a live account whose User row and erasure scope the caller has locked.

    Every step uses the one ``now`` that the caller passed to ``_lock_erasure_scope``. The
    membership and registration scans therefore match the locked set, and no later Event lock is
    taken after the Organization locks.

    Args:
        locked: The locked, live User being erased.
        requested_by: Acting User initiating the erasure, or None for CLI.
        reason: Short reason string, already trimmed, stored on the ErasureRequest and AuditEvent.
        now: Erasure timestamp shared with the scope lock.
        block_reimport: Whether later import files must leave the person out.

    Returns:
        Completed ErasureRequest instance.
    """
    actor = locked if (requested_by is not None and requested_by.pk == locked.pk) else requested_by
    # Before the memberships, because club rows are always locked first. An account without an
    # address is skipped here and below, because a blank value would match every blank field.
    if locked.email:
        Organization.objects.filter(contact_email__iexact=locked.email).update(
            contact_email="", updated_at=now
        )
    _end_memberships_for_erasure(locked, actor=actor, now=now)
    _cancel_future_registrations_for_erasure(locked, actor=actor, now=now)
    pending_filter = _pending_launch_filter(locked)
    pending_ids: list[Any] = []
    if pending_filter is not None:
        pending_ids = list(
            PendingLaunch.objects.filter(pending_filter).values_list("pk", flat=True)
        )
        if pending_ids:
            OAuthAttempt.objects.filter(pending_launch_id__in=pending_ids).delete()

    saml_filter = _saml_attempt_filter(locked, pending_ids)
    if saml_filter is not None:
        SAMLAttempt.objects.filter(saml_filter).delete()
    if pending_ids:
        PendingLaunch.objects.filter(pk__in=pending_ids).delete()

    # A draft goes with its founder rows. An application still waiting for staff, or for changes,
    # is declined, so its name and web address are not reserved for an account that is gone. A
    # decided application or a renewal keeps its record, and only the link to the person who sent
    # or decided it is cleared.
    OrganizationApplication.objects.filter(
        submitted_by=locked, status=OrganizationApplication.Status.DRAFT
    ).delete()
    for application in list(
        OrganizationApplication.objects.filter(
            submitted_by=locked,
            status__in=(
                OrganizationApplication.Status.SUBMITTED,
                OrganizationApplication.Status.CHANGES_REQUESTED,
            ),
        )
    ):
        previous = application.status
        application.status = OrganizationApplication.Status.DECLINED
        application.review_comment = _ERASED_SUBMITTER_COMMENT
        application.save(update_fields=["status", "review_comment", "updated_at"])
        record(
            "club_application.reviewed",
            application,
            changes={"status": [previous, application.status], "reason": "submitter_erased"},
        )
    ApplicationFounder.objects.filter(user=locked).delete()
    OrganizationApplication.objects.filter(submitted_by=locked).update(submitted_by=None)
    OrganizationApplication.objects.filter(reviewer=locked).update(reviewer=None)
    OrganizationRenewal.objects.filter(submitted_by=locked).update(submitted_by=None)
    OrganizationRenewal.objects.filter(reviewer=locked).update(reviewer=None)
    if locked.email:
        # The address shows that the advisor is this person, so the name beside it goes too.
        OrganizationApplication.objects.filter(advisor_email__iexact=locked.email).update(
            advisor_name="", advisor_email="", updated_at=now
        )

    target_user_id = str(locked.pk)
    for ev in AuditEvent.objects.filter(changes__user_id=target_user_id):
        if isinstance(ev.changes, dict) and "display_name" in ev.changes:
            updated_changes = dict(ev.changes)
            updated_changes["display_name"] = TOMBSTONE_DISPLAY_NAME
            AuditEvent.objects.filter(pk=ev.pk).update(changes=updated_changes)

    LaunchGrant.objects.filter(user=locked).delete()
    DeepLinkSession.objects.filter(user=locked).delete()
    AgsScoreJob.objects.filter(user=locked).delete()
    # The identities say which imported rows are about this person, so the rows go first.
    _import_rows_for(locked).delete()
    _imported_people_for(locked).delete()
    ImportedSeat.objects.filter(membership__user=locked).delete()
    if locked.email:
        _forget_imported_contact(locked.email)
    if block_reimport:
        keep_out(_erased_import_keys_for(locked))
    LTIIdentity.objects.filter(user=locked).delete()
    ProviderAccount.objects.filter(user=locked).delete()
    CalendarFeedToken.objects.filter(user=locked).delete()
    RecordShare.objects.filter(user=locked).delete()
    OfficerTermRecord.objects.filter(user=locked).delete()
    BadgeAward.objects.filter(user=locked).delete()
    CheckInAttempt.objects.filter(user=locked).delete()
    Follow.objects.filter(user=locked).delete()
    EventInterest.objects.filter(user=locked).delete()
    EventFeedback.objects.filter(user=locked).delete()
    OutboundEmail.objects.filter(user=locked).delete()
    Notification.objects.filter(user=locked).delete()
    NotificationPreference.objects.filter(user=locked).delete()
    PushSubscription.objects.filter(user=locked).delete()
    _push_jobs_for(locked).delete()
    ReminderDispatch.objects.filter(registration__user=locked).delete()
    RegistrationAnswer.objects.filter(registration__user=locked).delete()
    ExternalUser.objects.filter(user=locked).update(user=None, username="")
    # The image stays on the club's profile; only the link to the uploader is removed.
    MediaAsset.objects.filter(uploaded_by=locked).update(uploaded_by=None)
    # The post stays for members; only the link to the author goes.
    Announcement.objects.filter(author=locked).update(author=None)
    # An open report still reaches staff. Only the reporter link and the free text go.
    ContentReport.objects.filter(reporter=locked).update(reporter=None, details="")
    ContentReport.objects.filter(handled_by=locked).update(handled_by=None)
    SetupAcknowledgement.objects.filter(acknowledged_by=locked).update(note="")
    locked.groups.clear()
    locked.user_permissions.clear()

    locked.email = None
    locked.display_name = TOMBSTONE_DISPLAY_NAME
    locked.is_active = False
    locked.is_staff = False
    locked.is_superuser = False
    locked.share_course_signals = False
    locked.last_login = None
    locked.unclaimed_since = None
    locked.deleted_at = now
    locked.set_unusable_password()
    locked.save()

    erasure_req = ErasureRequest.objects.create(
        user=locked,
        requested_by=requested_by,
        reason=reason,
        status=ErasureRequest.Status.COMPLETED,
        completed_at=now,
    )
    record(
        "user.erased",
        locked,
        actor=actor,
        changes={
            "reason": reason,
            "tombstone": True,
            "erasure_request_id": erasure_req.pk,
        },
    )
    return erasure_req


def erase_user(
    user: User,
    *,
    requested_by: User | None = None,
    reason: str = "",
    block_reimport: bool = True,
) -> ErasureRequest:
    """Anonymize a user into an inactive tombstone and remove linked auth/transient PII.

    The accounts that were joined into this one are erased with it, because the person's name and
    whatever a join does not move are still there.

    Locks are taken in one order: the User rows (without key, so foreign-key checks from event
    writers do not wait on them), then the Events of future registrations, then the clubs of open
    memberships and those that show the user's address as their contact, then the membership and
    registration rows. The scope is read and locked once, at the timestamp the erasure uses, so
    the cancel and membership scans cover exactly the rows that were locked.

    Active and pending memberships become ``LEFT`` and any officer role is demoted, so the
    account no longer counts toward an organization's officer quorum. Registrations for events
    that have not started are cancelled, except where the registration already has live
    attendance. Past registrations, attendance records, audit events, and authored
    organization/event foreign keys are preserved for institutional integrity and resolve to
    ``"Former member"``. No email is queued to the user. A club contact address or application
    advisor equal to the user's email address is cleared.
    External identities (``ProviderAccount``, ``LTIIdentity``) are deleted so any future SSO or
    LTI login creates a fresh account instead of reviving the tombstone. A keyed hash of each one
    stays, so a later import file cannot bring the person back.

    An account that is already erased returns its completed ErasureRequest and changes nothing.

    Args:
        user: Target User instance to erase.
        requested_by: Acting User initiating the erasure, or None for CLI.
        reason: Short reason string stored on the ErasureRequest and AuditEvent.
        block_reimport: Whether later import files must leave the person out. False when nobody
            asked for the erasure.

    Returns:
        Completed ErasureRequest instance.
    """
    clean_reason = reason.strip()[:255]
    with transaction.atomic():
        locked, joined = _lock_person(user)
        if locked.deleted_at is not None:
            erasure_req = _existing_erasure_record(
                locked, requested_by=requested_by, reason=clean_reason
            )
        else:
            now = timezone.now()
            _lock_erasure_scope([locked, *joined], now=now)
            erasure_req, *_ = [
                _tombstone_locked_user(
                    account,
                    requested_by=requested_by,
                    reason=clean_reason,
                    now=now,
                    block_reimport=block_reimport,
                )
                for account in (locked, *joined)
            ]

    # Existing sessions of the erased user stop authenticating without a table scan: is_active is
    # False, and the unusable password changes the session auth hash. Expired rows are removed by
    # engage_purge_expired.
    user.refresh_from_db()
    return erasure_req


def erase_own_account(user: User) -> ErasureRequest:
    """Erase the signed-in user's own account, unless they are a club's only officer.

    One transaction takes the User rows, then the Event and Organization locks for the erasure
    scope, then the officer check, then the tombstone. The scope and the timestamp are computed
    once, so the scan that ends memberships and cancels seats matches the rows that were locked.
    The order matches erase_user.

    Args:
        user: The signed-in User erasing their own account.

    Returns:
        Completed ErasureRequest instance.

    Raises:
        ValidationError: If the user is the only live active officer of an active organization.
    """
    with transaction.atomic():
        locked, joined = _lock_person(user)
        if locked.deleted_at is not None:
            erasure_req = _existing_erasure_record(locked, requested_by=user, reason="self_service")
        else:
            now = timezone.now()
            _lock_erasure_scope([locked, *joined], now=now)
            ensure_can_erase_account(locked)
            erasure_req, *_ = [
                _tombstone_locked_user(account, requested_by=user, reason="self_service", now=now)
                for account in (locked, *joined)
            ]

    user.refresh_from_db()
    return erasure_req


def accounts_still_joined(erased: Iterable[UUID]) -> list[UUID]:
    """Find the accounts that erased ones were joined to and that are not erased.

    An erasure of the account that a person uses covers the older ones, but not the other way round.

    Args:
        erased: Primary keys of accounts that were erased.

    Returns:
        Primary keys of the other accounts of the same people.
    """
    others = User.objects.filter(joined_accounts__in=list(erased), deleted_at__isnull=True)
    return list(others.order_by("pk").values_list("pk", flat=True).distinct())


def purge_joined_accounts(*, dry_run: bool = False) -> int:
    """Erase accounts that were joined into an account that is erased.

    An erasure takes the joined accounts with it. Releases before v0.4.0 did not know them, so they
    are left behind for a person who was erased then.

    Args:
        dry_run: When True, only count what would be erased.

    Returns:
        The number of accounts.
    """
    left_behind = _joined_accounts().filter(joined_into__deleted_at__isnull=False)
    if dry_run:
        return left_behind.count()
    erased = 0
    for pk in list(left_behind.values_list("pk", flat=True)[:ACCOUNTS_PER_RUN]):
        with transaction.atomic():
            # Since the list was made, staff can have opened the account again.
            rows = left_behind.select_for_update(no_key=True, of=("self",))
            account = rows.filter(pk=pk).first()
            if account is not None:
                erase_user(account, reason="joined_account_erased")
                erased += 1
    return erased
