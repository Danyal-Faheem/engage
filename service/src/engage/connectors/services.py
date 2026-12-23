"""Business domain services for LMS connectors, course synchronization, and worker queuing."""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from itertools import islice
from typing import Any, Literal, cast

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.models import Case, Exists, Max, OuterRef, QuerySet, Subquery, When
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import (
    Capability,
    RemoteCourse,
    RemoteGroup,
    SiteGroupAdapter,
    get_adapter,
    nrps_course_external_id,
)
from engage.connectors.http import ConnectorHttpError
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SiteGroup,
    SiteGroupMembership,
    SyncJob,
)
from engage.http_guard import normalize_site_url
from engage.identity.models import ProviderAccount
from engage.lti.models import LTIContext, LTIDeployment, LTIIdentity, PendingLaunch
from engage.organizations.models import Membership, Organization
from engage.organizations.services import SpaceChanges, ensure_space, reconcile_space_memberships

logger = logging.getLogger(__name__)


@dataclass
class SyncResult:
    """Outcome of a synchronization operation.

    Attributes:
        status: Execution status ("succeeded", "failed", "skipped").
        error_code: Stable machine-readable error category if failed.
        counters: Metric counters from the synchronization run.
        error_detail: Bounded, PII-free description of the failure, if any.
    """

    status: str
    error_code: str = ""
    counters: dict[str, Any] = field(default_factory=dict)
    error_detail: str = ""


def _hand_over_lti_context(native_course: Course, context: LTIContext) -> None:
    """Bind ``context`` to a native course, detaching any LTI_NRPS course that held it.

    Must be called inside an active ``transaction.atomic()`` block. Preserves
    ``OneToOneField`` uniqueness on both ``Course.lti_context`` and ``Course.space``.

    Args:
        native_course: Native (OPENEDX/MOODLE) Course claiming ``context``.
        context: Target LTIContext to transfer.
    """
    if native_course.connector.kind == Connector.Kind.LTI_NRPS:
        return
    locked_native = (
        Course.objects.select_for_update(of=("self",))
        .select_related("space")
        .get(pk=native_course.pk)
    )
    if locked_native.lti_context_id == context.id:
        return
    if locked_native.lti_context_id is not None:
        logger.warning(
            "Course %s is already linked to LTIContext %s; refusing handover to %s",
            locked_native.pk,
            locked_native.lti_context_id,
            context.id,
        )
        return
    nrps_course = (
        Course.objects.select_for_update(of=("self",))
        .select_related("space")
        .filter(lti_context=context, connector__kind=Connector.Kind.LTI_NRPS)
        .exclude(pk=locked_native.pk)
        .first()
    )
    transferred_space: Organization | None = None
    if nrps_course is not None:
        Enrollment.objects.filter(course=nrps_course, is_active=True).update(
            is_active=False, ended_at=timezone.now()
        )
        nrps_space = nrps_course.space
        nrps_course.lti_context = None
        nrps_course.tracked = False
        nrps_update_fields = ["lti_context", "tracked", "updated_at"]
        if nrps_space is not None:
            nrps_course.space = None
            nrps_update_fields.append("space")
        nrps_course.save(update_fields=nrps_update_fields)

        if nrps_space is not None:
            if locked_native.space_id is None:
                locked_native.space = nrps_space
                transferred_space = nrps_space
            else:
                locked_space = Organization.objects.select_for_update().get(pk=nrps_space.pk)
                if locked_space.status == Organization.Status.ACTIVE:
                    locked_space.status = Organization.Status.ARCHIVED
                    locked_space.save(update_fields=["status", "updated_at"])

    native_update_fields: list[str] = ["lti_context"]
    locked_native.lti_context = context
    if transferred_space is not None:
        native_update_fields.append("space")
    locked_native.save(update_fields=[*native_update_fields, "updated_at"])
    native_course.lti_context = context
    native_course.lti_context_id = context.id
    if transferred_space is not None:
        native_course.space = transferred_space
        native_course.space_id = transferred_space.pk


@transaction.atomic
def reconcile_spaces(course: Course, *, reactivate: bool = False) -> SpaceChanges:
    """Reconcile organization spaces associated with a course.

    Creates and synchronizes dedicated spaces for the course and any eligible
    groups (section, cohort, team, group) according to connector settings.
    Maintains strict locking hierarchy by acquiring space locks in ascending PK order.

    Args:
        course: Mirrored Course model instance.
        reactivate: True when the course has just returned from ARCHIVED to ACTIVE. Archived
            spaces of this course are then made active again. Staff-archived spaces of a
            course that never left ACTIVE are not passed here, so they stay archived.

    Returns:
        SpaceChanges instance summarizing all membership modifications applied.
    """
    now = timezone.now()
    is_archived = course.status == Course.Status.ARCHIVED or _past_archive_window(
        course.ends_at, now
    )

    if is_archived:
        if course.status != Course.Status.ARCHIVED:
            course.status = Course.Status.ARCHIVED
            course.save(update_fields=["status", "updated_at"])
        spaces_to_archive_pks = [
            pk
            for pk in [
                course.space_id,
                *course.groups.filter(space__isnull=False).values_list("space_id", flat=True),
            ]
            if pk is not None
        ]
        if spaces_to_archive_pks:
            locked_spaces = list(
                Organization.objects.select_for_update()
                .filter(pk__in=sorted(spaces_to_archive_pks))
                .order_by("pk")
            )
            for space in locked_spaces:
                if space.status == Organization.Status.ACTIVE:
                    space.status = Organization.Status.ARCHIVED
                    space.save(update_fields=["status", "updated_at"])
            if course.space is not None and course.space.status != Organization.Status.ARCHIVED:
                course.space.status = Organization.Status.ARCHIVED
        return SpaceChanges()

    # Course ↔ LTIContext link
    if (
        course.lti_context_id is None
        and course.connector.registration_id is not None
        and course.connector.kind != Connector.Kind.LTI_NRPS
        and bool(course.external_id)
    ):
        adapter = get_adapter(course.connector)
        candidate_contexts = (
            LTIContext.objects.select_related("deployment")
            .filter(
                models.Q(lms_course_id=course.external_id)
                | models.Q(context_id=course.external_id),
                deployment__registration=course.connector.registration,
            )
            .filter(
                models.Q(course__isnull=True)
                | models.Q(course__connector__kind=Connector.Kind.LTI_NRPS)
            )
        )
        ctx = next(
            (
                candidate
                for candidate in candidate_contexts
                if adapter.external_course_id_for(candidate) == course.external_id
            ),
            None,
        )
        if ctx is not None:
            try:
                with transaction.atomic():
                    _hand_over_lti_context(course, ctx)
            except IntegrityError:
                course.lti_context = None
                course.lti_context_id = None

    # Space creation
    if course.connector.create_course_spaces:
        ensure_space(course)

    if course.connector.create_group_spaces:
        eligible_groups = course.groups.filter(
            kind__in=[
                CourseGroup.Kind.SECTION,
                CourseGroup.Kind.COHORT,
                CourseGroup.Kind.TEAM,
                CourseGroup.Kind.GROUP,
            ]
        ).select_related("space")
        for group in eligible_groups:
            ensure_space(group)

    # Lock all involved spaces in strictly ascending PK order
    all_space_ids = [
        pk
        for pk in [
            course.space_id,
            *course.groups.filter(space__isnull=False).values_list("space_id", flat=True),
        ]
        if pk is not None
    ]
    locked_spaces_by_pk: dict[uuid.UUID, Organization] = {}
    if all_space_ids:
        locked_spaces = list(
            Organization.objects.select_for_update()
            .filter(pk__in=sorted(all_space_ids))
            .order_by("pk")
        )
        locked_spaces_by_pk = {s.pk: s for s in locked_spaces}
        if reactivate:
            # shortcut: reactivates every archived space of the course, including a group space
            # staff archived before the course itself was archived.
            for space in locked_spaces_by_pk.values():
                if space.status == Organization.Status.ARCHIVED:
                    space.status = Organization.Status.ACTIVE
                    space.save(update_fields=["status", "updated_at"])

    if course.space_id is not None and course.space_id in locked_spaces_by_pk:
        course.space = locked_spaces_by_pk[course.space_id]

    changes = SpaceChanges()

    # Reconcile Course Space
    if course.space is not None and course.space.status != Organization.Status.ARCHIVED:
        enrollments = Enrollment.objects.filter(
            course=course,
            is_active=True,
            external_user__user__isnull=False,
        ).select_related("external_user")
        desired: dict[uuid.UUID, str] = {}
        for e in enrollments:
            user_id = e.external_user.user_id
            if user_id is None:
                continue
            is_staff = (
                course.connector.course_staff_manage_spaces
                and e.role == Enrollment.Role.TEACHING_STAFF
            )
            role = Membership.Role.OFFICER if is_staff else Membership.Role.MEMBER
            if user_id not in desired or role == Membership.Role.OFFICER:
                desired[user_id] = role

        course_changes = reconcile_space_memberships(course.space, desired)
        changes.added += course_changes.added
        changes.restored += course_changes.restored
        changes.removed += course_changes.removed
        changes.role_changed += course_changes.role_changed
        changes.untouched += course_changes.untouched

    # Reconcile Group Spaces
    group_spaces = course.groups.filter(
        kind__in=[
            CourseGroup.Kind.SECTION,
            CourseGroup.Kind.COHORT,
            CourseGroup.Kind.TEAM,
            CourseGroup.Kind.GROUP,
        ],
        space__isnull=False,
    ).select_related("space")
    for group in group_spaces:
        if group.space_id is not None and group.space_id in locked_spaces_by_pk:
            group.space = locked_spaces_by_pk[group.space_id]
        if group.space is None or group.space.status == Organization.Status.ARCHIVED:
            continue
        group_enrollments = Enrollment.objects.filter(
            group_memberships__group=group,
            is_active=True,
            external_user__user__isnull=False,
        ).select_related("external_user")
        desired_group: dict[uuid.UUID, str] = {}
        for e in group_enrollments:
            user_id = e.external_user.user_id
            if user_id is None:
                continue
            is_staff = (
                course.connector.course_staff_manage_spaces
                and e.role == Enrollment.Role.TEACHING_STAFF
            )
            role = Membership.Role.OFFICER if is_staff else Membership.Role.MEMBER
            if user_id not in desired_group or role == Membership.Role.OFFICER:
                desired_group[user_id] = role

        group_changes = reconcile_space_memberships(group.space, desired_group)
        changes.added += group_changes.added
        changes.restored += group_changes.restored
        changes.removed += group_changes.removed
        changes.role_changed += group_changes.role_changed
        changes.untouched += group_changes.untouched

    return changes


@transaction.atomic
def reconcile_program_space(program: Program) -> SpaceChanges:
    """Reconcile organization space associated with a program.

    Aggregates active enrollments across all courses belonging to the program
    and synchronizes memberships. Membership role is always MEMBER for program spaces.

    Args:
        program: Mirrored Program model instance.

    Returns:
        SpaceChanges instance summarizing membership modifications.
    """
    space = ensure_space(program)
    locked_space = Organization.objects.select_for_update().get(pk=space.pk)
    if locked_space.status == Organization.Status.ARCHIVED:
        return SpaceChanges()

    enrollments = (
        Enrollment.objects.filter(
            course__programs=program,
            is_active=True,
            external_user__user__isnull=False,
        )
        .select_related("external_user")
        .distinct()
    )
    desired: dict[uuid.UUID, str] = {}
    for e in enrollments:
        user_id = e.external_user.user_id
        if user_id is not None:
            desired[user_id] = Membership.Role.MEMBER

    return reconcile_space_memberships(locked_space, desired)


@transaction.atomic
def reconcile_site_group_space(site_group: SiteGroup) -> SpaceChanges:
    """Reconcile the organization space of a tracked site group.

    Members of a site group are always plain members: a cohort carries no teaching authority,
    so nobody becomes an officer through it.

    Args:
        site_group: Tracked SiteGroup whose space should match its mirrored members.

    Returns:
        SpaceChanges summarizing the membership modifications.
    """
    space = ensure_space(site_group)
    locked = Organization.objects.select_for_update().get(pk=space.pk)
    if locked.status == Organization.Status.ARCHIVED:
        return SpaceChanges()
    desired: dict[uuid.UUID, str] = {
        user_id: Membership.Role.MEMBER
        for user_id in SiteGroupMembership.objects.filter(
            site_group=site_group, external_user__user__isnull=False
        ).values_list("external_user__user_id", flat=True)
    }
    return reconcile_space_memberships(locked, desired)


def _site_groups_drained(
    tracked_ids: set[str], members: dict[str, tuple[Any, ...]], connector: Connector
) -> bool:
    """Return True when every tracked group that had members now has none.

    One emptied cohort is normal; all of them emptying at once is far more likely an upstream
    fault (a permission change, a partial outage), so the sync refuses it.

    Args:
        tracked_ids: Upstream ids of tracked groups still present upstream.
        members: Fetched members per group id.
        connector: Connector being synchronized.

    Returns:
        True when at least one tracked group had members and none of them has any now.
    """
    if not tracked_ids:
        return False
    had_members = SiteGroupMembership.objects.filter(
        site_group__connector=connector, site_group__tracked=True
    ).exists()
    if not had_members:
        return False
    return not any(members.get(ext_id) for ext_id in tracked_ids)


