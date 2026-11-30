"""Account-state guard for the services that create seats and memberships."""

from __future__ import annotations

from django.core.exceptions import PermissionDenied

from engage.accounts.models import User


def lock_user_for_write(user: User, refusal: str) -> None:
    """Lock the user row, then refuse the write if the account was erased or deactivated.

    The lock is taken without key, so foreign-key checks from writers that only insert rows that
    reference the user do not wait on it. Any other transaction that updates the user row does wait
    on it, including erasure, a last-login update, and a profile save. A write that waits here
    therefore sees the committed erasure and never reads a stale ``is_active`` or ``deleted_at``
    from the caller's in-memory copy. Callers must take this lock
    before any Event, Organization, Membership, or Registration lock. The documented order is
    User, Event, Organization, Membership, Registration, and erasure follows the same order.

    Args:
        user: The user performing the write.
        refusal: Message for the PermissionDenied raised when the account is closed.

    Raises:
        PermissionDenied: If the locked account is inactive or has been erased.
    """
    locked = User.objects.select_for_update(no_key=True).get(pk=user.pk)
    if not locked.is_active or locked.deleted_at is not None:
        raise PermissionDenied(refusal)
