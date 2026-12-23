"""Officer seats from a file: nobody gets one without staff, and nobody is told."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from django.db.models import QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import resolve_provider_user
from engage.imports import services
from engage.imports.models import ImportedSeat, ImportRow
from engage.imports.services import decide_seats
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.organizations.models import Membership, OfficerPosition, Organization, Term
from engage.organizations.services import (
    appoint_officer,
    archive_organization,
    can_manage_organization,
    remove_member,
)
from imports_support import NOTHING, run, sent

SARA = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}
TOM = {"source_id": "p-2", "subject": "sub-2", "display_name": "Tom Lee"}
OFFICER = {
    "club_source_id": "c-1",
    "person_source_id": "p-1",
    "role": "officer",
    "officer_title": "Treasurer",
}


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who runs the import and decides the seats."""
    return User.objects.create_user(
        email="imp-staff@example.edu", display_name="Campus Staff", is_staff=True
    )


@pytest.fixture
def provider(db: None) -> LoginProvider:
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        client_id="c",
        client_secret_env="TEST_SECRET",
    )


@pytest.fixture
def club(staff: User, provider: LoginProvider) -> Organization:
    """A listed club and two people from the same source."""
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess Club", "visibility": "listed"})
    run(staff, "people", SARA, TOM, login_provider=provider)
    return Organization.objects.get()


def _seat(staff: User, **row: str) -> ImportedSeat:
    """Import one officer and return the seat that waits."""
    run(staff, "memberships", {**OFFICER, **row})
    return ImportedSeat.objects.get()


def _decided(seat: ImportedSeat) -> tuple[str, str]:
    """Return the outcome of a seat and the reason."""
    seat.refresh_from_db()
    return seat.outcome, seat.skip_reason


def test_an_approved_officer_has_the_seat_and_gets_its_rights_at_the_first_sign_in(
    staff: User, club: Organization, provider: LoginProvider
) -> None:
    today = timezone.localdate()
    president = OfficerPosition.objects.create(organization=club, title="President")
    term = Term.objects.create(
        name="Now", starts_on=today - timedelta(days=30), ends_on=today + timedelta(days=30)
    )
    seat = _seat(staff, officer_title="", position="President", term="Now")
    # The review rows are deleted after a while. A decision can come later.
    ImportRow.objects.all().delete()

    assert decide_seats(staff, [seat.pk], approve=True) == 1

    assert _decided(seat) == ("appointed", "")
    assert (seat.decided_by, seat.decided_at is not None) == (staff, True)
    membership = Membership.objects.get()
    assert (membership.role, membership.position, membership.term, membership.origin) == (
        "officer",
        president,
        term,
        "imported",
    )
    assert (membership.starts_on, membership.term_ends_on) == (today, term.ends_on)
    event = AuditEvent.objects.get(action="import.seats_decided")
    assert (event.actor, event.changes) == (staff, {"appointed": 1})
    assert AuditEvent.objects.get(action="membership.role_changed").actor == staff

    user = resolve_provider_user(
        provider,
        Profile(external_user_id="sub-1", username="sara", email=None, name="Sara Khan"),
    )
    assert user.pk == membership.user_id
    assert can_manage_organization(user, club)


def test_a_seat_can_be_approved_after_the_first_sign_in_and_only_once(
    staff: User, club: Organization, provider: LoginProvider
) -> None:
    seat = _seat(staff)
    user = resolve_provider_user(
        provider,
        Profile(external_user_id="sub-1", username="sara", email=None, name="Sara Khan"),
    )
    assert not can_manage_organization(user, club)

    assert decide_seats(staff, [seat.pk, seat.pk, 999_999], approve=True) == 1
    assert can_manage_organization(user, club)
    assert Membership.objects.get().officer_title == "Treasurer"

    assert decide_seats(staff, [seat.pk], approve=False) == 0
    assert _decided(seat) == ("appointed", "")


def test_a_declined_officer_stays_a_member(staff: User, club: Organization) -> None:
    seat = _seat(staff)

    assert decide_seats(staff, [seat.pk], approve=False) == 1

    assert _decided(seat) == ("declined", "")
    assert Membership.objects.get().role == "member"
    assert AuditEvent.objects.get(action="import.seats_decided").changes == {"declined": 1}
    # The same file again does not ask a second time.
    batch = run(staff, "memberships", OFFICER)
    assert batch.counts["unchanged"] == 1
    assert _decided(seat) == ("declined", "")


def _end_term(staff: User, seat: ImportedSeat) -> None:
    today = timezone.localdate()
    seat.term = Term.objects.create(
        name="Old", starts_on=today - timedelta(days=90), ends_on=today - timedelta(days=1)
    )
    seat.save()


def _end_seat(staff: User, seat: ImportedSeat) -> None:
    seat.ends_on = timezone.localdate() - timedelta(days=1)
    seat.save()


def _remove(staff: User, seat: ImportedSeat) -> None:
    remove_member(staff, seat.membership)


def _archive(staff: User, seat: ImportedSeat) -> None:
    archive_organization(staff, seat.membership.organization)


def _close(staff: User, seat: ImportedSeat) -> None:
    User.objects.filter(pk=seat.membership.user_id).update(is_active=False)