def sync_site_groups(job: SyncJob, *, allow_shrink: bool = False) -> SyncResult:
    """Synchronize site groups (Moodle cohorts) for the connector of a catalogue job.

    Every group is mirrored by name so staff can pick. Members are fetched and mirrored only for
    tracked groups, and tracked groups get a member-only space.

    Args:
        job: Claimed catalogue SyncJob.
        allow_shrink: Bypass the drained-groups guard.

    Returns:
        SyncResult for the job.
    """
    connector = job.connector
    base_adapter = get_adapter(connector)
    adapter = cast(SiteGroupAdapter, base_adapter)
    try:
        remote_groups = list(adapter.iter_site_groups())
        existing = {g.external_id: g for g in SiteGroup.objects.filter(connector=connector)}
        remote_ids = {g.external_id for g in remote_groups}
        tracked_ids = {
            ext_id for ext_id, g in existing.items() if g.tracked and ext_id in remote_ids
        }
        members = adapter.get_site_group_members(sorted(tracked_ids)) if tracked_ids else {}
    except ConnectorHttpError as exc:
        return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
    except Exception as exc:
        logger.exception("Unexpected error fetching site groups")
        return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))

    if not allow_shrink and not remote_groups and existing:
        return _handle_job_failure(
            job,
            "suspicious_empty",
            error_detail="site group list was empty while groups were mirrored",
        )
    if not allow_shrink and _site_groups_drained(tracked_ids, members, connector):
        return _handle_job_failure(
            job, "suspicious_empty", error_detail="site group memberships fell to zero"
        )

    # Members are mirrored for tracked groups only; all other groups keep none.
    member_ids = {
        m.external_user_id
        for ext_id in tracked_ids
        for m in members.get(ext_id, ())
        if m.external_user_id
    }
    try:
        with transaction.atomic():
            if not _claim_is_current(job):
                return _abandon_stale_claim(job)
            _serialize_connector_apply(connector)
            now = timezone.now()
            rows = {
                g.external_id: g
                for g in SiteGroup.objects.select_for_update().filter(connector=connector)
            }
            for remote in remote_groups:
                row = rows.get(remote.external_id)
                if row is None:
                    rows[remote.external_id] = SiteGroup.objects.create(
                        connector=connector,
                        external_id=remote.external_id,
                        name=remote.name,
                        synced_at=now,
                    )
                elif (
                    row.name != remote.name
                    or row.synced_at is None
                    or row.synced_at <= now - LAST_SEEN_REFRESH
                ):
                    row.name = remote.name
                    row.synced_at = now
                    row.save(update_fields=["name", "synced_at"])

            removed = 0
            # A tracked group missing from one listing is not deleted at once: a partial listing
            # must not archive a space and orphan its events. It is kept, with its members, until
            # it has been absent for SITE_GROUP_GRACE.
            kept_ids: set[str] = set()
            for ext_id, row in list(rows.items()):
                if ext_id in remote_ids:
                    continue
                if (
                    row.tracked
                    and row.synced_at is not None
                    and row.synced_at > now - SITE_GROUP_GRACE
                ):
                    kept_ids.add(ext_id)
                    continue
                if row.space_id is not None:
                    Organization.objects.filter(pk=row.space_id).update(
                        status=Organization.Status.ARCHIVED, updated_at=now
                    )
                    row.space = None
                    row.save(update_fields=["space"])
                row.delete()
                removed += 1
                del rows[ext_id]
            # A tracked group the members call did not answer for is unknown, not empty.
            kept_ids |= {ext_id for ext_id in tracked_ids if ext_id not in members}

            _upsert_external_users(connector, member_ids, now)
            ext_pk = dict(
                ExternalUser.objects.filter(
                    connector=connector, external_user_id__in=member_ids
                ).values_list("external_user_id", "id")
            )
            desired: set[tuple[Any, Any]] = set()
            for ext_id in tracked_ids:
                group = rows[ext_id]
                for m in members.get(ext_id, ()):
                    pk = ext_pk.get(str(m.external_user_id))
                    if pk is not None:
                        desired.add((group.pk, pk))
            current = {
                (g_id, u_id): m_id
                for m_id, g_id, u_id in SiteGroupMembership.objects.filter(
                    site_group__connector=connector
                ).values_list("id", "site_group_id", "external_user_id")
            }
            kept_pks = {rows[ext_id].pk for ext_id in kept_ids if ext_id in rows}
            desired |= {key for key in current if key[0] in kept_pks}
            SiteGroupMembership.objects.bulk_create(
                [
                    SiteGroupMembership(site_group_id=g_id, external_user_id=u_id)
                    for g_id, u_id in desired - current.keys()
                ],
                ignore_conflicts=True,
            )
            stale = [m_id for key, m_id in current.items() if key not in desired]
            if stale:
                SiteGroupMembership.objects.filter(id__in=stale).delete()

            link_external_users(
                connector,
                member_ids,
                lti_subject_is_user_id=(
                    Capability.LTI_SUBJECT_IS_USER_ID in base_adapter.capabilities()
                ),
            )

            # Spaces: tracked groups get one; untracked groups lose theirs (archived).
            for row in rows.values():
                if row.tracked and connector.create_group_spaces:
                    reconcile_site_group_space(row)
                elif not row.tracked and row.space_id is not None:
                    Organization.objects.filter(
                        pk=row.space_id, status=Organization.Status.ACTIVE
                    ).update(status=Organization.Status.ARCHIVED, updated_at=now)

            counters = {
                "site_groups_total": len(remote_groups),
                "site_groups_tracked": len(tracked_ids),
                "site_groups_removed": removed,
                "site_group_memberships": len(desired),
            }
            job.status = SyncJob.Status.SUCCEEDED
            job.error_code = ""
            job.error_detail = ""
            job.finished_at = now
            job.counters = counters
            job.save(
                update_fields=["status", "error_code", "error_detail", "finished_at", "counters"]
            )
            return SyncResult(status="succeeded", counters=counters)
    except Exception as exc:
        logger.exception("Apply phase failed for site groups of connector %s", connector.pk)
        return _handle_job_failure(
            job, "apply_error", counters={}, error_detail=_failure_detail(exc)
        )


def _upsert_external_users(
    connector: Connector, external_ids: set[str], now: datetime.datetime
) -> None:
    """Create missing ExternalUser rows and refresh last_seen_at at most daily.

    Args:
        connector: Owning connector.
        external_ids: Upstream user ids to ensure.
        now: Reference timestamp.
    """
    if not external_ids:
        return
    stale_before = now - LAST_SEEN_REFRESH
    existing = {
        row["external_user_id"]: row
        for row in ExternalUser.objects.filter(
            connector=connector, external_user_id__in=list(external_ids)
        ).values("id", "external_user_id", "last_seen_at")
    }
    to_write: list[ExternalUser] = []
    for ext_id in sorted(external_ids):
        prior = existing.get(ext_id)
        last_seen = prior["last_seen_at"] if prior is not None else None
        if prior is not None and last_seen is not None and last_seen > stale_before:
            continue
        to_write.append(
            ExternalUser(
                id=prior["id"] if prior is not None else uuid.uuid4(),
                connector=connector,
                external_user_id=ext_id,
                last_seen_at=now,
            )
        )
    if to_write:
        ExternalUser.objects.bulk_create(
            to_write,
            update_conflicts=True,
            unique_fields=["connector", "external_user_id"],
            update_fields=["last_seen_at"],
        )


def _lock_rows_in_sync_order(queryset: QuerySet[ExternalUser]) -> list[Any]:
    """Row-lock the matching ExternalUser rows in external_user_id order and return their pks.

    The sync upserts mirror rows in sorted external-id order, so every writer must lock them in
    that same order. An UPDATE that picks its own row order can deadlock against a concurrent
    course or catalogue sync that holds some of the same rows. The lock is FOR NO KEY UPDATE:
    a plain FOR UPDATE would block the foreign-key checks that other sync transactions run at
    commit on the same rows, which deadlocks.

    Args:
        queryset: ExternalUser rows about to be updated.

    Returns:
        Primary keys of the locked rows.
    """
    return list(
        queryset.select_for_update(no_key=True)
        .order_by("external_user_id")
        .values_list("pk", flat=True)
    )


def link_external_users(
    connector: Connector, external_ids: Collection[str], *, lti_subject_is_user_id: bool = False
) -> int:
    """Link ExternalUser rows to Engage users.

    A ProviderAccount of the connector's login provider always wins. For an LMS whose LTI
    subject is its user id (Capability.LTI_SUBJECT_IS_USER_ID), a row with no ProviderAccount
    is linked through the LTIIdentity of the connector's registration whose subject equals the
    external user id. That is the same issuer and the same id namespace; email and username are
    never used. A row linked through an LTIIdentity follows it when adoption moves the
    identity to another user. An imported account that nobody has signed in to yet is left out of
    both ways, so it stays out of course spaces until its first sign-in. Rows are locked in
    external_user_id order (see _lock_rows_in_sync_order), so call this inside the sync
    transaction.

    Args:
        connector: Connector whose rows are linked.
        external_ids: Upstream user ids to consider.
        lti_subject_is_user_id: Whether the adapter declares LTI_SUBJECT_IS_USER_ID.

    Returns:
        Number of rows linked or relinked.
    """
    if not external_ids:
        return 0
    ids = list(external_ids)
    linked = 0
    provider_id = connector.login_provider_id
    accounts = ProviderAccount.objects.filter(
        provider_id=provider_id, user__unclaimed_since__isnull=True
    )
    if provider_id is not None:
        pa_subquery = accounts.filter(external_user_id=OuterRef("external_user_id")).values(
            "user_id"
        )[:1]
        matching = accounts.values("external_user_id")
        pks = _lock_rows_in_sync_order(
            ExternalUser.objects.filter(
                connector=connector, user__isnull=True, external_user_id__in=ids
            ).filter(external_user_id__in=Subquery(matching))
        )
        if pks:
            linked += ExternalUser.objects.filter(pk__in=pks).update(user=Subquery(pa_subquery))
    use_lti_identity = lti_subject_is_user_id or connector.kind == Connector.Kind.LTI_NRPS
    if use_lti_identity and connector.registration_id is not None:
        has_identity = LTIIdentity.objects.filter(
            registration_id=connector.registration_id,
            subject=OuterRef("external_user_id"),
            user__unclaimed_since__isnull=True,
        )
        identity_user = has_identity.values("user_id")[:1]
        candidates = ExternalUser.objects.filter(connector=connector, external_user_id__in=ids)
        if provider_id is not None:
            candidates = candidates.exclude(
                external_user_id__in=accounts.values("external_user_id")
            )
        unlinked = _lock_rows_in_sync_order(
            candidates.filter(user__isnull=True).filter(Exists(has_identity))
        )
        moved = _lock_rows_in_sync_order(
            candidates.filter(user__isnull=False).filter(
                Exists(has_identity.exclude(user_id=OuterRef("user_id")))
            )
        )
        if unlinked or moved:
            linked += ExternalUser.objects.filter(pk__in=[*unlinked, *moved]).update(
                user=Subquery(identity_user)
            )
    return linked


def set_site_group_tracked(group: SiteGroup, *, tracked: bool, actor: User) -> SiteGroup:
    """Turn member mirroring of one site group on or off and queue a catalogue sync.

    Args:
        group: Site group to change.
        tracked: Desired state.
        actor: Staff user making the change.

    Returns:
        The updated SiteGroup.
    """
    if group.tracked != tracked:
        group.tracked = tracked
        group.save(update_fields=["tracked"])
        if tracked and group.space_id is not None:
            # Untracking archived the space; tracking again brings it back with its history.
            Organization.objects.filter(
                pk=group.space_id, status=Organization.Status.ARCHIVED
            ).update(status=Organization.Status.ACTIVE, updated_at=timezone.now())
        already_queued = SyncJob.objects.filter(
            connector=group.connector,
            course__isnull=True,
            program__isnull=True,
            status=SyncJob.Status.QUEUED,
        ).exists()
        if group.connector.enabled and not already_queued:
            SyncJob.objects.bulk_create(
                [
                    SyncJob(
                        connector=group.connector,
                        course=None,
                        program=None,
                        reason=SyncJob.Reason.MANUAL,
                        status=SyncJob.Status.QUEUED,
                        not_before=timezone.now(),
                    )
                ],
                ignore_conflicts=True,
            )
    return group


def discover_courses(connector: Connector) -> list[Course]:
    """Discover courses from upstream LMS catalogue for admin picker.

    Args:
        connector: Connector instance.

    Returns:
        List of created or updated Course instances.
    """
    adapter = get_adapter(connector)
    if Capability.COURSE_CATALOGUE not in adapter.capabilities():
        return []
    discovered: list[Course] = []
    for remote in adapter.iter_courses():
        course, _ = Course.objects.update_or_create(
            connector=connector,
            external_id=remote.external_id,
            defaults={
                "title": remote.title,
                "short_code": remote.short_code,
                "starts_at": remote.starts_at,
                "ends_at": remote.ends_at,
            },
        )
        discovered.append(course)
    return discovered


