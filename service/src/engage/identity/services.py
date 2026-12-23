"""Business domain services for identity resolution, account linking, and LTI adoption."""

from __future__ import annotations

import logging
import uuid

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.connectors.services import (
    link_external_users_for,
    link_lti_external_users_for,
    lock_rosters,
    move_roster_links,
    queue_space_syncs,
    roster_rows_differ,
)
from engage.events.models import RecordSource
from engage.events.services import join_registrations, lock_shared_events
from engage.feedback.services import join_feedback
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.imports.erased import ErasedPersonError, kept_out, lti_key, provider_key
from engage.lti.models import (
    NAMELESS_LEARNER,
    AgsScoreJob,
    LaunchGrant,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.notifications.services import join_channel_preferences
from engage.organizations.services import (
    MembershipConflictError,
    join_club_applications,
    join_memberships,
)

logger = logging.getLogger(__name__)

_ACCOUNT_CHANGED = "This account changed while you were signing in. Open the link again."


class IdentityError(Exception):
    """Base exception for identity service operations."""


class IdentityConflictError(IdentityError):
    """Raised when an identity cannot be linked or adopted due to account conflict."""


class InactiveUserError(IdentityError):
    """Raised when an existing account is deactivated."""


class UnclaimedAccountError(IdentityError):
    """Raised when a launch belongs to an imported account that nobody has signed in to yet."""


def _address_if_free(email: str | None, *, owner: User | None = None) -> str | None:
    """Return an address from a sign-in, unless another account already has it.

    Args:
        email: The address the sign-in gave, if any.
        owner: The account that is about to get the address, when it exists already.

    Returns:
        The address, or None when there is none or another account has it.
    """
    if not email:
        return None
    others = User.objects.filter(email__iexact=email)
    if owner is not None:
        others = others.exclude(pk=owner.pk)
    return None if others.exists() else email


def _complete_first_sign_in(
    identity: ProviderAccount | LTIIdentity, *, name: str, email: str | None
) -> None:
    """Hand an imported account to the person who signed in with its identity.

    The User row is locked first and the identity is read again after it, because an erasure locks
    the User and then deletes the identity. When the account was completed, closed or erased in the
    meantime, nothing changes here. The caller looks the identity up again afterwards in any case.

    Args:
        identity: The identity that was just verified, read without a lock.
        name: The person's name from the sign-in. Empty keeps the name from the file.
        email: The person's address from the sign-in. A launch without a login provider gives none.
    """
    with transaction.atomic():
        user = User.objects.select_for_update(no_key=True).get(pk=identity.user_id)
        try:
            identity.refresh_from_db(fields=["user"])
        except ObjectDoesNotExist:
            return
        if identity.user_id != user.pk or not user.is_active or user.unclaimed_since is None:
            return
        user.display_name = name or user.display_name
        user.unclaimed_since = None
        user.save(update_fields=["display_name", "unclaimed_since"])
        address = _address_if_free(email, owner=user)
        if address is not None:
            user.email = User.objects.normalize_email(address)
            try:
                with transaction.atomic():
                    user.save(update_fields=["email"])
            except IntegrityError:
                # Another account took the address after the check, so this one goes without.
                logger.info("No address stored for user=%s: another account has it", user.pk)
        record("identity.claimed", user, actor=user, changes={"user_id": user.pk})


def _locked_owner(
    identities: QuerySet[ProviderAccount] | QuerySet[LTIIdentity],
) -> User | None:
    """Lock the account that owns an identity and return it, if it still owns it then.

    Args:
        identities: A query that matches at most one identity.

    Returns:
        The locked account, or None when nobody has the identity, or it has moved just now. No
        account is locked then.
    """
    user_id = identities.values_list("user_id", flat=True).first()
    if user_id is None:
        return None
    with transaction.atomic():
        user = User.objects.select_for_update(no_key=True).get(pk=user_id)
        if identities.filter(user=user).exists():
            return user
        # The caller locks the present owner next. A join holds both accounts, in primary-key
        # order, so nobody may wait for one of them with the other one locked.
        transaction.set_rollback(True)
    return None


@transaction.atomic
def create_imported_account(
    *,
    display_name: str,
    subject: str,
    provider: LoginProvider | None = None,
    registration: LTIRegistration | None = None,
) -> tuple[User, bool]:
    """Find the account that signs in with an identity, or create it before anyone has.

    The new account has no address, no password and no rights. It is marked as unclaimed until the
    first sign-in with this identity. An account that exists is not changed, apart from the date on
    one that nobody has signed in to yet, which counts from the last import.

    Args:
        display_name: The person's name in the file, for a new account.
        subject: The identifier that the sign-in sends for this person.
        provider: The login provider that sends it. Exactly one of this and the next is given.
        registration: The LTI platform that sends it.

    Returns:
        The account, locked when it existed, and whether it was created. It can be closed.

    Raises:
        ErasedPersonError: If the person was erased and has not signed in since.
        ValueError: If neither a login provider nor an LTI platform is given.
    """
    identity: ProviderAccount | LTIIdentity
    identities: QuerySet[ProviderAccount] | QuerySet[LTIIdentity]
    if provider is not None:
        identity = ProviderAccount(provider=provider, external_user_id=subject)
        identities = ProviderAccount.objects.filter(provider=provider, external_user_id=subject)
        key = provider_key(provider.pk, subject)
    elif registration is not None:
        identity = LTIIdentity(registration=registration, subject=subject)
        identities = LTIIdentity.objects.filter(registration=registration, subject=subject)
        key = lti_key(registration.issuer, subject)
    else:
        raise ValueError("An imported account needs a login provider or an LTI platform.")
    user = _locked_owner(identities)
    if user is None:
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    display_name=display_name, unclaimed_since=timezone.now()
                )
                identity.user = user
                identity.save()
                # Only now: an erasure that is still running holds the old identity, and the save
                # above waits for it. Before that, its key could not be seen.
                if kept_out([key]):
                    raise ErasedPersonError
                return user, True
        except IntegrityError:
            # The person signed in, or another import added them, since the first look.
            user = _locked_owner(identities)
            if user is None:
                raise
    if user.is_active and user.unclaimed_since is not None:
        user.unclaimed_since = timezone.now()
        user.save(update_fields=["unclaimed_since"])
    return user, False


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
    created with their profile details. The first sign-in to an account that an import made
    completes that account (see _complete_first_sign_in). Handles concurrent creations gracefully
    under database race conditions.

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
        if user.unclaimed_since is not None:
            _complete_first_sign_in(account, name=profile.name, email=profile.email)
            return resolve_provider_user(provider, profile, join_follows=join_follows)
        if profile.username and account.username != profile.username:
            account.username = profile.username
        account.last_login_at = timezone.now()
        account.save(update_fields=["username", "last_login_at"])
        link_external_users_for(account, join_follows=join_follows)
        return user

    # Create new user; do not steal or link email if already taken by another account
    user_email = _address_if_free(profile.email)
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
            if existing_account.user.unclaimed_since is not None:
                # An import made the account a moment ago.
                return resolve_provider_user(provider, profile, join_follows=join_follows)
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


