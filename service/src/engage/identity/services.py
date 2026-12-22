"""Business domain services for identity resolution, account linking, and LTI adoption."""

from __future__ import annotations

import logging
import uuid

from django.db import IntegrityError, transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.connectors.services import link_external_users_for, link_lti_external_users_for
from engage.events.models import Registration
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.lti.models import AgsScoreJob, LaunchGrant, LTIIdentity, PendingLaunch
from engage.organizations.models import Membership

logger = logging.getLogger(__name__)


class IdentityError(Exception):
    """Base exception for identity service operations."""


class IdentityConflictError(IdentityError):
    """Raised when an identity cannot be linked or adopted due to account conflict."""


class InactiveUserError(IdentityError):
    """Raised when an existing account is deactivated."""


def is_adoptable_lti_orphan(identity: LTIIdentity, *, user: User | None = None) -> bool:
    """Return whether an ``LTIIdentity`` belongs to an adoptable unlinked LTI orphan account.

    Args:
        identity: Existing ``LTIIdentity`` candidate.
        user: Optional pre-locked or pre-loaded ``User`` owning ``identity``.

    Returns:
        ``True`` if the owning account is active, email-less, non-staff, has no linked external
        provider accounts, and owns no other ``LTIIdentity`` records.
    """
    owner = user if user is not None else identity.user
    return (
        owner.is_active is True
        and owner.email is None
        and not owner.is_staff
        and not owner.is_superuser
        and not ProviderAccount.objects.filter(user=owner).exists()
        and not owner.lti_identities.exclude(pk=identity.pk).exists()
    )


def resolve_provider_user(
    provider: LoginProvider, profile: Profile, *, join_follows: bool = False
) -> User:
    """Resolve or create an Engage User from an external OAuth2 profile.

    Accounts are looked up only by (provider, external_user_id). Usernames and emails never
    match an existing user, and an existing account's external_user_id is never rewritten,
    so a reused email or username cannot reach another person's account. New users are
    created with their profile details. Handles concurrent creations gracefully under
    database race conditions.

    Args:
        provider: The LoginProvider that authenticated the user.
        profile: Normalized Profile data returned by the adapter.
        join_follows: True when the caller is about to join an LTI-only account to this one with
            attach_lti_identity (see link_external_users_for).

    Returns:
        The resolved active User instance.

    Raises:
        InactiveUserError: If the resolved user account is deactivated.
    """
    account = (
        ProviderAccount.objects.select_related("user")
        .filter(provider=provider, external_user_id=profile.external_user_id)
        .first()
    )
    if account:
        user = account.user
        if not user.is_active:
            raise InactiveUserError("User account is inactive.")
        if profile.username and account.username != profile.username:
            account.username = profile.username
        account.last_login_at = timezone.now()
        account.save(update_fields=["username", "last_login_at"])
        link_external_users_for(account, join_follows=join_follows)
        return user

    # Create new user; do not steal or link email if already taken by another account
    user_email = profile.email
    if user_email and User.objects.filter(email__iexact=user_email).exists():
        user_email = None

    display_name = profile.name or profile.username or "Campus Member"

    try:
        with transaction.atomic():
            user = User.objects.create_user(
                email=user_email,
                display_name=display_name,
            )
            account = ProviderAccount.objects.create(
                provider=provider,
                external_user_id=profile.external_user_id,
                user=user,
                username=profile.username,
                last_login_at=timezone.now(),
            )
            link_external_users_for(account, join_follows=join_follows)
            return user
    except IntegrityError as exc:
        # Concurrent create occurred; re-fetch existing account
        existing_account = (
            ProviderAccount.objects.select_related("user")
            .filter(provider=provider, external_user_id=profile.external_user_id)
            .first()
        )
        if existing_account:
            if not existing_account.user.is_active:
                raise InactiveUserError("User account is inactive.") from exc
            link_external_users_for(existing_account, join_follows=join_follows)
            return existing_account.user
        with transaction.atomic():
            user = User.objects.create_user(email=None, display_name=display_name)
            account = ProviderAccount.objects.create(
                provider=provider,
                external_user_id=profile.external_user_id,
                user=user,
                username=profile.username,
                last_login_at=timezone.now(),
            )
            link_external_users_for(account, join_follows=join_follows)
            return user