def track_course(
    connector: Connector,
    external_id: str,
    *,
    actor: User | None = None,
    title: str = "",
    short_code: str = "",
) -> Course:
    """Track an LMS course and enqueue a synchronization job.

    Creates or updates the Course record with tracked=True. Enqueues a
    SyncJob with reason="manual" if initiated by an actor, or "schedule"
    otherwise.

    Args:
        connector: LMS Connector instance.
        external_id: Upstream LMS course identifier.
        actor: Optional User who requested tracking (e.g. staff member).
        title: Optional course title.
        short_code: Optional course short code.

    Returns:
        The tracked Course instance.
    """
    defaults: dict[str, Any] = {"tracked": True}
    if title:
        defaults["title"] = title
    if short_code:
        defaults["short_code"] = short_code

    course, created = Course.objects.get_or_create(
        connector=connector,
        external_id=external_id,
        defaults=defaults,
    )
    if not created:
        update_fields: list[str] = []
        if not course.tracked:
            course.tracked = True
            update_fields.append("tracked")
        if title and course.title != title:
            course.title = title
            update_fields.append("title")
        if short_code and course.short_code != short_code:
            course.short_code = short_code
            update_fields.append("short_code")
        if update_fields:
            course.save(update_fields=update_fields)

    reason = SyncJob.Reason.MANUAL if actor else SyncJob.Reason.SCHEDULE
    now = timezone.now()
    try:
        with transaction.atomic():
            SyncJob.objects.bulk_create(
                [
                    SyncJob(
                        connector=connector,
                        course=course,
                        reason=reason,
                        status=SyncJob.Status.QUEUED,
                        not_before=now,
                    )
                ],
                ignore_conflicts=True,
            )
    except IntegrityError:
        pass

    return course


def _past_archive_window(ends_at: datetime.datetime | None, now: datetime.datetime) -> bool:
    """Return True when a course ended more than ENGAGE_SPACE_ARCHIVE_AFTER_DAYS ago.

    Args:
        ends_at: Course end timestamp, or None when the LMS has no end date.
        now: Reference timestamp.

    Returns:
        True when the course and its spaces are archived by age.
    """
    days = int(getattr(settings, "ENGAGE_SPACE_ARCHIVE_AFTER_DAYS", 180))
    return ends_at is not None and now > ends_at + datetime.timedelta(days=days)


def _failed_since(cutoff: datetime.datetime) -> Exists:
    """Return a subquery flag that is true for a course whose sync job failed after cutoff.

    Args:
        cutoff: Earliest finish time that still counts as a recent failure.

    Returns:
        An Exists expression to annotate or filter a Course queryset with.
    """
    return Exists(
        SyncJob.objects.filter(
            course=OuterRef("pk"),
            status=SyncJob.Status.FAILED,
            finished_at__gte=cutoff,
        )
    )


# Upper bound for SyncJob.error_detail, matching its CharField(max_length=500).
SYNC_ERROR_DETAIL_MAX_LENGTH = 500
SYNC_SUPERSEDED_DETAIL = "Superseded by a newer queued job."
# Stored on a job whose claim expired while a worker was running it.
HUNG_JOB_DETAIL = "claim expired before the job finished; the worker stopped mid-job"


def _failure_detail(exc: BaseException) -> str:
    """Describe a failed fetch for SyncJob.error_detail, without any message text.

    Exception messages are never stored. requests puts full URLs, and so usernames in
    query strings, into them, and a token can sit in a header of a logged request.

    Args:
        exc: Exception raised while fetching or applying a course.

    Returns:
        For a ConnectorHttpError, its fixed hint if any, HTTP status, endpoint template and
        transport class. For any other exception, only its class name.
    """
    if isinstance(exc, ConnectorHttpError):
        return exc.detail()
    return type(exc).__name__


def _claim_is_current(job: SyncJob) -> bool:
    """Lock the job row and report whether this worker still holds the job's claim.

    The claim is current while the row is RUNNING with the claimed_at this worker was given.
    Hung-job recovery can requeue a slow job, and another worker can then claim it, which moves
    claimed_at. The row lock taken here blocks any such requeue until the caller's transaction
    ends. Callers must write the job in that same transaction.

    Args:
        job: The job this worker is running.

    Returns:
        True when the row still shows this worker's claim.
    """
    rows = list(
        SyncJob.objects.select_for_update().filter(pk=job.pk).values_list("status", "claimed_at")
    )
    return rows == [(SyncJob.Status.RUNNING, job.claimed_at)]


def _lock_owned_spaces(course: Course) -> None:
    """Row-lock the course's own space and its group spaces, in ascending pk order.

    Must run inside a transaction. Reconcile takes the same locks later, and re-locking rows
    the transaction already holds is a no-op.

    Args:
        course: Course whose spaces are about to be written.
    """
    group_space_ids = course.groups.filter(space__isnull=False).values_list("space_id", flat=True)
    space_ids = sorted({pk for pk in [course.space_id, *group_space_ids] if pk is not None})
    if space_ids:
        list(Organization.objects.select_for_update().filter(pk__in=space_ids).order_by("pk"))


def _serialize_connector_apply(connector: Connector) -> None:
    """Take the connector's apply lock, so this connector's sync transactions run one at a time.

    Course syncs and the catalogue (site group) sync of one connector upsert and link the same
    ExternalUser rows, and their commit-time foreign-key checks can wait on each other's row
    locks. Taking one lock first, in the same position in every sync (after the job claim), makes
    the order the same everywhere. The lock is FOR NO KEY UPDATE on the Connector row, which
    does not block foreign-key checks that reference it. Fetching and the HTTP calls stay
    outside it. Must run inside the apply transaction.

    Args:
        connector: Connector whose applies are serialized.
    """
    list(Connector.objects.select_for_update(no_key=True).filter(pk=connector.pk).values("pk"))


def _abandon_stale_claim(job: SyncJob) -> SyncResult:
    """Return the result for a worker whose claim was taken over, without writing anything.

    Args:
        job: The job whose claim was superseded.

    Returns:
        A skipped SyncResult with error_code "superseded_claim".
    """
    logger.warning(
        "Sync job %s was reclaimed by another worker; leaving the new claim as is", job.id
    )
    return SyncResult(status="skipped", error_code="superseded_claim")


def _handle_job_failure(
    job: SyncJob,
    error_code: str,
    *,
    counters: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    error_detail: str = "",
) -> SyncResult:
    """Record a failure for a job and reschedule backoff retry or mark failed.

    A failed job leaves the course's synced_at alone. The enqueue paths skip a course whose
    job failed recently, so a too-large course is not refetched on every tick. A worker whose
    claim was taken over records nothing.

    Args:
        job: SyncJob instance to fail.
        error_code: Error code category string.
        counters: Metric counters or error context.
        now: Optional current timestamp.
        error_detail: Bounded, PII-free failure detail (see _failure_detail).

    Returns:
        SyncResult indicating failure, or a skipped result when the claim was superseded.
    """
    with transaction.atomic():
        if not _claim_is_current(job):
            return _abandon_stale_claim(job)
        return _record_job_failure(
            job, error_code, counters=counters, now=now, error_detail=error_detail
        )


def fail_job_after_exception(job: SyncJob, error_code: str, exc: BaseException) -> SyncResult:
    """Record a program or discovery job that raised, with the same handling as a course job.

    Without this, the exception escapes the worker and the job stays RUNNING until the
    hung-job recovery. The detail is the exception class name (or the HTTP detail of a
    ConnectorHttpError), never its message.

    A ConnectorHttpError keeps its own error_code, as on the course path, so a too_large
    catalogue is terminal and an auth failure backs off the same way.

    Args:
        job: Claimed SyncJob whose run raised.
        error_code: Error category for any other exception, such as "apply_error".
        exc: The exception the run raised.

    Returns:
        SyncResult for the failed job, which is requeued with backoff or marked failed.
    """
    code = exc.error_code if isinstance(exc, ConnectorHttpError) else error_code
    logger.exception("Sync job %s raised; recording it as %s", job.id, code)
    return _handle_job_failure(job, code, error_detail=_failure_detail(exc))


def _record_job_failure(
    job: SyncJob,
    error_code: str,
    *,
    counters: dict[str, Any] | None,
    now: datetime.datetime | None,
    error_detail: str,
) -> SyncResult:
    """Write the failure state of a job that this worker still holds.

    Args:
        job: SyncJob instance to fail, claimed by this worker.
        error_code: Error code category string.
        counters: Metric counters or error context.
        now: Optional current timestamp.
        error_detail: Bounded, PII-free failure detail.

    Returns:
        SyncResult indicating failure.
    """
    if now is None:
        now = timezone.now()

    job.attempts += 1
    job.error_code = error_code
    job.error_detail = error_detail[:SYNC_ERROR_DETAIL_MAX_LENGTH]
    if counters is not None:
        job.counters = counters

    requeued = False
    if job.attempts >= 5 or error_code in {"suspicious_shrink", "suspicious_empty", "too_large"}:
        job.status = SyncJob.Status.FAILED
        job.finished_at = now
    elif _has_queued_sibling(job):
        _supersede(job, now)
    else:
        requeued = _requeue(job, now)
        if not requeued:
            _supersede(job, now)

    if not requeued:
        job.save(update_fields=_FAILURE_SAVE_FIELDS)
    return SyncResult(
        status="skipped" if job.status == SyncJob.Status.SKIPPED else "failed",
        error_code=job.error_code,
        counters=counters or {},
        error_detail=job.error_detail,
    )


_FAILURE_SAVE_FIELDS = (
    "attempts",
    "error_code",
    "error_detail",
    "counters",
    "status",
    "not_before",
    "claimed_at",
    "finished_at",
)


def _has_queued_sibling(job: SyncJob) -> bool:
    """Return True when another queued job exists for the same connector, course and program.

    Args:
        job: The job being failed.

    Returns:
        True when a newer queued job would make this one redundant.
    """
    return (
        SyncJob.objects.filter(
            connector_id=job.connector_id,
            course=job.course,
            program=job.program,
            status=SyncJob.Status.QUEUED,
        )
        .exclude(id=job.id)
        .exists()
    )


def _supersede(job: SyncJob, now: datetime.datetime) -> None:
    """Mark a failing job as superseded by a newer queued job for the same target.

    The job keeps its real error code, so the cause (for example auth_failed) is not hidden. Its
    error detail is prefixed with a note, so a skipped job reads as superseded and not as a fault
    that was handled.

    Args:
        job: Job to mark SKIPPED. Its counters and error fields are already set.
        now: Timestamp recorded as the finish time.
    """
    job.status = SyncJob.Status.SKIPPED
    job.finished_at = now
    detail = f"{SYNC_SUPERSEDED_DETAIL} {job.error_detail}".strip()
    job.error_detail = detail[:SYNC_ERROR_DETAIL_MAX_LENGTH]


def _requeue(job: SyncJob, now: datetime.datetime) -> bool:
    """Requeue a failed job with exponential backoff, unless a concurrent insert wins the slot.

    The queued-dedupe index is only checked on write. A queued job inserted after the sibling
    check makes this write fail, and the caller then supersedes the job. The savepoint keeps
    the enclosing transaction usable.

    Args:
        job: Job to requeue. Its attempts count is already incremented.
        now: Current timestamp used as the backoff origin.

    Returns:
        True when the job was requeued, False when the write lost the race.
    """
    claimed_at = job.claimed_at
    job.status = SyncJob.Status.QUEUED
    job.not_before = now + datetime.timedelta(minutes=min(2**job.attempts, 360))
    job.claimed_at = None
    try:
        with transaction.atomic():
            job.save(update_fields=_FAILURE_SAVE_FIELDS)
    except IntegrityError:
        job.claimed_at = claimed_at
        return False
    return True


# last_seen_at on mirror rows moves at most once a day (the apply phase skips rewrites within a
# day), so a learner still on the roster can look up to a day old.
LAST_SEEN_REFRESH = datetime.timedelta(days=1)
SITE_GROUP_GRACE = datetime.timedelta(days=7)  # a tracked cohort may be absent this long


def _trusted_external_user_ids(
    connector: Connector, usernames: set[str], *, now: datetime.datetime
) -> dict[str, str]:
    """Return the stored username to LMS id mappings that can be used without an accounts lookup.

    A username is trusted only when exactly one stored row carries it, and that row was seen
    within the connector's sync interval plus the last_seen refresh lag. Usernames that are
    ambiguous, stale or never seen are left out. The caller resolves them through the accounts
    endpoint, so the choice never rests on sort order.

    Args:
        connector: Connector whose mirror rows are searched.
        usernames: Roster usernames that do not carry an id in the roster.
        now: Reference timestamp for the freshness horizon.

    Returns:
        Mapping of username to external user id for the trusted usernames.
    """
    if not usernames:
        return {}
    found: dict[str, list[tuple[str, datetime.datetime | None]]] = {}
    rows = ExternalUser.objects.filter(connector=connector, username__in=usernames).values_list(
        "username", "external_user_id", "last_seen_at"
    )
    for username, external_user_id, last_seen_at in rows:
        found.setdefault(username, []).append((external_user_id, last_seen_at))

    horizon = now - (connector.sync_interval + LAST_SEEN_REFRESH)
    trusted: dict[str, str] = {}
    for username, candidates in found.items():
        if len(candidates) != 1:
            continue
        external_user_id, last_seen_at = candidates[0]
        if last_seen_at is not None and last_seen_at >= horizon:
            trusted[username] = external_user_id
    return trusted