def _join_accounts(identity: LTIIdentity, user: User, pending: PendingLaunch) -> list[uuid.UUID]:
    """Join the launch-only account that owns an identity to the account that signed in.

    Rows are locked in the documented order: both users by primary key, the connectors, the
    identity, the shared events, the organizations, then the memberships and registrations. An
    erasure locks the User first and deletes the identity later, so the identity is read again here.

    Args:
        identity: The identity of the launch, read without a lock.
        user: The account that signed in. It stays.
        pending: The launch.

    Returns:
        Primary keys of the organizations in which two memberships became one.

    Raises:
        IdentityConflictError: If the two accounts must not be joined. Nothing is changed then.
    """
    # No key lock: foreign-key checks from event writers on these rows must not wait on this.
    users_by_id = {
        uid: User.objects.select_for_update(no_key=True).get(pk=uid)
        for uid in sorted([identity.user_id, user.pk])
    }
    joined, user = users_by_id[identity.user_id], users_by_id[user.pk]
    lock_rosters(pending.registration_id)
    locked_identity = (
        LTIIdentity.objects.select_for_update(of=("self",))
        .filter(pk=identity.pk, user__in=(joined, user))
        .first()
    )
    if locked_identity is None or not user.is_active:
        raise IdentityConflictError(_ACCOUNT_CHANGED)
    if locked_identity.user_id == user.pk:
        # The same person opened the launch twice, and the other request joined the accounts.
        return []

    # Adoption safety guard: only true unlinked LTI orphans can be adopted
    if not is_adoptable_lti_orphan(locked_identity, user=joined):
        logger.warning(
            "Refusing adoption: registration=%s, token_hash=%s, user=%s is not an orphan",
            pending.registration_id,
            pending.token_hash[:16],
            joined.pk,
        )
        raise IdentityConflictError("LTI identity is bound to an active registered account.")

    different_people = roster_rows_differ(user, joined, pending)
    shared_events = lock_shared_events(user, joined)
    if shared_events and (
        different_people or any(event.source != RecordSource.IMPORTED for event in shared_events)
    ):
        raise IdentityConflictError(
            "Conflicting event registrations exist between LTI identity and OAuth account."
        )
    try:
        merged = join_memberships(
            user,
            joined,
            roster_rows_differ=different_people,
            share_an_event=bool(shared_events),
        )
    except MembershipConflictError as exc:
        raise IdentityConflictError(
            "Conflicting organization memberships exist between LTI identity and OAuth account."
        ) from exc
    join_registrations(user, joined, shared_events)
    move_roster_links(user, joined)
    join_feedback(user, joined)
    join_club_applications(user, joined)
    join_channel_preferences(user, joined)
    LaunchGrant.objects.filter(user=joined).update(user=user)
    _transfer_ags_score_jobs(joined, user)

    locked_identity.user = user
    locked_identity.save(update_fields=["user"])

    if not joined.share_course_signals:
        # An opt-out holds for the person, whichever account they set it on.
        user.share_course_signals = False
        user.save(update_fields=["share_course_signals"])
    # The launch-only account stays as an inactive row for what still names it.
    joined.is_active = False
    joined.unclaimed_since = None
    joined.joined_into = user
    joined.save(update_fields=["is_active", "unclaimed_since", "joined_into"])
    record(
        "identity.linked",
        locked_identity,
        actor=user,
        changes={
            "registration_id": pending.registration_id,
            "user_id": user.pk,
            "adopted_from_user_id": joined.pk,
        },
    )
    return merged