def _transfer_ags_score_jobs(old_user: User, target_user: User) -> None:
    """Transfer ``AgsScoreJob`` rows from an adopted orphan user to ``target_user``.

    Locks all jobs for both users in ``(line_item_id, pk)`` order and resolves
    ``(line_item, user)`` collisions by keeping ``target_job`` with merged timestamps and
    bumped revision, resetting non-``RUNNING`` target jobs to ``QUEUED`` so ``old_job``
    (even if previously ``RUNNING``) can be safely deleted without crashing workers.

    Args:
        old_user: Deactivated orphan user being adopted.
        target_user: Authenticated target user receiving the LTI identity.
    """
    old_line_item_ids = list(
        AgsScoreJob.objects.filter(user=old_user).values_list("line_item_id", flat=True)
    )
    if not old_line_item_ids:
        return
    locked_jobs = list(
        AgsScoreJob.objects.select_for_update(of=("self",))
        .filter(
            line_item_id__in=old_line_item_ids,
            user_id__in=[old_user.pk, target_user.pk],
        )
        .order_by("line_item_id", "pk")
    )
    old_jobs = [job for job in locked_jobs if job.user_id == old_user.pk]
    if not old_jobs:
        return
    target_by_item = {job.line_item_id: job for job in locked_jobs if job.user_id == target_user.pk}
    for old_job in old_jobs:
        target_job = target_by_item.get(old_job.line_item_id)
        if target_job is None:
            old_job.user = target_user
            old_job.save(update_fields=["user", "updated_at"])
            continue

        latest_sent = max(
            (
                ts
                for ts in (old_job.last_sent_timestamp, target_job.last_sent_timestamp)
                if ts is not None
            ),
            default=None,
        )
        next_revision = max(old_job.revision, target_job.revision) + 1
        update_fields = ["last_sent_timestamp", "revision", "updated_at"]
        target_job.last_sent_timestamp = latest_sent
        target_job.revision = next_revision
        if old_job.event_timestamp > target_job.event_timestamp:
            target_job.target_state = old_job.target_state
            target_job.event_timestamp = old_job.event_timestamp
            target_job.not_before = old_job.not_before
            target_job.observed_at = old_job.observed_at
            update_fields.extend(["target_state", "event_timestamp", "not_before", "observed_at"])
        if target_job.status != AgsScoreJob.Status.RUNNING:
            target_job.status = AgsScoreJob.Status.QUEUED
            target_job.attempts = 0
            target_job.claimed_at = None
            target_job.finished_at = None
            target_job.error_code = ""
            target_job.error_detail = ""
            update_fields.extend(
                [
                    "status",
                    "attempts",
                    "claimed_at",
                    "finished_at",
                    "error_code",
                    "error_detail",
                ]
            )
        target_job.save(update_fields=update_fields)
        old_job.delete()