def _group_memberships_drained(
    course: Course, raw_groups: list[RemoteGroup], known_usernames: Collection[str]
) -> bool:
    """Return True when a group that has members now resolves to none, in an empty response.

    Two shapes count as drained: a group still listed with no resolvable members, and a response
    in which no group member resolves at all. A group deleted upstream keeps syncing while another
    group in the response still has resolvable members. If it was the only group with members,
    the response resolves no member at all, so the sync is refused like an empty groups response.
    The guard cannot tell those two cases apart.

    Args:
        course: Course whose mirrored group memberships are compared.
        raw_groups: Groups returned by the upstream snapshot.
        known_usernames: Usernames with an external user id in this sync, and those of people the
            roster lists as inactive. A group whose members all left the course is not drained.

    Returns:
        True when the snapshot would remove every membership of at least one non-empty group.
    """
    had_members = set(
        CourseGroupMembership.objects.filter(group__course=course)
        .order_by()
        .values_list("group__kind", "group__external_id")
        .distinct()
    )
    if not had_members:
        return False

    resolvable = {
        (rg.kind, rg.external_id)
        for rg in raw_groups
        if any(m.external_user_id or m.username in known_usernames for m in rg.members)
    }
    if not resolvable:
        return True
    listed = {(rg.kind, rg.external_id) for rg in raw_groups}
    return any(key in listed and key not in resolvable for key in had_members)


def _handle_missing_course(job: SyncJob, course: Course) -> SyncResult:
    """Apply the missing/archived lifecycle when an upstream course or NRPS roster is absent."""
    now = timezone.now()
    if course.status == Course.Status.ARCHIVED:
        # An archived course stays archived and keeps its updated_at, so retention can fire.
        with transaction.atomic():
            if not _claim_is_current(job):
                return _abandon_stale_claim(job)
            Course.objects.filter(pk=course.pk).update(synced_at=now)
            job.status = SyncJob.Status.SUCCEEDED
            job.finished_at = now
            job.counters = {"missing": 1}
            job.save(update_fields=["status", "finished_at", "counters"])
        return SyncResult(status="succeeded", counters={"missing": 1})
    # Archived only after a second miss over 7 days: a successful sync clears missing_since.
    if course.missing_since is None:
        course.missing_since = now
        course.status = Course.Status.MISSING
    elif (now - course.missing_since).days >= 7:
        course.status = Course.Status.ARCHIVED
    else:
        course.status = Course.Status.MISSING
    course.synced_at = now

    with transaction.atomic():
        if not _claim_is_current(job):
            return _abandon_stale_claim(job)
        course.save(update_fields=["status", "missing_since", "synced_at", "updated_at"])
        if course.status == Course.Status.ARCHIVED:
            reconcile_spaces(course)
        job.status = SyncJob.Status.SUCCEEDED
        job.finished_at = now
        job.counters = {"missing": 1}
        job.save(update_fields=["status", "finished_at", "counters"])
    return SyncResult(status="succeeded", counters={"missing": 1})