def attach_lti_identity(pending: PendingLaunch, oauth_user: User) -> User:
    """Attach a pending LTI launch identity to an authenticated OAuth user.

    If an identity already exists for this registration and subject:
    - If bound to oauth_user: returns oauth_user.
    - If bound to a legacy LTI-only user (no email, no staff flag, no provider accounts):
      adopts the identity, transfers all memberships/registrations/attendance, and
      deactivates the orphan user. Where both have a membership or a registration, the two become
      one if an import or a roster sync explains it (see join_memberships).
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
    merged: list[uuid.UUID] = []
    with transaction.atomic():
        identities = LTIIdentity.objects.filter(
            registration=pending.registration, subject=pending.subject
        )
        # No lock yet: the users come first (see _join_accounts).
        identity = identities.first()
        if identity is None:
            try:
                with transaction.atomic():
                    # An erasure deletes the identities it finds, so a later one would stay. When
                    # the create fails, this lock goes with it, because a join locks two accounts
                    # in their own order.
                    user = User.objects.select_for_update(no_key=True).get(pk=oauth_user.pk)
                    if not user.is_active:
                        raise IdentityConflictError(_ACCOUNT_CHANGED)
                    identity = LTIIdentity.objects.create(
                        registration=pending.registration,
                        subject=pending.subject,
                        user=oauth_user,
                    )
                record(
                    "identity.linked",
                    identity,
                    actor=oauth_user,
                    changes={
                        "registration_id": pending.registration_id,
                        "user_id": oauth_user.pk,
                        "adopted_from_user_id": None,
                    },
                )
            except IntegrityError:
                # Another request created it a moment ago.
                identity = identities.get()
        if identity.user_id != oauth_user.pk:
            adopted_from_user_id = identity.user_id
            merged = _join_accounts(identity, oauth_user, pending)

    # Run after the adoption transaction commits, so no launch waits on a roster refresh with the
    # accounts locked.
    link_lti_external_users_for(
        pending,
        oauth_user,
        adopted_from_user_id=adopted_from_user_id,
    )
    queue_space_syncs(merged)
    return oauth_user


def complete_first_launch(pending: PendingLaunch) -> None:
    """Complete the imported account that a launch without a login provider belongs to.

    Run this outside the transaction that locks the pending launch. An erasure locks the User
    first and the launch after it.

    Args:
        pending: The checked PendingLaunch.
    """
    identity = LTIIdentity.objects.filter(
        registration=pending.registration, subject=pending.subject
    ).first()
    if identity is not None:
        name = "" if pending.display_name == NAMELESS_LEARNER else pending.display_name
        _complete_first_sign_in(identity, name=name, email=None)


def lock_launch_account(token_hash: str) -> None:
    """Lock the account that a pending launch signs in to, before the launch itself is locked.

    A launch updates the account at its end. An erasure and a join lock the account first, and the
    launch and the identity after it, so a launch has to do the same. Without an account for the
    launch, nothing is locked.

    Args:
        token_hash: Digest of the token from the launch redirection URL.
    """
    pending = PendingLaunch.objects.filter(token_hash=token_hash).first()
    if pending is not None:
        _locked_owner(
            LTIIdentity.objects.filter(
                registration=pending.registration_id, subject=pending.subject
            )
        )


def resolve_lti_only_user(pending: PendingLaunch) -> User:
    """Resolve or create a launch-only User for registrations without a login provider.

    Args:
        pending: Active PendingLaunch record.

    Returns:
        User associated with the LTI identity.

    Raises:
        InactiveUserError: If the resolved user account is deactivated.
        UnclaimedAccountError: If an import made the account and this is its first sign-in. Roll
            back, call ``complete_first_launch``, then try again.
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
            if existing_identity.user.unclaimed_since is not None:
                raise UnclaimedAccountError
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
            if retried_user.unclaimed_since is not None:
                raise UnclaimedAccountError from exc
            return retried_user