def _appoint(staff: User, seat: ImportedSeat) -> None:
    appoint_officer(staff, seat.membership, title="Chair")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_end_term, "The end of an officer's seat cannot be in the past."),
        (_end_seat, "The end of an officer's seat cannot be in the past."),
        (_remove, "Only active members can become officers."),
        (_archive, "Archived organizations cannot appoint officers."),
        (_close, "This person's account is closed."),
        (_appoint, "This person is an officer of the club already."),
    ],
)
def test_a_seat_that_cannot_be_given_is_skipped_with_the_reason(
    staff: User,
    club: Organization,
    change: Callable[[User, ImportedSeat], None],
    reason: str,
) -> None:
    seat = _seat(staff)
    change(staff, seat)
    before = Membership.objects.values().get()

    assert decide_seats(staff, [seat.pk], approve=True) == 1

    assert _decided(seat) == ("skipped", reason)
    assert Membership.objects.values().get() == before


def test_one_seat_that_is_skipped_does_not_stop_the_next(staff: User, club: Organization) -> None:
    run(staff, "memberships", OFFICER, {**OFFICER, "person_source_id": "p-2"})
    first, second = ImportedSeat.objects.order_by("pk")
    remove_member(staff, first.membership)

    assert decide_seats(staff, [first.pk, second.pk], approve=True) == 2

    assert (_decided(first)[0], _decided(second)[0]) == ("skipped", "appointed")
    changes: Any = AuditEvent.objects.get(action="import.seats_decided").changes
    assert changes == {"skipped": 1, "appointed": 1}


@pytest.mark.parametrize("connection_is_gone", [False, True])
def test_one_seat_that_fails_waits_and_does_not_stop_the_next(
    staff: User,
    club: Organization,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    connection_is_gone: bool,
) -> None:
    """The seats before it are saved, so an error would tell staff that nothing was."""
    run(staff, "memberships", OFFICER, {**OFFICER, "person_source_id": "p-2"})
    first, second = ImportedSeat.objects.order_by("pk")

    def fail_for_one(actor: User, membership: Membership, **seat: Any) -> Membership:
        if membership.pk == first.membership_id:
            appoint_officer(actor, membership, **seat)
            raise DatabaseError(membership.user.display_name)
        return appoint_officer(actor, membership, **seat)

    monkeypatch.setattr(services, "appoint_officer", fail_for_one)
    if connection_is_gone:
        monkeypatch.setattr(connection, "is_usable", lambda: False)
        with pytest.raises(DatabaseError):
            decide_seats(staff, [first.pk, second.pk], approve=True)
        assert _decided(second)[0] == "pending"
        return

    assert decide_seats(staff, [first.pk, second.pk], approve=True) == 1

    assert (_decided(first)[0], _decided(second)[0]) == ("pending", "appointed")
    first.membership.refresh_from_db()
    assert first.membership.role == "member"
    assert f"seat {first.pk}" in caplog.text
    assert "KHAN" not in caplog.text


def test_a_seat_disappears_with_an_erased_person(staff: User, club: Organization) -> None:
    seat = _seat(staff)
    erase_user(seat.membership.user, requested_by=staff)

    assert decide_seats(staff, [seat.pk], approve=True) == 0
    assert not Membership.objects.filter(role="officer").exists()


@pytest.mark.parametrize("approve", [True, False])
def test_a_seat_waits_while_its_membership_moves_to_another_account(
    staff: User, club: Organization, monkeypatch: pytest.MonkeyPatch, approve: bool
) -> None:
    """A join can end between the first read and the lock, and then the old account is locked."""
    seat = _seat(staff)
    account = User.objects.create_user(display_name="Sara Khan")
    locked = QuerySet.select_for_update

    def move_first(rows: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
        if rows.model is Organization:
            Membership.objects.update(user=account)
        return locked(rows, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", move_first)

    assert decide_seats(staff, [seat.pk], approve=approve) == 0
    assert _decided(seat) == ("pending", "")
    assert Membership.objects.get().role == "member"


def test_only_campus_staff_decide(staff: User, club: Organization) -> None:
    seat = _seat(staff)
    officer = User.objects.create_user(email="officer@example.edu")
    Membership.objects.create(
        organization=club, user=officer, role="officer", state=Membership.State.ACTIVE
    )

    with pytest.raises(PermissionDenied):
        decide_seats(officer, [seat.pk], approve=True)
    assert _decided(seat) == ("pending", "")


@pytest.mark.django_db(transaction=True)
def test_an_approved_seat_tells_nobody(staff: User, club: Organization) -> None:
    """Neither the officer, who may use Engage already, nor other systems. Webhooks need commits."""
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    run(staff, "memberships", OFFICER, {**OFFICER, "person_source_id": "p-2"})
    User.objects.filter(provider_accounts__external_user_id="sub-2").update(
        unclaimed_since=None, email="tom@example.edu"
    )

    seats = list(ImportedSeat.objects.values_list("pk", flat=True))
    assert decide_seats(staff, seats, approve=True) == 2

    assert Membership.objects.filter(role="officer").count() == 2
    assert sent() == NOTHING


@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)
@pytest.mark.django_db(transaction=True)
def test_two_decisions_at_once_have_one_winner(
    staff: User, club: Organization, race: Callable[..., list[BaseException | None]]
) -> None:
    seat = _seat(staff)
    colleague = User.objects.create_user(email="other-staff@example.edu", is_staff=True)

    errors = race(
        lambda: decide_seats(staff, [seat.pk], approve=True),
        lambda: decide_seats(colleague, [seat.pk], approve=False),
    )

    assert errors == [None, None]
    outcome, _reason = _decided(seat)
    role = Membership.objects.get().role
    assert (outcome, role) in {("appointed", "officer"), ("declined", "member")}
    assert AuditEvent.objects.filter(action="import.seats_decided").count() == 1
    assert ProviderAccount.objects.count() == 2