def sync_course(job: SyncJob, *, allow_shrink: bool = False) -> SyncResult:
    """Synchronize course metadata, enrollments, and groups from upstream LMS.

    Executes in three distinct phases:
    1. Fetch: External HTTP requests to retrieve course details, enrollments,
       groups, and unmapped usernames. Guarantees no database transaction is active.
       At most ENGAGE_SYNC_MAX_ENROLLMENTS + 1 enrollments are read, so an oversize roster
       stops early. Rows the LMS marks inactive are then dropped: a person who left is treated
       like one the roster no longer lists.
    2. Shrink guard: Aborts with 'suspicious_empty' if the roster response is empty while the
       course has active enrollments, or if a group that had members resolves to none. It aborts
       with 'suspicious_shrink' if active enrollments drop by more than 50% on a course with
       >= 20 enrollments. allow_shrink bypasses all three.
    3. Apply: Single database transaction. It writes only rows whose content changed, so an
       unchanged rerun writes no mirror or membership rows.

    Args:
        job: Claimed SyncJob instance.
        allow_shrink: Flag to bypass the safety shrink guard.

    Returns:
        SyncResult holding execution status, error code, and metrics.
    """
    if not job.connector.enabled:
        # Defence in depth: a job claimed before its connector was disabled never reaches the LMS.
        with transaction.atomic():
            if not _claim_is_current(job):
                return _abandon_stale_claim(job)
            job.status = SyncJob.Status.SKIPPED
            job.error_code = "connector_disabled"
            job.error_detail = ""
            job.finished_at = timezone.now()
            job.save(update_fields=["status", "error_code", "error_detail", "finished_at"])
        return SyncResult(status="skipped", error_code="connector_disabled")

    if job.course is None:
        if job.program:
            with transaction.atomic():
                if not _claim_is_current(job):
                    return _abandon_stale_claim(job)
                reconcile_program_space(job.program)
                job.status = SyncJob.Status.SUCCEEDED
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "finished_at"])
            return SyncResult(status="succeeded")
        adapter = get_adapter(job.connector)
        caps = adapter.capabilities()
        if Capability.COURSE_CATALOGUE in caps:
            try:
                discover_courses(job.connector)
            except ConnectorHttpError as exc:
                return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
            except Exception as exc:
                logger.exception("Unexpected error discovering courses for %s", job.connector_id)
                return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))
        if Capability.SITE_GROUPS in caps:
            return sync_site_groups(job, allow_shrink=allow_shrink)
        with transaction.atomic():
            if not _claim_is_current(job):
                return _abandon_stale_claim(job)
            job.status = SyncJob.Status.SUCCEEDED
            job.finished_at = timezone.now()
            job.save(update_fields=["status", "finished_at"])
        return SyncResult(status="succeeded")

    # 1. Fetch phase (no database writes)
    course = job.course
    adapter = get_adapter(job.connector)
    caps = adapter.capabilities()

    if Capability.COURSE_CATALOGUE in caps:
        try:
            remote_course = adapter.get_course(course.external_id)
        except ConnectorHttpError as exc:
            return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
        except Exception as exc:
            logger.exception("Unexpected error fetching course metadata: %s", course.external_id)
            return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))

        if remote_course is None:
            return _handle_missing_course(job, course)
    else:
        lti_ctx = course.lti_context
        if job.connector.kind == Connector.Kind.LTI_NRPS and (
            lti_ctx is None or not lti_ctx.nrps_memberships_url
        ):
            with transaction.atomic():
                if not _claim_is_current(job):
                    return _abandon_stale_claim(job)
                job.status = SyncJob.Status.SKIPPED
                job.error_code = "nrps_not_configured"
                job.error_detail = ""
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "error_code", "error_detail", "finished_at"])
            return SyncResult(status="skipped", error_code="nrps_not_configured")
        remote_course = RemoteCourse(
            external_id=course.external_id,
            title=(lti_ctx.title if lti_ctx is not None else "") or course.title,
            short_code=(lti_ctx.label[:64] if lti_ctx is not None else "") or course.short_code,
            starts_at=course.starts_at,
            ends_at=course.ends_at,
        )

    max_enrollments = int(getattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 50000))
    try:
        # Read one row past the ceiling, then stop: an oversize roster is never fully fetched.
        raw_enrollments = list(
            islice(adapter.iter_enrollments(course.external_id), max_enrollments + 1)
        )
    except ConnectorHttpError as exc:
        if Capability.COURSE_CATALOGUE not in caps and exc.error_code == "not_found":
            return _handle_missing_course(job, course)
        return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
    except Exception as exc:
        logger.exception("Unexpected error fetching enrollments for %s", course.external_id)
        return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))

    if len(raw_enrollments) > max_enrollments:
        return _handle_job_failure(
            job,
            "too_large",
            counters={"enrollments_limit": max_enrollments},
            error_detail=f"more than {max_enrollments} enrollments",
        )

    # An LMS can go on listing people after they leave (Open edX lists everyone who ever enrolled).
    # Only active rows count from here on. A person without one has left the roster, which ends the
    # enrolment below. Nothing else is stored or refreshed for them, so retention can remove them.
    active_rows = [e for e in raw_enrollments if e.is_active]
    leavers = {e.member.username for e in raw_enrollments if not e.is_active} - {
        e.member.username for e in active_rows
    }
    everyone_left = bool(raw_enrollments) and not active_rows

    if Capability.GROUPS in caps:
        try:
            raw_groups = list(adapter.iter_groups(course.external_id))
        except ConnectorHttpError as exc:
            return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
        except Exception as exc:
            logger.exception("Unexpected error fetching groups for %s", course.external_id)
            return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))
    else:
        raw_groups = []

    # Username resolution
    roster_usernames: set[str] = {e.member.username for e in active_rows if e.member.username}
    for g in raw_groups:
        for m in g.members:
            if m.username and m.username not in leavers:
                roster_usernames.add(m.username)

    known_ids = {
        e.member.username for e in active_rows if e.member.username and e.member.external_user_id
    }
    # A stored mapping is used only when it is unambiguous and recent. Anything else goes to
    # the accounts endpoint, which is the authority on which account holds a username now.
    trusted = _trusted_external_user_ids(
        job.connector, roster_usernames - known_ids, now=timezone.now()
    )
    unresolved = sorted(u for u in roster_usernames - known_ids if u not in trusted)
    can_resolve = Capability.USER_IDS_IN_ROSTER not in caps
    resolved: dict[str, str] = {}
    try:
        if unresolved and can_resolve:
            resolved = adapter.resolve_user_ids(unresolved)
        # A trusted id that the endpoint now gives to another username was reassigned, so the
        # stored row is stale. Resolve those usernames too.
        claimed = set(resolved.values())
        reassigned = sorted(u for u, ext_id in trusted.items() if ext_id in claimed)
        if reassigned:
            resolved.update(adapter.resolve_user_ids(reassigned))
            for username in reassigned:
                del trusted[username]
    except ConnectorHttpError as exc:
        return _handle_job_failure(job, exc.error_code, error_detail=_failure_detail(exc))
    except Exception as exc:
        logger.exception("Unexpected error resolving user accounts")
        return _handle_job_failure(job, "upstream_error", error_detail=_failure_detail(exc))

    # Precedence: an id the roster carries, then an accounts lookup, then a trusted stored row.
    user_id_map: dict[str, str] = {}
    user_id_map.update(trusted)
    user_id_map.update(resolved)
    for e in active_rows:
        if e.member.external_user_id:
            user_id_map[e.member.username] = str(e.member.external_user_id)

    unresolved_count = sum(
        1
        for e in active_rows
        if e.member.username not in user_id_map and not e.member.external_user_id
    )

    # Normalize snapshot enrollments: map external_user_id -> (username, role)
    snapshot_enrollments: dict[str, tuple[str, str]] = {}
    for e in active_rows:
        ext_id = e.member.external_user_id or user_id_map.get(e.member.username)
        if not ext_id:
            continue
        ext_id_str = str(ext_id)
        existing = snapshot_enrollments.get(ext_id_str)
        if existing:
            prev_user, prev_role = existing
            new_role = (
                "teaching_staff"
                if (prev_role == "teaching_staff" or e.role == "teaching_staff")
                else "learner"
            )
            snapshot_enrollments[ext_id_str] = (e.member.username or prev_user, new_role)
        else:
            snapshot_enrollments[ext_id_str] = (e.member.username, e.role)

    # 2. Shrink guard phase
    snapshot_active_count = len(snapshot_enrollments)
    current_active_count = Enrollment.objects.filter(course=course, is_active=True).count()

    if (
        not allow_shrink
        and current_active_count > 0
        and not snapshot_enrollments
        and not everyone_left
    ):
        # An empty roster response is far more often an upstream fault than a real change. Rows
        # that are all inactive still apply, so a learner who withdraws is not refused.
        return _handle_job_failure(
            job,
            "suspicious_empty",
            error_detail="roster response was empty while the course had active enrolments",
            counters={"current_active": current_active_count, "snapshot_active": 0},
        )

    if (
        Capability.GROUPS in caps
        and not allow_shrink
        and _group_memberships_drained(course, raw_groups, user_id_map.keys() | leavers)
    ):
        return _handle_job_failure(
            job,
            "suspicious_empty",
            error_detail="group memberships fell to zero",
            counters={"current_active": current_active_count},
        )

    if (
        current_active_count >= 20
        and snapshot_active_count < (current_active_count * 0.5)
        and not allow_shrink
    ):
        return _handle_job_failure(
            job,
            "suspicious_shrink",
            error_detail="active enrolments fell by more than half on a course of 20+",
            counters={
                "current_active": current_active_count,
                "snapshot_active": snapshot_active_count,
            },
        )

    # 3. Apply phase. One transaction: any exception rolls back every write in it.
    try:
        with transaction.atomic():
            # First statement: lock the job row, so a reclaim cannot land between this check
            # and the writes below. A reclaimed worker writes nothing.
            if not _claim_is_current(job):
                return _abandon_stale_claim(job)
            _serialize_connector_apply(job.connector)
            locked_course = Course.objects.select_for_update().get(pk=course.pk)
            course.tracked = locked_course.tracked
            course.lti_context_id = locked_course.lti_context_id
            course.space_id = locked_course.space_id
            if job.connector.kind == Connector.Kind.LTI_NRPS and (
                not locked_course.tracked or locked_course.lti_context_id is None
            ):
                job.status = SyncJob.Status.SKIPPED
                job.error_code = "nrps_detached"
                job.error_detail = ""
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "error_code", "error_detail", "finished_at"])
                return SyncResult(status="skipped", error_code="nrps_detached")
            # Lock every space this course owns before any write, in ascending pk order. The
            # stale-group archive below writes a space, and Organization rows come first in the
            # documented lock order.
            _lock_owned_spaces(course)
            now = timezone.now()
            stale_before = now - LAST_SEEN_REFRESH

            # Course: status is computed once, so an archived course is not flipped to active
            # and back
            was_archived = course.status == Course.Status.ARCHIVED
            new_status = (
                Course.Status.ARCHIVED
                if _past_archive_window(remote_course.ends_at, now)
                else Course.Status.ACTIVE
            )
            course_values: dict[str, Any] = {
                "status": new_status,
                "missing_since": None,
                "title": remote_course.title or course.title,
                "short_code": remote_course.short_code or course.short_code,
                "starts_at": remote_course.starts_at,
                "ends_at": remote_course.ends_at,
            }
            changed_course_fields = [f for f, v in course_values.items() if getattr(course, f) != v]
            for field_name in changed_course_fields:
                setattr(course, field_name, course_values[field_name])
            course.synced_at = now
            if changed_course_fields:
                course.save(update_fields=[*changed_course_fields, "synced_at", "updated_at"])
            else:
                # An unchanged course keeps updated_at, so archived-course retention can fire.
                Course.objects.filter(pk=course.pk).update(synced_at=now)

            # ExternalUser: upsert only new or renamed rows, and refresh last_seen_at at most daily.
            # A group member who is not enrolled is left out: groups can also list people who left.
            existing_ext_users = {
                row["external_user_id"]: row
                for row in ExternalUser.objects.filter(
                    connector=job.connector,
                    external_user_id__in=list(snapshot_enrollments),
                ).values("id", "external_user_id", "username", "last_seen_at")
            }
            # shortcut: last_seen_at moves at most once a day, so an unchanged rerun writes nothing;
            # retention deletes after 30 days, so a day of lag is harmless.
            ext_users_to_upsert: list[ExternalUser] = []
            for ext_id in sorted(snapshot_enrollments):
                uname, _ = snapshot_enrollments[ext_id]
                prior = existing_ext_users.get(ext_id)
                if (
                    prior is not None
                    and prior["username"] == uname
                    and prior["last_seen_at"] is not None
                    and prior["last_seen_at"] > stale_before
                ):
                    continue
                ext_users_to_upsert.append(
                    ExternalUser(
                        id=prior["id"] if prior is not None else uuid.uuid4(),
                        connector=job.connector,
                        external_user_id=ext_id,
                        username=uname,
                        last_seen_at=now,
                    )
                )
            if ext_users_to_upsert:
                ExternalUser.objects.bulk_create(
                    ext_users_to_upsert,
                    update_conflicts=True,
                    unique_fields=["connector", "external_user_id"],
                    update_fields=["username", "last_seen_at"],
                )

            ext_user_id_to_pk: dict[str, Any] = dict(
                ExternalUser.objects.filter(
                    connector=job.connector,
                    external_user_id__in=list(snapshot_enrollments),
                ).values_list("external_user_id", "id")
            )

            # Enrollments: write only added, changed, or stale rows
            existing_enrollment_rows = list(
                Enrollment.objects.filter(course=course).values(
                    "id",
                    "external_user__external_user_id",
                    "role",
                    "is_active",
                    "first_seen_at",
                    "last_seen_at",
                )
            )
            existing_by_ext_id = {
                row["external_user__external_user_id"]: row for row in existing_enrollment_rows
            }

            enrollments_to_upsert: list[Enrollment] = []
            enrollments_added = 0
            enrollments_updated = 0
            enrollments_reactivated = 0
            enrollments_deactivated = 0

            for ext_id, (_, role) in snapshot_enrollments.items():
                ext_user_pk = ext_user_id_to_pk.get(ext_id)
                if not ext_user_pk:
                    continue
                prior_enrollment = existing_by_ext_id.get(ext_id)
                if prior_enrollment is None:
                    enrollments_added += 1
                    enrollments_to_upsert.append(
                        Enrollment(
                            course=course,
                            external_user_id=ext_user_pk,
                            role=role,
                            is_active=True,
                            first_seen_at=now,
                            last_seen_at=now,
                            ended_at=None,
                        )
                    )
                    continue

                was_active = prior_enrollment["is_active"]
                if not was_active:
                    enrollments_reactivated += 1
                elif prior_enrollment["role"] != role:
                    enrollments_updated += 1

                changed = prior_enrollment["role"] != role or not was_active
                last_seen = prior_enrollment["last_seen_at"]
                stale = last_seen is None or last_seen <= stale_before
                if not changed and not stale:
                    continue

                enrollments_to_upsert.append(
                    Enrollment(
                        id=prior_enrollment["id"],
                        course=course,
                        external_user_id=ext_user_pk,
                        role=role,
                        is_active=True,
                        first_seen_at=prior_enrollment["first_seen_at"],
                        last_seen_at=now,
                        ended_at=None,
                    )
                )

            if enrollments_to_upsert:
                Enrollment.objects.bulk_create(
                    enrollments_to_upsert,
                    update_conflicts=True,
                    unique_fields=["course", "external_user"],
                    update_fields=["role", "is_active", "last_seen_at", "ended_at"],
                )

            # Deactivate enrollments that left the snapshot (only rows that are still active)
            missing_enrollment_ids = [
                row["id"]
                for ext_id, row in existing_by_ext_id.items()
                if ext_id not in snapshot_enrollments and row["is_active"]
            ]
            if missing_enrollment_ids:
                enrollments_deactivated += Enrollment.objects.filter(
                    id__in=missing_enrollment_ids
                ).update(is_active=False, ended_at=now)

            # CourseGroup: write new and renamed groups only
            deduped_raw_groups: list[RemoteGroup] = []
            if Capability.GROUPS in caps:
                seen_group_keys: set[tuple[str, str]] = set()
                for rg in raw_groups:
                    group_key = (rg.kind, rg.external_id)
                    if group_key not in seen_group_keys:
                        seen_group_keys.add(group_key)
                        deduped_raw_groups.append(rg)

                existing_groups = {
                    (g.kind, g.external_id): g for g in CourseGroup.objects.filter(course=course)
                }
                groups_to_upsert = []
                for rg in deduped_raw_groups:
                    prior_group = existing_groups.get((rg.kind, rg.external_id))
                    if prior_group is not None and prior_group.name == rg.name:
                        continue
                    groups_to_upsert.append(
                        CourseGroup(
                            id=prior_group.id if prior_group is not None else uuid.uuid4(),
                            course=course,
                            kind=rg.kind,
                            external_id=rg.external_id,
                            name=rg.name,
                            synced_at=now,
                        )
                    )
                if groups_to_upsert:
                    CourseGroup.objects.bulk_create(
                        groups_to_upsert,
                        update_conflicts=True,
                        unique_fields=["course", "kind", "external_id"],
                        update_fields=["name", "synced_at"],
                    )

                seen_keys = {(rg.kind, rg.external_id) for rg in deduped_raw_groups}
                all_groups = list(CourseGroup.objects.filter(course=course).select_related("space"))
                stale_groups = [g for g in all_groups if (g.kind, g.external_id) not in seen_keys]
                for group in stale_groups:
                    if group.space:
                        group.space.status = Organization.Status.ARCHIVED
                        group.space.save(update_fields=["status", "updated_at"])
                        group.space = None
                        group.save(update_fields=["space"])
                    group.delete()

                groups_map: dict[tuple[str, str], Any] = {
                    (g.kind, g.external_id): g.id for g in CourseGroup.objects.filter(course=course)
                }
                course_enrollments_map: dict[str, Any] = dict(
                    Enrollment.objects.filter(course=course, is_active=True).values_list(
                        "external_user__external_user_id", "id"
                    )
                )

                # CourseGroupMembership: create the missing pairs, delete the stale ones
                snapshot_pairs: set[tuple[Any, Any]] = set()
                for rg in raw_groups:
                    group_pk = groups_map.get((rg.kind, rg.external_id))
                    if not group_pk:
                        continue
                    for m in rg.members:
                        m_ext_id = m.external_user_id or user_id_map.get(m.username)
                        if not m_ext_id:
                            continue
                        enrollment_pk = course_enrollments_map.get(str(m_ext_id))
                        if not enrollment_pk:
                            continue
                        snapshot_pairs.add((group_pk, enrollment_pk))

                current_memberships = list(
                    CourseGroupMembership.objects.filter(group__course=course).values_list(
                        "id", "group_id", "enrollment_id"
                    )
                )
                current_pairs = {(g_id, e_id) for _, g_id, e_id in current_memberships}
                memberships_to_create = [
                    CourseGroupMembership(group_id=g_id, enrollment_id=e_id)
                    for g_id, e_id in snapshot_pairs - current_pairs
                ]
                if memberships_to_create:
                    CourseGroupMembership.objects.bulk_create(
                        memberships_to_create, ignore_conflicts=True
                    )
                stale_membership_ids = [
                    m_id
                    for m_id, g_id, e_id in current_memberships
                    if (g_id, e_id) not in snapshot_pairs
                ]
                if stale_membership_ids:
                    CourseGroupMembership.objects.filter(id__in=stale_membership_ids).delete()

            # Link ExternalUser.user (ProviderAccount first, then LTIIdentity where the adapter
            # declares the LTI subject is the user id), scoped to this course's snapshot only
            link_external_users(
                job.connector,
                snapshot_enrollments,
                lti_subject_is_user_id=Capability.LTI_SUBJECT_IS_USER_ID in caps,
            )

            # Active enrolments whose person has no Engage login yet. They are mirrored but give
            # no access until they sign in, so they are counted here rather than skipped silently.
            pending_accounts = ExternalUser.objects.filter(
                connector=job.connector,
                user__isnull=True,
                external_user_id__in=list(snapshot_enrollments),
            ).count()

            # Reconcile spaces. Spaces come back only when the course returns from archive.
            reconcile_spaces(course, reactivate=was_archived and new_status == Course.Status.ACTIVE)

            # Enqueue program sync jobs if enrollments changed
            enrollments_changed = bool(
                enrollments_added
                or enrollments_updated
                or enrollments_deactivated
                or enrollments_reactivated
            )
            if enrollments_changed:
                programs = list(course.programs.all())
                program_jobs = [
                    SyncJob(
                        connector=job.connector,
                        course=None,
                        program=prog,
                        reason=SyncJob.Reason.SCHEDULE,
                        status=SyncJob.Status.QUEUED,
                        not_before=now,
                    )
                    for prog in programs
                ]
                if program_jobs:
                    SyncJob.objects.bulk_create(program_jobs, ignore_conflicts=True)

            counters: dict[str, Any] = {
                "enrollments_total": len(snapshot_enrollments),
                "enrollments_added": enrollments_added,
                "enrollments_updated": enrollments_updated,
                "enrollments_deactivated": enrollments_deactivated,
                "enrollments_reactivated": enrollments_reactivated,
                "groups_synced": len(deduped_raw_groups),
                "unresolved_users": unresolved_count,
                "pending_accounts": pending_accounts,
            }

            job.status = SyncJob.Status.SUCCEEDED
            job.error_code = ""
            job.error_detail = ""
            job.finished_at = now
            job.counters = counters
            job.save(
                update_fields=["status", "error_code", "error_detail", "finished_at", "counters"]
            )

            return SyncResult(status="succeeded", counters=counters, error_code="")
    except Exception as exc:
        logger.exception(
            "Apply phase failed for course %s; its writes were rolled back", course.external_id
        )
        return _handle_job_failure(
            job, "apply_error", counters={}, error_detail=_failure_detail(exc)
        )


def roster_rows_differ(user: User, joined: User, pending: PendingLaunch) -> bool:
    """Tell whether one connector lists two accounts as two different people.

    Two classmates who share a browser look like one person who signs in and launches. Their LMS
    knows better: it lists each of them on a roster row of their own.

    Args:
        user: The account that signed in.
        joined: The launch-only account that owns the launch's identity.
        pending: The launch. An imported account is not linked before its first sign-in, so the
            row that its subject names counts as well.

    Returns:
        True when a connector has a row for each of the two.
    """
    named_by_launch = models.Q(
        user__isnull=True,
        external_user_id=pending.subject,
        connector__registration_id=pending.registration_id,
        connector__kind__in=_LTI_SUBJECT_KINDS,
    )
    theirs = ExternalUser.objects.filter(models.Q(user=joined) | named_by_launch)
    return ExternalUser.objects.filter(
        user=user, connector_id__in=theirs.values("connector_id")
    ).exists()


def lock_rosters(registration_id: uuid.UUID) -> None:
    """Hold back the syncs of the connectors on one LTI registration.

    A sync that ran while two accounts are joined could link the old account to its roster row
    again. That would give it its place back, and turn a chosen leave of the account that stays
    into a removal. Take this lock before the LTI identity, as an approval of a registration does,
    and before any club row, as a sync does.

    Args:
        registration_id: Primary key of the registration.
    """
    list(
        Connector.objects.select_for_update(no_key=True)
        .filter(registration_id=registration_id)
        .order_by("pk")
        .values("pk")
    )


def move_roster_links(user: User, joined: User) -> None:
    """Point the roster rows of a launch-only account at the account it is joined to.

    Args:
        user: The account that stays.
        joined: The account that goes.
    """
    pks = _lock_rows_in_sync_order(ExternalUser.objects.filter(user=joined))
    ExternalUser.objects.filter(pk__in=pks).update(user=user)


def queue_space_syncs(organization_ids: Collection[uuid.UUID]) -> None:
    """Queue a launch sync for the tracked courses behind some spaces.

    Args:
        organization_ids: Primary keys of course and group spaces. Clubs among them are ignored.
    """
    if not organization_ids:
        return
    for course_id in (
        Course.objects.filter(
            models.Q(space__in=organization_ids) | models.Q(groups__space__in=organization_ids),
            tracked=True,
        )
        .values_list("pk", flat=True)
        .distinct()
        .order_by("pk")
    ):
        _queue_launch_sync(course_id)


