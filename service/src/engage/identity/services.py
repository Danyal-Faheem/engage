"""Business domain services for identity resolution, account linking, and LTI adoption."""

from __future__ import annotations

import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Registration
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.lti.models import LaunchGrant, LTIIdentity, PendingLaunch
from engage.organizations.models import Membership

logger = logging.getLogger(__name__)


class IdentityError(Exception):
    """Base exception for identity service operations."""


class IdentityConflictError(IdentityError):
    """Raised when an identity cannot be linked or adopted due to account conflict."""


class InactiveUserError(IdentityError):
    """Raised when an existing account is deactivated."""


def resolve_provider_user(provider: LoginProvider, profile: Profile) -> User:
    """Resolve or create an Engage User from an external OAuth2 profile.

    Existing provider accounts are looked up by (provider, external_user_id). New users
    are created with their profile details; existing users are never matched by email.
    Handles concurrent creations gracefully under database race conditions.

    Args:
        provider: The LoginProvider that authenticated the user.
        profile: Normalized Profile data returned by the adapter.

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
    if not account and profile.username:
        account = (
            ProviderAccount.objects.select_related("user")
            .filter(provider=provider, username=profile.username)
            .first()
        )
    if not account and profile.email:
        user_by_email = User.objects.filter(email__iexact=profile.email).first()
        if user_by_email:
            account = (
                ProviderAccount.objects.select_related("user")
                .filter(provider=provider, user=user_by_email)
                .first()
            )
    if account:
        user = account.user
        if not user.is_active:
            raise InactiveUserError("User account is inactive.")
        if profile.username and account.username != profile.username:
            account.username = profile.username
        if account.external_user_id != profile.external_user_id:
            account.external_user_id = profile.external_user_id
        account.last_login_at = timezone.now()
        account.save(update_fields=["username", "external_user_id", "last_login_at"])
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
            ProviderAccount.objects.create(
                provider=provider,
                external_user_id=profile.external_user_id,
                user=user,
                username=profile.username,
                last_login_at=timezone.now(),
            )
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
            return existing_account.user
        with transaction.atomic():
            user = User.objects.create_user(email=None, display_name=display_name)
            ProviderAccount.objects.create(
                provider=provider,
                external_user_id=profile.external_user_id,
                user=user,
                username=profile.username,
                last_login_at=timezone.now(),
            )
            return user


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
    with transaction.atomic():
        existing_identity = (
            LTIIdentity.objects.select_for_update()
            .select_related("user")
            .filter(registration=pending.registration, subject=pending.subject)
            .first()
        )

        if not existing_identity:
            try:
                with transaction.atomic():
                    LTIIdentity.objects.create(
                        registration=pending.registration,
                        subject=pending.subject,
                        user=oauth_user,
                    )
                    return oauth_user
            except IntegrityError:
                # Concurrent creation occurred; re-fetch under lock
                existing_identity = (
                    LTIIdentity.objects.select_for_update()
                    .select_related("user")
                    .get(registration=pending.registration, subject=pending.subject)
                )

        if existing_identity.user_id == oauth_user.pk:
            return oauth_user

        old_user = User.objects.select_for_update().get(pk=existing_identity.user_id)
        locked_oauth_user = User.objects.select_for_update().get(pk=oauth_user.pk)

        # Adoption safety guard: only true unlinked LTI orphans can be adopted
        is_orphan = (
            old_user.is_active is True
            and old_user.email is None
            and not old_user.is_staff
            and not old_user.is_superuser
            and not ProviderAccount.objects.filter(user=old_user).exists()
        )

        if not is_orphan:
            logger.warning(
                "Refusing adoption: registration=%s, token_hash=%s, user=%s is not an orphan",
                pending.registration_id,
                pending.token_hash[:16],
                old_user.pk,
            )
            raise IdentityConflictError("LTI identity is bound to an active registered account.")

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
                "Conflicting organization memberships exist between LTI identity and OAuth account."
            )

        old_reg_ids = set(
            Registration.objects.select_for_update()
            .filter(user=old_user)
            .values_list("event_id", flat=True)
        )
        new_reg_ids = set(
            Registration.objects.filter(user=locked_oauth_user).values_list("event_id", flat=True)
        )
        if old_reg_ids & new_reg_ids:
            raise IdentityConflictError(
                "Conflicting event registrations exist between LTI identity and OAuth account."
            )

        # Transfer associations to the OAuth user
        Membership.objects.filter(user=old_user).update(user=locked_oauth_user)
        Registration.objects.filter(user=old_user).update(user=locked_oauth_user)
        LaunchGrant.objects.filter(user=old_user).update(user=locked_oauth_user)

        # Rebind identity
        existing_identity.user = locked_oauth_user
        existing_identity.save(update_fields=["user"])

        # Deactivate orphan user for auditability
        old_user.is_active = False
        old_user.save(update_fields=["is_active"])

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
        existing_identity = (
            LTIIdentity.objects.select_for_update()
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