def attach_lti_identity(pending: PendingLaunch, oauth_user: User) -> User:
    """Attach a pending LTI launch identity to an authenticated OAuth user.

    If an identity already exists for this registration and subject:
    - If bound to oauth_user: returns oauth_user.
    - If bound to a legacy LTI-only user (no email, no staff flag, no provider accounts):
      adopts the identity, transfers all memberships/registrations/attendance, and
      deactivates the orphan user.
    - If bound to a registered user or another OAuth account: refuses with IdentityConflictError.

    Args:
        pending: Active PendingLaunch record.
        oauth_user: The currently authenticated OAuth User.

    Returns:
        The target User instance.

    Raises:
        IdentityConflictError: If the LTI identity cannot be safely attached.
    """
    adopted_from_user_id: uuid.UUID | None = None
    with transaction.atomic():
        existing_identity = (
            LTIIdentity.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(registration=pending.registration, subject=pending.subject)
            .first()
        )

        created_identity: LTIIdentity | None = None
        if not existing_identity:
            try:
                with transaction.atomic():
                    created_identity = LTIIdentity.objects.create(
                        registration=pending.registration,
                        subject=pending.subject,
                        user=oauth_user,
                    )
            except IntegrityError:
                # Concurrent creation occurred; re-fetch under lock
                existing_identity = (
                    LTIIdentity.objects.select_for_update(of=("self",))
                    .select_related("user")
                    .get(registration=pending.registration, subject=pending.subject)
                )

        if created_identity is not None:
            record(
                "identity.linked",
                created_identity,
                actor=oauth_user,
                changes={
                    "registration_id": pending.registration_id,
                    "user_id": oauth_user.pk,
                    "adopted_from_user_id": None,
                },
            )

        if existing_identity is not None and existing_identity.user_id != oauth_user.pk:
            # Acquire locks in sorted primary key order to prevent deadlocks (ACT-10). No key
            # lock: foreign-key checks from event writers on these rows must not wait on this.
            users_by_id = {
                uid: User.objects.select_for_update(no_key=True).get(pk=uid)
                for uid in sorted([existing_identity.user_id, oauth_user.pk])
            }
            old_user = users_by_id[existing_identity.user_id]
            locked_oauth_user = users_by_id[oauth_user.pk]

            # Adoption safety guard: only true unlinked LTI orphans can be adopted
            is_orphan = is_adoptable_lti_orphan(existing_identity, user=old_user)

            if not is_orphan:
                logger.warning(
                    "Refusing adoption: registration=%s, token_hash=%s, user=%s is not an orphan",
                    pending.registration_id,
                    pending.token_hash[:16],
                    old_user.pk,
                )
                raise IdentityConflictError(
                    "LTI identity is bound to an active registered account."
                )

            # Check for overlapping memberships or registrations
            old_org_ids = set(
                Membership.objects.select_for_update()
                .filter(user=old_user)
                .values_list("organization_id", flat=True)
            )
            new_org_ids = set(
                Membership.objects.filter(user=locked_oauth_user).values_list(
                    "organization_id", flat=True
                )
            )
            if old_org_ids & new_org_ids:
                raise IdentityConflictError(
                    "Conflicting organization memberships exist between LTI identity and "
                    "OAuth account."
                )

            old_reg_ids = set(
                Registration.objects.select_for_update()
                .filter(user=old_user)
                .values_list("event_id", flat=True)
            )
            new_reg_ids = set(
                Registration.objects.filter(user=locked_oauth_user).values_list(
                    "event_id", flat=True
                )
            )
            if old_reg_ids & new_reg_ids:
                raise IdentityConflictError(
                    "Conflicting event registrations exist between LTI identity and OAuth account."
                )

            # Transfer associations to the OAuth user
            Membership.objects.filter(user=old_user).update(user=locked_oauth_user)
            Registration.objects.filter(user=old_user).update(user=locked_oauth_user)
            LaunchGrant.objects.filter(user=old_user).update(user=locked_oauth_user)
            _transfer_ags_score_jobs(old_user, locked_oauth_user)

            # Rebind identity
            existing_identity.user = locked_oauth_user
            existing_identity.save(update_fields=["user"])

            # Deactivate orphan user for auditability
            old_user.is_active = False
            old_user.save(update_fields=["is_active"])
            adopted_from_user_id = old_user.pk
            record(
                "identity.linked",
                existing_identity,
                actor=locked_oauth_user,
                changes={
                    "registration_id": pending.registration_id,
                    "user_id": locked_oauth_user.pk,
                    "adopted_from_user_id": adopted_from_user_id,
                },
            )

    # Run after the adoption transaction commits so Membership <-> ExternalUser locks never invert.
    link_lti_external_users_for(
        pending,
        oauth_user,
        adopted_from_user_id=adopted_from_user_id,
    )
    return oauth_user


def resolve_lti_only_user(pending: PendingLaunch) -> User:
    """Resolve or create a launch-only User for registrations without a login provider.

    Args:
        pending: Active PendingLaunch record.

    Returns:
        User associated with the LTI identity.

    Raises:
        InactiveUserError: If the resolved user account is deactivated.
    """
    with transaction.atomic():
        # of=("self",): a plain lock would also take the User row FOR UPDATE after the identity,
        # which inverts the User-first order that erasure uses when it deletes this identity.
        existing_identity = (
            LTIIdentity.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(registration=pending.registration, subject=pending.subject)
            .first()
        )
        if existing_identity:
            if not existing_identity.user.is_active:
                raise InactiveUserError("User account is inactive.")
            return existing_identity.user

        display_name = pending.display_name or "Campus Learner"
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    email=None,
                    display_name=display_name,
                )
                LTIIdentity.objects.create(
                    registration=pending.registration,
                    subject=pending.subject,
                    user=user,
                )
                return user
        except IntegrityError as exc:
            retried_user = (
                LTIIdentity.objects.select_related("user")
                .get(registration=pending.registration, subject=pending.subject)
                .user
            )
            if not retried_user.is_active:
                raise InactiveUserError("User account is inactive.") from exc
            return retried_user