def link_lti_external_users_for(
    pending: PendingLaunch,
    user: User,
    *,
    adopted_from_user_id: uuid.UUID | None = None,
) -> int:
    """Link LTI-keyed ExternalUser rows (e.g. LTI_NRPS) after LTI identity attachment.

    Runs outside the identity adoption transaction so Membership <-> ExternalUser locks
    never invert. The courses that already list the learner are then refreshed (see
    _refresh_linked_courses). After an adoption these are all the courses that list the joined
    account, because link_external_users_for leaves them alone while a join is coming. Enqueues
    a LAUNCH SyncJob for ``pending.context`` when due.

    Args:
        pending: PendingLaunch whose registration, subject, and optional context apply.
        user: Authenticated Engage user bound to the LTIIdentity.
        adopted_from_user_id: Optional orphan user ID whose ExternalUser rows should transfer.

    Returns:
        The number of ExternalUser records updated.
    """
    user_filter = models.Q(user__isnull=True)
    if adopted_from_user_id is not None:
        user_filter |= models.Q(user_id=adopted_from_user_id)
    with transaction.atomic():
        pks = _lock_rows_in_sync_order(
            ExternalUser.objects.filter(
                connector__registration_id=pending.registration_id,
                connector__login_provider__isnull=True,
                external_user_id=pending.subject,
            ).filter(user_filter)
        )
        updated_count = ExternalUser.objects.filter(pk__in=pks).update(user=user) if pks else 0
    listed_as = models.Q(enrollments__external_user__in=pks)
    if adopted_from_user_id is not None:
        listed_as |= models.Q(enrollments__external_user__user=user)
    _refresh_linked_courses(
        Course.objects.filter(listed_as, tracked=True, enrollments__is_active=True)
        .select_related("connector")
        .distinct(),
        newly_linked=True,
    )

    if pending.context_id is not None and pending.context is not None:
        note_launch(pending.context, user=user)

    return updated_count


def link_external_users_for(account: ProviderAccount, *, join_follows: bool = False) -> int:
    """Link ExternalUser records to an authenticated User account.

    Updates ExternalUser rows for the given provider and external user ID to
    point to account.user, and refreshes the tracked courses that list the learner (see
    _refresh_linked_courses).

    An LTI-only account can be joined to this one only while the two share no organization (see
    attach_lti_identity), so nothing here may give this account a membership the other one holds.
    When a row belonged to another user, the memberships wait for the queued sync.

    Args:
        account: The ProviderAccount instance that was authenticated.
        join_follows: True when the caller is about to join an LTI-only account to this one. The
            courses are then left to link_lti_external_users_for, which runs after the join.

    Returns:
        The number of ExternalUser records updated.
    """
    previous_users = set(
        ExternalUser.objects.filter(
            connector__login_provider=account.provider,
            external_user_id=account.external_user_id,
        )
        .exclude(user=account.user)
        .values_list("user_id", flat=True)
    )
    updated_count = ExternalUser.objects.filter(
        connector__login_provider=account.provider,
        external_user_id=account.external_user_id,
    ).update(user=account.user)
    if join_follows:
        return updated_count

    _refresh_linked_courses(
        Course.objects.filter(
            tracked=True,
            enrollments__external_user__connector__login_provider=account.provider,
            enrollments__external_user__external_user_id=account.external_user_id,
        )
        .select_related("connector")
        .distinct(),
        newly_linked=bool(previous_users),
        may_rebuild=previous_users <= {None},
    )

    return updated_count


def _roster_is_current(
    synced_at: datetime.datetime | None,
    sync_interval: datetime.timedelta,
    now: datetime.datetime,
) -> bool:
    """Tell whether a course's mirrored roster is recent enough to rely on.

    A running worker syncs every tracked course once per interval. A course that missed two has no
    worker (ENGAGE_SYNC_ENABLED off, or stopped) or a sync that keeps failing. Its roster may list
    people who left long ago, and its queued job is not about to run.

    Args:
        synced_at: When the course was last synced, or None for never.
        sync_interval: The connector's sync interval.
        now: Reference timestamp.

    Returns:
        True when the last sync is at most two intervals old.
    """
    return synced_at is not None and now - synced_at <= 2 * sync_interval


def _refresh_linked_courses(
    courses: Iterable[Course], *, newly_linked: bool, may_rebuild: bool = True
) -> None:
    """Bring the courses that list a learner up to date after the learner signed in.

    A newly linked learner has no memberships yet. They are rebuilt from the mirrored enrolments
    after commit, so the learner has the same access as a member who linked before the last sync.
    A roster that is not current is never used for this (see _roster_is_current).

    A launch sync is queued for each course whose last sync is over five minutes old, which soon
    corrects a rebuilt membership, and for each newly linked course that was not rebuilt. Inside
    the five minutes the rebuild replaces a full LMS fetch. Every term start would otherwise queue
    one per course for each first sign-in.

    Args:
        courses: Tracked courses that list the learner, with their connector loaded.
        newly_linked: Whether this sign-in linked the learner to a roster row.
        may_rebuild: False when the memberships must wait for the queued sync.
    """
    now = timezone.now()
    debounce_threshold = now - datetime.timedelta(minutes=5)
    jobs_to_create: list[SyncJob] = []
    for course in courses:
        rebuild = (
            newly_linked
            and may_rebuild
            and _roster_is_current(course.synced_at, course.connector.sync_interval, now)
        )
        if rebuild:
            transaction.on_commit(partial(_reconcile_linked_course, course.pk))
        sync_due = course.synced_at is None or course.synced_at <= debounce_threshold
        if sync_due or (newly_linked and not rebuild):
            jobs_to_create.append(
                SyncJob(
                    connector=course.connector,
                    course=course,
                    reason=SyncJob.Reason.LAUNCH,
                    status=SyncJob.Status.QUEUED,
                    not_before=now,
                )
            )

    if jobs_to_create:
        try:
            with transaction.atomic():
                SyncJob.objects.bulk_create(jobs_to_create, ignore_conflicts=True)
        except IntegrityError:
            pass


# A sign-in rebuilds a course itself only up to this many people, because it reads the whole roster.
SIGN_IN_REBUILD_LIMIT = 1000


def _reconcile_linked_course(course_id: uuid.UUID) -> None:
    """Rebuild one course's memberships after a learner links, without an LMS fetch.

    Runs after the link commits, in its own transaction. The course row is locked with SKIP LOCKED,
    so a login never waits behind a sync that holds it. The reconcile is skipped, and the normal
    launch sync queued instead, when the row is busy, the connector is disabled, the course is
    missing from the LMS or has more than SIGN_IN_REBUILD_LIMIT people, or the reconcile fails. A
    disabled connector's jobs wait unclaimed, so the queued job does the same.

    Args:
        course_id: Primary key of the tracked course.
    """
    try:
        with transaction.atomic():
            course = (
                Course.objects.select_for_update(of=("self",), skip_locked=True)
                .select_related("connector")
                .filter(pk=course_id)
                .first()
            )
            if (
                course is not None
                and course.connector.enabled
                and course.status != Course.Status.MISSING
                and course.enrollments.filter(is_active=True).count() <= SIGN_IN_REBUILD_LIMIT
            ):
                reconcile_spaces(course)
                return
    except Exception:
        logger.exception("Could not reconcile memberships for course %s after a link", course_id)
    _queue_launch_sync(course_id)


def _queue_launch_sync(course_id: uuid.UUID) -> None:
    """Queue one launch sync for a course. The queued-job index keeps it to one per course.

    Args:
        course_id: Primary key of the course to sync.
    """
    try:
        connector_id = (
            Course.objects.filter(pk=course_id).values_list("connector_id", flat=True).first()
        )
        if connector_id is None:
            return
        with transaction.atomic():
            SyncJob.objects.bulk_create(
                [
                    SyncJob(
                        connector_id=connector_id,
                        course_id=course_id,
                        reason=SyncJob.Reason.LAUNCH,
                        status=SyncJob.Status.QUEUED,
                        not_before=timezone.now(),
                    )
                ],
                ignore_conflicts=True,
            )
    except Exception:
        logger.exception("Could not queue a launch sync for course %s after a link", course_id)


def _supports_site_groups(connector: Connector) -> bool:
    """Tell whether the connector's adapter mirrors site groups.

    Args:
        connector: Connector to inspect.

    Returns:
        True if the adapter declares site groups. False when the adapter cannot be built, such as
        a missing secret, since the sync reports that on its own.
    """
    try:
        return Capability.SITE_GROUPS in get_adapter(connector).capabilities()
    except Exception:
        return False


def enqueue_due(now: datetime.datetime | None = None) -> list[SyncJob]:
    """Enqueue scheduled synchronization jobs for all tracked courses due for sync.

    For each enabled connector, enqueues a SyncJob with reason="schedule" for
    any tracked course whose synced_at is None or older than connector.sync_interval.
    Uses deduplication on queued jobs.

    Args:
        now: Optional current timestamp override.

    Returns:
        List of newly enqueued SyncJob instances.
    """
    if now is None:
        now = timezone.now()

    all_enqueued: list[SyncJob] = []
    for connector in Connector.objects.filter(enabled=True):
        cutoff = now - connector.sync_interval
        due_courses = (
            Course.objects.filter(connector=connector, tracked=True)
            .filter(models.Q(synced_at__isnull=True) | models.Q(synced_at__lte=cutoff))
            .annotate(recent_failure=_failed_since(cutoff))
            .filter(recent_failure=False)
        )

        existing_queued_course_ids = set(
            SyncJob.objects.filter(
                connector=connector,
                status=SyncJob.Status.QUEUED,
                course__in=due_courses,
            ).values_list("course_id", flat=True)
        )

        jobs_to_create = [
            SyncJob(
                connector=connector,
                course=c,
                reason=SyncJob.Reason.SCHEDULE,
                status=SyncJob.Status.QUEUED,
                not_before=now,
            )
            for c in due_courses
            if c.id not in existing_queued_course_ids
        ]

        if jobs_to_create:
            try:
                with transaction.atomic():
                    created = SyncJob.objects.bulk_create(jobs_to_create, ignore_conflicts=True)
                    all_enqueued.extend(created)
            except IntegrityError:
                pass

        # Site groups (Moodle cohorts) are listed and synced by the connector's catalogue job. It
        # is due once per sync interval: never while one is queued or running, never right after
        # a success (a site with no cohorts, or a group synced between interval and last-seen
        # refresh, must not re-queue it every tick) and never right after a failure.
        catalogue_jobs = SyncJob.objects.filter(
            connector=connector, course__isnull=True, program__isnull=True
        )
        site_groups_due = (
            _supports_site_groups(connector)
            and not catalogue_jobs.filter(
                models.Q(status__in=[SyncJob.Status.QUEUED, SyncJob.Status.RUNNING])
                | models.Q(
                    status__in=[SyncJob.Status.SUCCEEDED, SyncJob.Status.FAILED],
                    finished_at__gte=cutoff,
                )
            ).exists()
        )
        if site_groups_due:
            try:
                with transaction.atomic():
                    all_enqueued.extend(
                        SyncJob.objects.bulk_create(
                            [
                                SyncJob(
                                    connector=connector,
                                    course=None,
                                    program=None,
                                    reason=SyncJob.Reason.SCHEDULE,
                                    status=SyncJob.Status.QUEUED,
                                    not_before=now,
                                )
                            ],
                            ignore_conflicts=True,
                        )
                    )
            except IntegrityError:
                pass

    return all_enqueued


def claim_next_job(worker_id: str, now: datetime.datetime | None = None) -> SyncJob | None:
    """Claim the next eligible queued SyncJob under lock.

    Recovers hung running jobs (claimed_at <= now - 30m) by requeuing them,
    then acquires the next queued job using SELECT ... FOR UPDATE SKIP LOCKED.
    Sets status to 'running' and claimed_at to now, committing before returning.

    Args:
        worker_id: Identifier of the claiming worker process.
        now: Optional current timestamp override.

    Returns:
        Claimed SyncJob instance, or None if no eligible job is queued.
    """
    if now is None:
        now = timezone.now()

    with transaction.atomic():
        hung_cutoff = now - datetime.timedelta(minutes=30)
        hung_jobs = list(
            SyncJob.objects.select_for_update()
            .filter(
                status=SyncJob.Status.RUNNING,
                claimed_at__lte=hung_cutoff,
            )
            .order_by("claimed_at", "created_at")
        )

        newly_queued_targets: set[tuple[Any, Any, Any]] = set()
        for hung_job in hung_jobs:
            hung_job.attempts += 1
            target_key = (hung_job.connector_id, hung_job.course_id, hung_job.program_id)
            has_queued = (
                target_key in newly_queued_targets
                or SyncJob.objects.filter(
                    connector_id=hung_job.connector_id,
                    course=hung_job.course,
                    program=hung_job.program,
                    status=SyncJob.Status.QUEUED,
                ).exists()
            )

            if has_queued:
                hung_job.status = SyncJob.Status.SKIPPED
                hung_job.error_code = "superseded_while_hung"
                hung_job.error_detail = HUNG_JOB_DETAIL
                hung_job.finished_at = now
                hung_job.save(
                    update_fields=[
                        "status",
                        "error_code",
                        "error_detail",
                        "finished_at",
                        "attempts",
                    ]
                )
            elif hung_job.attempts >= 5:
                hung_job.status = SyncJob.Status.FAILED
                hung_job.error_code = "hung_timeout"
                hung_job.error_detail = HUNG_JOB_DETAIL
                hung_job.finished_at = now
                hung_job.save(
                    update_fields=[
                        "status",
                        "error_code",
                        "error_detail",
                        "finished_at",
                        "attempts",
                    ]
                )
            else:
                delay_minutes = min(2**hung_job.attempts, 360)
                hung_job.status = SyncJob.Status.QUEUED
                hung_job.claimed_at = None
                hung_job.not_before = now + datetime.timedelta(minutes=delay_minutes)
                try:
                    with transaction.atomic():
                        hung_job.save(
                            update_fields=["status", "claimed_at", "not_before", "attempts"]
                        )
                except IntegrityError:
                    # A queued job for this course was inserted after the check above, so the
                    # partial unique index rejected the requeue. Keep the claim's timestamp.
                    hung_job.status = SyncJob.Status.SKIPPED
                    hung_job.error_code = "superseded_while_hung"
                    hung_job.error_detail = HUNG_JOB_DETAIL
                    hung_job.finished_at = now
                    hung_job.save(
                        update_fields=[
                            "status",
                            "error_code",
                            "error_detail",
                            "finished_at",
                            "attempts",
                        ]
                    )
                else:
                    newly_queued_targets.add(target_key)

        # A course never has two queued jobs (partial unique index), so SKIP LOCKED on the
        # queued row stops two workers claiming one course. A second queued insert waits for
        # the first claim to commit, after which the RUNNING exclusion below sees it.
        running_courses = SyncJob.objects.filter(
            status=SyncJob.Status.RUNNING, course__isnull=False
        ).values("course_id")
        # A catalogue job (no course, no program) waits for a running one of its connector. A nudge
        # can queue one while a scheduled refresh runs, and two full refreshes must not overlap.
        running_catalogues = SyncJob.objects.filter(
            status=SyncJob.Status.RUNNING, course__isnull=True, program__isnull=True
        ).values("connector_id")
        # A disabled connector's queued jobs wait unclaimed until it is enabled again.
        # of=("self",) locks only the job row. Without it, the connector join also locks the
        # shared Connector row, and SKIP LOCKED then hides every job of that connector from
        # the other worker.
        job = (
            SyncJob.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(
                status=SyncJob.Status.QUEUED,
                not_before__lte=now,
                connector__enabled=True,
            )
            .exclude(course_id__in=running_courses)
            .exclude(
                course__isnull=True,
                program__isnull=True,
                connector_id__in=running_catalogues,
            )
            .order_by("not_before", "created_at")
            .first()
        )
        if job is None:
            return None

        job.status = SyncJob.Status.RUNNING
        job.claimed_at = now
        job.save(update_fields=["status", "claimed_at"])
        logger.info(
            "Worker %s claimed sync job %s for course %s",
            worker_id,
            job.id,
            job.course_id,
        )
        return job


# A learner that the last successful sync did not map can trigger another launch sync after this
# long. It matches the 5-minute debounce that link_external_users_for uses on login.
USER_LAUNCH_RETRY_WINDOW = datetime.timedelta(minutes=5)
# A nudged sync waits this long, so a burst of changes is picked up by one job.
NUDGE_DELAY = datetime.timedelta(seconds=60)
# A cohort nudge does not queue a full catalogue run within this long of the last one finishing.
CATALOGUE_RERUN_WINDOW = datetime.timedelta(minutes=10)


def _roster_flags(user: User) -> dict[str, Exists]:
    """Return the annotations that tell whether a sync has added the user to a course.

    Args:
        user: The launching user.

    Returns:
        ``user_mirrored`` and ``user_in_space`` expressions to annotate a Course queryset with.
    """
    return {
        "user_mirrored": Exists(
            Enrollment.objects.filter(
                course=OuterRef("pk"),
                external_user__user=user,
                is_active=True,
            )
        ),
        # Any membership state counts. A learner who left keeps a row, so a launch does not
        # re-queue a sync for them on every visit.
        "user_in_space": Exists(
            Membership.objects.filter(organization_id=OuterRef("space_id"), user=user)
        ),
    }


# How long a launch waits for one step of its sync: to be picked up, and then to finish. The worker
# polls every 30 seconds by default. After this the learner is told what to do instead.
LAUNCH_WAIT_LIMIT = datetime.timedelta(minutes=2)

# Connectors whose roster is keyed by the LTI subject, so link_external_users can recognise a person
# who has no account on a login provider. Keep in step with Capability.LTI_SUBJECT_IS_USER_ID.
_LTI_SUBJECT_KINDS = (Connector.Kind.LTI_NRPS, Connector.Kind.MOODLE)

CourseAccess = Literal["waiting", "unavailable"]


def course_access_for(
    user: User, launched_at: Mapping[uuid.UUID, datetime.datetime]
) -> dict[uuid.UUID, CourseAccess]:
    """Say which of the user's launched courses have not added them yet.

    This grants nothing. It only explains why a course's pages are still closed, and it depends
    only on the user's own launches and the rosters of those courses. It never looks at the page
    that was asked for, so the answer cannot tell whether an event or a club exists.

    Args:
        user: The launching user.
        launched_at: When the user last launched each LTIContext, by its primary key.

    Returns:
        Context primary keys mapped to ``waiting`` while the sync that this launch needs is about
        to run or running, and to ``unavailable`` when that sync is late or failing, or ran and did
        not find the user. A context is absent when there is nothing to wait for: the user is in
        the course or is staff, Engage does not mirror the course, or its sync has no account to
        recognise the user by.
    """
    if not launched_at or user.is_staff:
        return {}
    now = timezone.now()
    oldest = now - LAUNCH_WAIT_LIMIT
    roster = _roster_flags(user)
    jobs = SyncJob.objects.filter(course=OuterRef("pk"))
    # A nudge can hold the course's one queued job back for NUDGE_DELAY. A retry waits longer than
    # that, so a failing sync is not waited for.
    coming = models.Q(
        status=SyncJob.Status.QUEUED, not_before__range=(oldest, now + NUDGE_DELAY)
    ) | models.Q(status=SyncJob.Status.RUNNING, claimed_at__gte=oldest)
    # The two ways link_external_users maps a roster row to a user.
    can_be_added = models.Q(
        Exists(
            ProviderAccount.objects.filter(
                provider_id=OuterRef("connector__login_provider_id"), user=user
            )
        )
    ) | models.Q(
        Exists(
            LTIIdentity.objects.filter(
                registration_id=OuterRef("connector__registration_id"), user=user
            )
        ),
        connector__kind__in=_LTI_SUBJECT_KINDS,
    )
    # A failed job that a newer launch superseded is SKIPPED. Every job a worker skips was claimed
    # by one, and it keeps that claimed_at.
    ended = jobs.filter(
        status__in=(SyncJob.Status.SUCCEEDED, SyncJob.Status.FAILED, SyncJob.Status.SKIPPED),
        claimed_at__isnull=False,
    )
    courses = (
        Course.objects.filter(
            lti_context_id__in=list(launched_at),
            tracked=True,
            connector__enabled=True,
            space__status=Organization.Status.ACTIVE,
            synced_at__isnull=False,
        )
        .filter(can_be_added)
        .exclude(
            Exists(
                Membership.objects.filter(
                    organization_id=OuterRef("space_id"),
                    user=user,
                    state=Membership.State.ACTIVE,
                )
            )
        )
        .exclude(roster["user_mirrored"] & roster["user_in_space"])
        .annotate(
            sync_coming=Exists(jobs.filter(coming)),
            last_tried_at=Subquery(ended.order_by("-claimed_at").values("claimed_at")[:1]),
        )
        .values_list(
            "lti_context_id",
            "synced_at",
            "connector__sync_interval",
            "sync_coming",
            "last_tried_at",
        )
    )
    access: dict[uuid.UUID, CourseAccess] = {}
    for context_id, synced_at, sync_interval, sync_coming, last_tried_at in courses:
        # A sync that started after the launch has read the roster this launch needs. Later syncs,
        # queued by other people's launches, do not start the wait again.
        tried = last_tried_at is not None and last_tried_at >= launched_at[context_id]
        waiting = sync_coming and not tried and _roster_is_current(synced_at, sync_interval, now)
        access[context_id] = "waiting" if waiting else "unavailable"
    return access


def note_launch(context: LTIContext, *, user: User | None = None) -> None:
    """Process an LTI launch event and ensure course tracking and synchronization.

    Prefers native connectors (Open edX, Moodle) ahead of LTI_NRPS. When no connector exists
    on the registration at all and the context carries an ``nrps_memberships_url`` alongside
    a registration ``auth_token_url``, auto-provisions an ``LTI_NRPS`` connector and tracked
    course, then enqueues a launch-reason sync job under the existing staleness/debounce rules.

    Args:
        context: LTIContext instance from the launch.
        user: The launching user, when the launch knows one. Without a user, only the
            staleness rule applies. The pre-login redirect has no user yet.
    """
    now = timezone.now()
    launch_window_start = now - datetime.timedelta(minutes=15)
    retry_window_start = now - USER_LAUNCH_RETRY_WINDOW
    annotations: dict[str, Any] = {"recent_failure": _failed_since(launch_window_start)}
    if user is not None:
        annotations.update(_roster_flags(user))
        # The learner's link time on the connector's login provider, or None when there is no
        # such account. A value doubles as the linked gate. Sync maps through this provider only.
        # A connector with no login provider links through the LTI identity of its registration
        # (Capability.LTI_SUBJECT_IS_USER_ID or LTI_NRPS), so that identity's creation time is used.
        annotations["linked_since"] = Case(
            When(
                connector__login_provider__isnull=True,
                then=Subquery(
                    LTIIdentity.objects.filter(
                        registration_id=OuterRef("connector__registration_id"), user=user
                    )
                    .order_by()
                    .values("created_at")[:1]
                ),
            ),
            default=Subquery(
                ProviderAccount.objects.filter(
                    provider_id=OuterRef("connector__login_provider_id"), user=user
                )
                .order_by()
                .values("created_at")[:1]
            ),
            output_field=models.DateTimeField(),
        )
        # Only a successful run applies the roster link step, so failed and skipped jobs are
        # left out. Only a success inside the retry window can matter, so older ones are not read.
        annotations["last_succeeded_at"] = Subquery(
            SyncJob.objects.filter(
                course=OuterRef("pk"),
                status=SyncJob.Status.SUCCEEDED,
                finished_at__gte=retry_window_start,
            )
            .order_by("-finished_at")
            .values("finished_at")[:1]
        )
    connectors = list(
        Connector.objects.filter(registration__deployments=context.deployment_id)
        .select_related("registration")
        .order_by(
            Case(
                When(kind=Connector.Kind.LTI_NRPS, then=models.Value(1)),
                default=models.Value(0),
                output_field=models.IntegerField(),
            ),
            "created_at",
        )
    )
    active_auto_connectors: list[tuple[Connector, str]] = []
    for conn in connectors:
        if not conn.enabled or not conn.auto_track_launched_courses:
            continue
        if conn.kind == Connector.Kind.LTI_NRPS and (
            not context.nrps_memberships_url
            or conn.registration is None
            or not conn.registration.auth_token_url
        ):
            continue
        ext_id = get_adapter(conn).external_course_id_for(context)
        if ext_id is not None:
            active_auto_connectors.append((conn, ext_id))

    course: Course | None = None
    if active_auto_connectors or any(
        conn.kind == Connector.Kind.LTI_NRPS and conn.enabled and conn.auto_track_launched_courses
        for conn in connectors
    ):
        course_matches = models.Q(connector__kind=Connector.Kind.LTI_NRPS, lti_context=context)
        for conn, ext_id in active_auto_connectors:
            course_matches |= models.Q(connector=conn, external_id=ext_id)
        course = (
            Course.objects.filter(
                connector__registration__deployments=context.deployment_id,
                connector__auto_track_launched_courses=True,
                connector__enabled=True,
            )
            .filter(course_matches)
            .annotate(
                _is_native=Case(
                    When(connector__kind=Connector.Kind.LTI_NRPS, then=models.Value(1)),
                    default=models.Value(0),
                    output_field=models.IntegerField(),
                ),
                **annotations,
            )
            .select_related("connector")
            .order_by("_is_native", "created_at")
            .first()
        )

    if course is not None and course.connector.kind == Connector.Kind.LTI_NRPS:
        native_candidates = [
            (conn, ext_id)
            for conn, ext_id in active_auto_connectors
            if conn.kind != Connector.Kind.LTI_NRPS
        ]
        if native_candidates:
            native_connector, native_external_id = native_candidates[0]
            try:
                with transaction.atomic():
                    native_course = Course.objects.create(
                        connector=native_connector,
                        external_id=native_external_id,
                        title=context.title,
                        short_code=context.label,
                        tracked=True,
                        lti_context=None,
                    )
                    _hand_over_lti_context(native_course, context)
                course = native_course
            except IntegrityError:
                existing_native = (
                    Course.objects.filter(
                        connector=native_connector, external_id=native_external_id
                    )
                    .select_related("connector")
                    .first()
                )
                if existing_native is not None:
                    course = existing_native

    if course is None:
        if connectors:
            if not active_auto_connectors:
                return
            connector, ext_id = active_auto_connectors[0]
            if connector.kind == Connector.Kind.LTI_NRPS:
                if connector.registration is None or not connector.registration.nrps_auto_mirror:
                    return
                course_title = (context.title or context.label or context.context_id)[:500]
                course_short_code = context.label[:64]
            else:
                course_title = context.title
                course_short_code = context.label

            try:
                with transaction.atomic():
                    course = Course.objects.create(
                        connector=connector,
                        external_id=ext_id,
                        title=course_title,
                        short_code=course_short_code,
                        tracked=True,
                        lti_context=context,
                    )
            except IntegrityError:
                course = (
                    Course.objects.filter(connector=connector, external_id=ext_id)
                    .select_related("connector")
                    .first()
                )
                if course is None:
                    if (
                        connector.kind != Connector.Kind.LTI_NRPS
                        and Course.objects.filter(
                            lti_context=context, connector__kind=Connector.Kind.LTI_NRPS
                        ).exists()
                    ):
                        try:
                            with transaction.atomic():
                                course = Course.objects.create(
                                    connector=connector,
                                    external_id=ext_id,
                                    title=course_title,
                                    short_code=course_short_code,
                                    tracked=True,
                                    lti_context=None,
                                )
                                _hand_over_lti_context(course, context)
                        except IntegrityError:
                            return
                    else:
                        return
        else:
            deployment = LTIDeployment.objects.select_related("registration").get(
                pk=context.deployment_id
            )
            registration = deployment.registration
            if (
                not registration.nrps_auto_mirror
                or not context.nrps_memberships_url
                or not registration.auth_token_url
            ):
                return
            try:
                base_url = normalize_site_url(registration.issuer)
            except ValueError:
                base_url = registration.issuer.rstrip("/") or context.nrps_memberships_url.rstrip(
                    "/"
                )
            connector_name = f"{registration.platform_family or registration.issuer} (NRPS)"[:120]
            try:
                with transaction.atomic():
                    connector = Connector.objects.create(
                        kind=Connector.Kind.LTI_NRPS,
                        name=connector_name,
                        registration=registration,
                        base_url=base_url[:500],
                        enabled=True,
                        auto_track_launched_courses=True,
                    )
            except IntegrityError:
                existing_connector = (
                    Connector.objects.filter(
                        registration=registration,
                        kind=Connector.Kind.LTI_NRPS,
                        enabled=True,
                        auto_track_launched_courses=True,
                    )
                    .select_related("registration")
                    .first()
                )
                if existing_connector is None:
                    return
                connector = existing_connector
            ext_id = nrps_course_external_id(deployment.deployment_id, context.context_id)
            try:
                with transaction.atomic():
                    course = Course.objects.create(
                        connector=connector,
                        external_id=ext_id,
                        title=(context.title or context.label or context.context_id)[:500],
                        short_code=context.label[:64],
                        tracked=True,
                        lti_context=context,
                    )
            except IntegrityError:
                course = (
                    Course.objects.filter(connector=connector, external_id=ext_id)
                    .select_related("connector")
                    .first()
                )
                if course is None:
                    return

    if course.lti_context_id != context.id:
        if course.lti_context_id is not None:
            logger.warning(
                "Course %s is already linked to LTIContext %s; refusing handover to %s",
                course.pk,
                course.lti_context_id,
                context.id,
            )
            return
        if course.connector.kind != Connector.Kind.LTI_NRPS:
            try:
                with transaction.atomic():
                    _hand_over_lti_context(course, context)
            except IntegrityError:
                return
        else:
            try:
                with transaction.atomic():
                    if Course.objects.filter(lti_context=context).exclude(pk=course.pk).exists():
                        return
                    locked_nrps = Course.objects.select_for_update(of=("self",)).get(pk=course.pk)
                    if locked_nrps.lti_context_id is not None:
                        if locked_nrps.lti_context_id != context.id:
                            logger.warning(
                                "Course %s is already linked to LTIContext %s; "
                                "refusing handover to %s",
                                locked_nrps.pk,
                                locked_nrps.lti_context_id,
                                context.id,
                            )
                            return
                    else:
                        locked_nrps.lti_context = context
                        locked_nrps.save(update_fields=["lti_context", "updated_at"])
                        course.lti_context = context
                        course.lti_context_id = context.id
            except IntegrityError:
                return

    if not course.tracked:
        course.tracked = True
        course.save(update_fields=["tracked"])

    recent_failure = bool(getattr(course, "recent_failure", False))
    # A course created or re-read by this launch has no annotation. It counts as mirrored and as
    # a member, and as not linked, so only its staleness decides. A new course is always stale.
    # A course with no space has no membership to check.
    user_mirrored = bool(getattr(course, "user_mirrored", True))
    user_in_space = bool(getattr(course, "user_in_space", True))
    needs_membership = course.space_id is not None and not user_in_space
    linked_since: datetime.datetime | None = getattr(course, "linked_since", None)
    last_succeeded_at: datetime.datetime | None = getattr(course, "last_succeeded_at", None)
    # A successful sync that finished after the link ran the roster link step with this account.
    # A learner it still did not map is not retried until the window has passed.
    synced_since_link = (
        linked_since is not None
        and last_succeeded_at is not None
        and last_succeeded_at > linked_since
        and last_succeeded_at >= retry_window_start
    )
    user_sync_due = (
        linked_since is not None
        and (not user_mirrored or needs_membership)
        and not synced_since_link
    )
    stale = course.synced_at is None or course.synced_at <= launch_window_start
    if (stale or user_sync_due) and not recent_failure:
        SyncJob.objects.bulk_create(
            [
                SyncJob(
                    connector=course.connector,
                    course=course,
                    reason=SyncJob.Reason.LAUNCH,
                    status=SyncJob.Status.QUEUED,
                    not_before=now,
                )
            ],
            ignore_conflicts=True,
        )


def request_sync(connector: Connector) -> int:
    """Queue a manual sync for every tracked course of an enabled connector.

    Args:
        connector: Connector whose tracked courses should be synchronized now.

    Returns:
        Number of courses queued (zero for a disabled connector).
    """
    if not connector.enabled:
        return 0
    courses = list(Course.objects.filter(connector=connector, tracked=True))
    SyncJob.objects.bulk_create(
        [
            SyncJob(
                connector=connector,
                course=course,
                reason=SyncJob.Reason.MANUAL,
                status=SyncJob.Status.QUEUED,
                not_before=timezone.now(),
            )
            for course in courses
        ],
        ignore_conflicts=True,
    )
    return len(courses)


def _catalogue_not_before(connector: Connector, now: datetime.datetime) -> datetime.datetime:
    """Return the earliest time a nudge may run the connector's catalogue job.

    A run in progress has no end time yet, so the job waits a full rerun window. Otherwise it
    waits until ``CATALOGUE_RERUN_WINDOW`` after the last run finished, and never less than
    ``NUDGE_DELAY`` from now.

    Args:
        connector: Connector whose catalogue jobs are checked.
        now: Reference time for the nudge.

    Returns:
        The not_before time for a catalogue job queued by a nudge.
    """
    catalogues = SyncJob.objects.filter(
        connector=connector, course__isnull=True, program__isnull=True
    )
    if catalogues.filter(status=SyncJob.Status.RUNNING).exists():
        return now + CATALOGUE_RERUN_WINDOW
    last_finished = catalogues.filter(
        status__in=(SyncJob.Status.SUCCEEDED, SyncJob.Status.FAILED),
        finished_at__gte=now - CATALOGUE_RERUN_WINDOW,
    ).aggregate(latest=Max("finished_at"))["latest"]
    if last_finished is None:
        return now + NUDGE_DELAY
    return max(now + NUDGE_DELAY, last_finished + CATALOGUE_RERUN_WINDOW)


def request_nudge_sync(
    connector: Connector,
    *,
    external_course_id: str | None = None,
    refresh_site_groups: bool = False,
) -> int:
    """Queue the syncs that a platform change nudge asks for, without repeating queued ones.

    A nudge says that enrolments or groups changed in one course, or that cohorts changed. It
    queues a sync of that tracked course, and the connector's catalogue job when cohorts changed
    and the adapter mirrors site groups (the catalogue job is what refreshes them). A course job
    waits one minute, so a burst of changes lands on one queued job. A catalogue job is deferred
    rather than dropped while a run is in progress or has just ended: it waits for the rerun
    window (see ``_catalogue_not_before``), and the running job cannot start it early. A target
    that already has a queued job gets no second one; a queued job due later than the target's
    time is pulled forward to it, so a job queued for a later schedule does not hold the change
    back.

    Args:
        connector: Connector to nudge. A disabled connector queues nothing.
        external_course_id: Upstream course id to sync, or None for no course sync.
        refresh_site_groups: Whether cohorts changed, so the catalogue job should run.

    Returns:
        The number of new jobs queued by this call. Pulling a queued job forward queues none.
    """
    if not connector.enabled:
        return 0
    targets: list[Course | None] = []
    if external_course_id is not None:
        targets.extend(
            Course.objects.filter(connector=connector, tracked=True, external_id=external_course_id)
        )
    if refresh_site_groups and _supports_site_groups(connector):
        targets.append(None)
    now = timezone.now()
    not_before = now + NUDGE_DELAY
    queued = SyncJob.objects.filter(
        connector=connector, status=SyncJob.Status.QUEUED, program__isnull=True
    )
    jobs: list[SyncJob] = []
    for course in targets:
        due = not_before if course is not None else _catalogue_not_before(connector, now)
        pending = queued.filter(course=course).first()
        if pending is None:
            jobs.append(
                SyncJob(
                    connector=connector,
                    course=course,
                    reason=SyncJob.Reason.NUDGE,
                    status=SyncJob.Status.QUEUED,
                    not_before=due,
                )
            )
        elif pending.not_before > due:
            queued.filter(pk=pending.pk).update(not_before=due)
    if jobs:
        SyncJob.objects.bulk_create(jobs, ignore_conflicts=True)
    return len(jobs)


def set_course_tracked(course: Course, *, tracked: bool, actor: User) -> Course:
    """Turn synchronization of one course on or off.

    Turning tracking on queues a manual sync through track_course. Turning it off only stops
    future scheduled and launch syncs; the mirror rows stay until retention removes them.

    Args:
        course: Course to change.
        tracked: Desired tracking state.
        actor: Staff user making the change.

    Returns:
        The updated Course.
    """
    if tracked:
        return track_course(course.connector, course.external_id, actor=actor)
    course.tracked = False
    course.save(update_fields=["tracked", "updated_at"])
    return course


@transaction.atomic
def save_program(program: Program) -> None:
    """Create or update a program's space and bring its members up to date.

    Called after a program and its courses are saved, so a new program gets its space at
    once rather than after the next enrolment change. A renamed program renames its space.

    Args:
        program: Saved Program instance, with its courses already set.
    """
    space = ensure_space(program)
    Organization.objects.filter(pk=space.pk).exclude(name=program.name).update(
        name=program.name, updated_at=timezone.now()
    )
    reconcile_program_space(program)


@transaction.atomic
def delete_program(program: Program) -> None:
    """Archive a program's space, then delete the program.

    The space is archived rather than left active, so its members stop seeing it. Its
    memberships and events stay, as for any archived organisation.

    Args:
        program: Program to delete.
    """
    # Program row first, then its space: the order ensure_space uses, so the two cannot deadlock.
    locked_space_id = (
        Program.objects.select_for_update()
        .filter(pk=program.pk)
        .values_list("space_id", flat=True)
        .first()
    )
    if locked_space_id is not None:
        space = Organization.objects.select_for_update().get(pk=locked_space_id)
        space.status = Organization.Status.ARCHIVED
        space.save(update_fields=["status", "updated_at"])
    program.delete()


@transaction.atomic
def save_connector(connector: Connector) -> None:
    """Validate and save a connector, so every admin save runs through the service layer.

    Args:
        connector: Connector to save.

    Raises:
        ValidationError: If the connector fails model validation.
    """
    connector.full_clean()
    connector.save()


def course_data_for(user: User) -> list[dict[str, Any]]:
    """Return the courses and groups Engage mirrors for one user.

    The output holds no LMS username and no LMS user or course identifier, so it is safe to
    show the user. It is the transparency view of the user's own data.

    Args:
        user: The signed-in user.

    Returns:
        One dict per enrolment: course_id (Engage UUID), title, role, is_active, synced_at, and
        the groups the user belongs to in that course.
    """
    enrollments = list(
        Enrollment.objects.filter(external_user__user=user)
        .select_related("course")
        .order_by("course__title", "course__pk")
    )
    groups_by_enrollment: dict[uuid.UUID, list[dict[str, str]]] = {}
    for membership in CourseGroupMembership.objects.filter(
        enrollment__external_user__user=user
    ).select_related("group"):
        groups_by_enrollment.setdefault(membership.enrollment_id, []).append(
            {"kind": membership.group.kind, "name": membership.group.name}
        )
    return [
        {
            "course_id": enrollment.course_id,
            "title": enrollment.course.title or enrollment.course.short_code,
            "role": enrollment.role,
            "is_active": enrollment.is_active,
            "synced_at": enrollment.course.synced_at,
            "groups": groups_by_enrollment.get(enrollment.pk, []),
        }
        for enrollment in enrollments
    ]


__all__ = [
    "SpaceChanges",
    "course_data_for",
    "SyncResult",
    "claim_next_job",
    "course_access_for",
    "discover_courses",
    "enqueue_due",
    "fail_job_after_exception",
    "link_external_users_for",
    "link_lti_external_users_for",
    "note_launch",
    "reconcile_program_space",
    "reconcile_spaces",
    "sync_course",
    "track_course",
]
