"""Service tests for event waitlists: queue order, offers, expiry, capacity and check-in."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    _promote_waitlist,
    cancel_event,
    cancel_registration,
    check_in_registration,
    check_in_with_pass,
    claim_offer,
    create_event,
    expire_waitlist_offers,
    pass_for_registration,
    publish_event,
    register_for_event,
    revealed_checkin_pin,
    self_check_in,
    update_event,
    viewer_waitlist_position,
    waitlist_position,
)
from engage.notifications.models import Notification, NotificationKind, NotificationPreference
from engage.notifications.services import (
    list_channel_preferences,
    set_channel_preference,
)
from engage.organizations.models import Membership, Organization

WAITLISTED = Registration.Status.WAITLISTED
OFFERED = Registration.Status.OFFERED
REGISTERED = Registration.Status.REGISTERED
CANCELLED = Registration.Status.CANCELLED


@pytest.fixture
def staff(db: Any) -> User:
    return User.objects.create_user(email="wl-staff@example.edu", is_staff=True)


@pytest.fixture
def organization(staff: User) -> Organization:
    return Organization.objects.create(slug="wl-club", name="Waitlist Club", created_by=staff)


def _publish(
    staff: User,
    organization: Organization,
    *,
    capacity: int = 1,
    waitlist_enabled: bool = True,
    mode: str = Event.WaitlistMode.AUTO,
    offer_hours: int = 24,
    starts_in: timedelta = timedelta(days=3),
) -> Event:
    start = timezone.now() + starts_in
    event = create_event(
        staff,
        organization,
        title="Robotics night",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        capacity=capacity,
        waitlist_enabled=waitlist_enabled,
        waitlist_mode=mode,
        offer_hours=offer_hours,
    )
    return publish_event(staff, event)


def _learners(count: int, prefix: str = "wl") -> list[User]:
    return [User.objects.create_user(email=f"{prefix}-{i}@example.edu") for i in range(count)]


def _status(event: Event, user: User) -> str:
    return Registration.objects.get(event=event, user=user).status


def _move_clock(monkeypatch: pytest.MonkeyPatch, when: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: when)


@pytest.mark.django_db
def test_full_event_without_waitlist_still_refuses(staff: User, organization: Organization) -> None:
    event = _publish(staff, organization, waitlist_enabled=False)
    first, second = _learners(2)
    register_for_event(event, first)
    with pytest.raises(ValidationError, match="This event is full."):
        register_for_event(event, second)
    assert not Registration.objects.filter(event=event, user=second).exists()


@pytest.mark.django_db
def test_full_event_with_waitlist_queues_in_arrival_order(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, *queue = _learners(4)
    register_for_event(event, seated)
    first = register_for_event(event, queue[0])
    second = register_for_event(event, queue[1])
    third = register_for_event(event, queue[2])

    assert (first.status, second.status, third.status) == (WAITLISTED,) * 3
    assert [waitlist_position(r) for r in (first, second, third)] == [1, 2, 3]
    assert first.offer_expires_at is None


@pytest.mark.django_db
def test_repeating_rsvp_keeps_the_place_in_the_queue(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, early, late = _learners(3)
    register_for_event(event, seated)
    register_for_event(event, early)
    register_for_event(event, late)

    again = register_for_event(event, early)

    assert again.status == WAITLISTED
    assert waitlist_position(again) == 1


@pytest.mark.django_db
def test_auto_mode_promotes_the_oldest_waitlisted_person_on_cancellation(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, older, newer = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, older)
    register_for_event(event, newer)

    cancel_registration(seated, seat)

    assert _status(event, older) == REGISTERED
    assert _status(event, newer) == WAITLISTED
    assert waitlist_position(Registration.objects.get(event=event, user=newer)) == 1


@pytest.mark.django_db
def test_promotion_notifies_once_per_transition(staff: User, organization: Organization) -> None:
    event = _publish(staff, organization)
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    cancel_registration(seated, seat)

    # Running promotion again, as a worker loop would, must not notify anybody twice.
    assert _promote_waitlist(Event.objects.get(pk=event.pk)) == 0
    assert (
        Notification.objects.filter(user=waiting, kind=NotificationKind.WAITLIST_PROMOTED).count()
        == 1
    )
    assert _status(event, waiting) == REGISTERED


@pytest.mark.django_db
def test_offer_mode_reserves_the_spot_until_claimed(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=6)
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    before = timezone.now()

    cancel_registration(seated, seat)

    offered = Registration.objects.get(event=event, user=waiting)
    assert offered.status == OFFERED
    assert offered.offer_expires_at is not None
    assert (
        before + timedelta(hours=6)
        <= offered.offer_expires_at
        <= (timezone.now() + timedelta(hours=6))
    )
    # The reserved seat is not free for a newcomer, who is queued behind the offer.
    newcomer = _learners(1, prefix="newcomer")[0]
    assert register_for_event(event, newcomer).status == WAITLISTED

    claimed = claim_offer(waiting, event)

    assert claimed.status == REGISTERED
    assert claimed.offer_expires_at is None


@pytest.mark.django_db
def test_offer_expiry_is_clamped_to_the_event_start(
    staff: User, organization: Organization
) -> None:
    event = _publish(
        staff,
        organization,
        mode=Event.WaitlistMode.OFFER,
        offer_hours=168,
        starts_in=timedelta(hours=2),
    )
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)

    cancel_registration(seated, seat)

    assert Registration.objects.get(event=event, user=waiting).offer_expires_at == event.starts_at


@pytest.mark.django_db
def test_claim_after_expiry_is_refused_and_the_offer_is_released(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=1)
    seated, waiting, next_in_line = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    register_for_event(event, next_in_line)
    cancel_registration(seated, seat)
    offer = Registration.objects.get(event=event, user=waiting)

    _move_clock(monkeypatch, offer.offer_expires_at + timedelta(seconds=1))
    with pytest.raises(ValidationError, match="expired"):
        claim_offer(waiting, event)

    assert expire_waitlist_offers() == 1
    assert _status(event, waiting) == CANCELLED
    assert _status(event, next_in_line) == OFFERED


@pytest.mark.django_db
def test_offer_expiry_is_idempotent_and_notifies_the_next_person_once(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=1)
    seated, first, second = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, first)
    register_for_event(event, second)
    cancel_registration(seated, seat)
    expiry = Registration.objects.get(event=event, user=first).offer_expires_at
    assert expiry is not None

    later = expiry + timedelta(minutes=1)
    assert expire_waitlist_offers(now=later) == 1
    # The offer to the second person runs from `later`, so nothing else is due yet.
    assert expire_waitlist_offers(now=later) == 0
    assert _status(event, second) == OFFERED

    assert expire_waitlist_offers(now=later + timedelta(hours=5)) == 1
    assert expire_waitlist_offers(now=later + timedelta(hours=5)) == 0

    assert _status(event, first) == CANCELLED
    assert _status(event, second) == CANCELLED
    assert (
        Notification.objects.filter(user=second, kind=NotificationKind.WAITLIST_OFFER).count() == 1
    )
    assert (
        Notification.objects.filter(user=first, kind=NotificationKind.WAITLIST_OFFER).count() == 1
    )


@pytest.mark.django_db
def test_worker_step_expires_offers(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engage.jobs import worker

    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=1)
    seated, waiting, next_in_line = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    register_for_event(event, next_in_line)
    cancel_registration(seated, seat)
    expiry = Registration.objects.get(event=event, user=waiting).offer_expires_at
    assert expiry is not None
    _move_clock(monkeypatch, expiry + timedelta(seconds=5))

    worker.recover_and_enqueue()

    assert _status(event, waiting) == CANCELLED
    assert _status(event, next_in_line) == OFFERED


@pytest.mark.django_db
def test_one_failing_event_does_not_stop_other_offers_from_expiring(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engage.events import services

    broken = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=1)
    healthy = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=1)
    broken_seat_holder, broken_waiting = _learners(2, prefix="broken")
    healthy_seat_holder, healthy_waiting, healthy_next = _learners(3, prefix="healthy")
    broken_seat = register_for_event(broken, broken_seat_holder)
    register_for_event(broken, broken_waiting)
    healthy_seat = register_for_event(healthy, healthy_seat_holder)
    register_for_event(healthy, healthy_waiting)
    register_for_event(healthy, healthy_next)
    cancel_registration(broken_seat_holder, broken_seat)
    cancel_registration(healthy_seat_holder, healthy_seat)
    expiry = Registration.objects.get(event=healthy, user=healthy_waiting).offer_expires_at
    assert expiry is not None
    _move_clock(monkeypatch, expiry + timedelta(seconds=5))
    real_promote = services._promote_waitlist

    def fail_for_broken(event: Event, *, now: datetime | None = None) -> int:
        if event.pk == broken.pk:
            raise RuntimeError("simulated failure")
        return real_promote(event, now=now)

    monkeypatch.setattr(services, "_promote_waitlist", fail_for_broken)

    expired = expire_waitlist_offers()

    assert expired == 1
    assert _status(healthy, healthy_waiting) == CANCELLED
    assert _status(healthy, healthy_next) == OFFERED
    # The failing event keeps its expired offer and is retried on the next pass.
    assert _status(broken, broken_waiting) == OFFERED


@pytest.mark.django_db
def test_claim_without_offer_is_refused(staff: User, organization: Organization) -> None:
    event = _publish(staff, organization)
    seated, waiting = _learners(2)
    register_for_event(event, seated)
    register_for_event(event, waiting)
    with pytest.raises(ValidationError, match="no spot"):
        claim_offer(waiting, event)


@pytest.mark.django_db
def test_capacity_increase_promotes_the_queue_in_order(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=1)
    seated, one, two, three = _learners(4)
    register_for_event(event, seated)
    for learner in (one, two, three):
        register_for_event(event, learner)

    update_event(staff, event, capacity=3)

    assert _status(event, one) == REGISTERED
    assert _status(event, two) == REGISTERED
    assert _status(event, three) == WAITLISTED


@pytest.mark.django_db
def test_removing_the_capacity_limit_promotes_everyone(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=1)
    seated, *queue = _learners(3)
    register_for_event(event, seated)
    for learner in queue:
        register_for_event(event, learner)

    update_event(staff, event, capacity=None)

    assert [_status(event, learner) for learner in queue] == [REGISTERED, REGISTERED]


@pytest.mark.django_db
def test_capacity_decrease_never_demotes_registered_people(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=2)
    seated, other, waiting = _learners(3)
    register_for_event(event, seated)
    register_for_event(event, other)
    register_for_event(event, waiting)

    with pytest.raises(ValidationError):
        update_event(staff, event, capacity=1)

    assert _status(event, seated) == REGISTERED
    assert _status(event, other) == REGISTERED
    assert _status(event, waiting) == WAITLISTED


@pytest.mark.django_db
def test_newcomer_cannot_jump_a_waiting_person_when_a_seat_was_freed(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=1)
    seated, waiting, newcomer = _learners(3)
    register_for_event(event, seated)
    register_for_event(event, waiting)
    # Simulate a seat freed without promotion, such as an administrator edit.
    Registration.objects.filter(event=event, user=seated).update(status=CANCELLED)

    register_for_event(event, newcomer)

    assert _status(event, waiting) == REGISTERED
    assert _status(event, newcomer) == WAITLISTED


@pytest.mark.django_db
def test_leaving_the_waitlist_frees_no_seat_and_sends_no_email(
    staff: User, organization: Organization
) -> None:
    from engage.notifications.models import OutboundEmail

    event = _publish(staff, organization)
    seated, leaving, behind = _learners(3)
    register_for_event(event, seated)
    queued = register_for_event(event, leaving)
    register_for_event(event, behind)
    before = OutboundEmail.objects.filter(user=leaving).count()

    cancel_registration(leaving, queued)

    assert _status(event, seated) == REGISTERED
    assert _status(event, behind) == WAITLISTED
    assert waitlist_position(Registration.objects.get(event=event, user=behind)) == 1
    assert OutboundEmail.objects.filter(user=leaving).count() == before


@pytest.mark.django_db
def test_cancelling_the_event_cancels_waiting_rows_too(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER, offer_hours=2)
    seated, offered, waiting = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, offered)
    register_for_event(event, waiting)
    cancel_registration(seated, seat)
    assert _status(event, offered) == OFFERED

    cancel_event(staff, event)

    assert _status(event, offered) == CANCELLED
    assert _status(event, waiting) == CANCELLED
    assert _status(event, seated) == CANCELLED
    assert (
        Notification.objects.filter(user=waiting, kind=NotificationKind.EVENT_CANCELLED).count()
        == 1
    )


@pytest.mark.django_db
def test_self_check_in_refuses_waiting_rows_on_a_capped_event(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _publish(staff, organization, starts_in=timedelta(hours=1))
    seated, waiting = _learners(2)
    register_for_event(event, seated)
    register_for_event(event, waiting)
    _move_clock(monkeypatch, event.starts_at)
    with pytest.raises(ValidationError):
        self_check_in(waiting, event, revealed_checkin_pin(event))
    assert not Attendance.objects.filter(registration__user=waiting).exists()


@pytest.mark.django_db
def test_manager_check_in_seats_a_waiting_person_when_a_seat_is_free_and_audits(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    queued = register_for_event(event, waiting)
    # Promotion normally fills a freed seat at once. Simulate a seat freed without promotion, such
    # as an administrator edit, so the manager's check-in is the only way in.
    Registration.objects.filter(pk=seat.pk).update(status=CANCELLED)

    attendance = check_in_registration(staff, queued)

    assert attendance.checked_in_at is not None
    assert _status(event, waiting) == REGISTERED
    assert AuditEvent.objects.filter(action="registration.promoted").exists()


@pytest.mark.django_db
def test_manager_check_in_refuses_to_overbook_a_full_event(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, waiting = _learners(2)
    register_for_event(event, seated)
    queued = register_for_event(event, waiting)

    with pytest.raises(ValidationError, match="full"):
        check_in_registration(staff, queued)

    assert _status(event, waiting) == WAITLISTED


@pytest.mark.django_db
def test_waiting_people_are_still_seated_after_the_event_has_started(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _publish(staff, organization, starts_in=timedelta(hours=1))
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    _move_clock(monkeypatch, event.starts_at + timedelta(minutes=10))

    cancel_registration(seated, seat)

    assert _status(event, waiting) == REGISTERED


@pytest.mark.django_db
def test_joining_the_waitlist_after_the_event_has_ended_is_refused(
    staff: User, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _publish(staff, organization, starts_in=timedelta(hours=1))
    seated, latecomer = _learners(2)
    register_for_event(event, seated)
    _move_clock(monkeypatch, event.ends_at + timedelta(minutes=1))

    with pytest.raises(ValidationError, match="ended"):
        register_for_event(event, latecomer)
    assert not Registration.objects.filter(event=event, user=latecomer).exists()


@pytest.mark.django_db
def test_stale_pass_from_an_earlier_registration_cannot_promote_a_waiting_row(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    learner, other = _learners(2)
    first = register_for_event(event, learner)
    token = pass_for_registration(learner, event).token
    cancel_registration(learner, first)
    register_for_event(event, other)
    register_for_event(event, learner)
    assert _status(event, learner) == WAITLISTED

    with pytest.raises(ValidationError):
        check_in_with_pass(staff, event, token)

    assert _status(event, learner) == WAITLISTED


@pytest.mark.django_db
def test_waiting_member_who_lost_access_is_skipped_but_keeps_their_place(
    staff: User, organization: Organization
) -> None:
    start = timezone.now() + timedelta(days=3)
    event = publish_event(
        staff,
        create_event(
            staff,
            organization,
            title="Members-only supper",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
            audience=Event.Audience.MEMBER,
            capacity=1,
            waitlist_enabled=True,
        ),
    )
    seated, lapsed, still_member = _learners(3, prefix="member")
    for member in (seated, lapsed, still_member):
        Membership.objects.create(
            organization=organization, user=member, state=Membership.State.ACTIVE
        )
    seat = register_for_event(event, seated)
    register_for_event(event, lapsed)
    register_for_event(event, still_member)
    Membership.objects.filter(user=lapsed, organization=organization).update(
        state=Membership.State.LEFT
    )

    cancel_registration(seated, seat)

    assert _status(event, lapsed) == WAITLISTED
    assert waitlist_position(Registration.objects.get(event=event, user=lapsed)) == 1
    assert _status(event, still_member) == REGISTERED


@pytest.mark.django_db
def test_offer_holder_who_gives_up_passes_the_spot_to_the_next_person(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER)
    seated, first, second = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, first)
    register_for_event(event, second)
    cancel_registration(seated, seat)
    assert _status(event, first) == OFFERED

    cancel_registration(first, Registration.objects.get(event=event, user=first))

    assert _status(event, first) == CANCELLED
    assert _status(event, second) == OFFERED


@pytest.mark.django_db
def test_erasing_an_offer_holder_passes_the_spot_to_the_next_person(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER)
    seated, first, second = _learners(3)
    seat = register_for_event(event, seated)
    register_for_event(event, first)
    register_for_event(event, second)
    cancel_registration(seated, seat)

    erase_user(first, requested_by=staff, reason="test")

    assert _status(event, second) == OFFERED


@pytest.mark.django_db
def test_manager_check_in_of_an_offer_holder_seats_them_and_checks_them_in(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, mode=Event.WaitlistMode.OFFER)
    seated, offered = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, offered)
    cancel_registration(seated, seat)
    offer = Registration.objects.get(event=event, user=offered)

    attendance = check_in_registration(staff, offer)

    assert attendance.checked_in_at is not None
    assert _status(event, offered) == REGISTERED


@pytest.mark.django_db
def test_removing_the_limit_seats_the_queue_directly_even_in_offer_mode(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=1, mode=Event.WaitlistMode.OFFER)
    seated, waiting = _learners(2)
    register_for_event(event, seated)
    register_for_event(event, waiting)

    update_event(staff, event, capacity=None)

    assert _status(event, waiting) == REGISTERED


@pytest.mark.django_db
def test_removing_the_limit_also_seats_someone_holding_an_offer(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=1, mode=Event.WaitlistMode.OFFER)
    seated, offered = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, offered)
    cancel_registration(seated, seat)
    assert _status(event, offered) == OFFERED

    update_event(staff, event, capacity=None)

    assert _status(event, offered) == REGISTERED
    assert Registration.objects.get(event=event, user=offered).offer_expires_at is None


@pytest.mark.django_db
def test_moving_the_start_earlier_clamps_open_offers_to_the_new_start(
    staff: User, organization: Organization
) -> None:
    event = _publish(
        staff,
        organization,
        capacity=1,
        mode=Event.WaitlistMode.OFFER,
        offer_hours=24,
        starts_in=timedelta(days=3),
    )
    seated, waiting = _learners(2)
    seat = register_for_event(event, seated)
    register_for_event(event, waiting)
    cancel_registration(seated, seat)
    new_start = timezone.now() + timedelta(hours=2)

    update_event(
        staff, event, starts_at=new_start, ends_at=new_start + timedelta(hours=1)
    )

    offer = Registration.objects.get(event=event, user=waiting)
    assert offer.status == OFFERED
    assert offer.offer_expires_at == new_start


@pytest.mark.django_db
def test_claim_refused_once_a_capacity_cut_leaves_no_seat(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization, capacity=2, mode=Event.WaitlistMode.OFFER)
    kept, leaving, waiting = _learners(3)
    register_for_event(event, kept)
    seat = register_for_event(event, leaving)
    register_for_event(event, waiting)
    cancel_registration(leaving, seat)
    assert _status(event, waiting) == OFFERED

    update_event(staff, event, capacity=1)

    with pytest.raises(ValidationError, match="no longer available"):
        claim_offer(waiting, event)
    assert _status(event, waiting) == OFFERED


@pytest.mark.django_db
def test_erasing_a_seated_person_seats_the_next_waiting_person(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, waiting = _learners(2)
    register_for_event(event, seated)
    register_for_event(event, waiting)

    erase_user(seated, requested_by=staff, reason="test")

    assert _status(event, waiting) == REGISTERED
    assert not Registration.objects.filter(event=event, status__in=(WAITLISTED, OFFERED)).exists()


@pytest.mark.django_db
def test_erasing_a_waiting_person_removes_their_place(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, waiting, behind = _learners(3)
    register_for_event(event, seated)
    register_for_event(event, waiting)
    register_for_event(event, behind)

    erase_user(waiting, requested_by=staff, reason="test")

    assert Registration.objects.get(event=event, user=waiting).status == CANCELLED
    assert _status(event, behind) == WAITLISTED
    assert waitlist_position(Registration.objects.get(event=event, user=behind)) == 1


@pytest.mark.django_db
def test_viewer_waitlist_position_is_visible_only_to_the_waiting_person(
    staff: User, organization: Organization
) -> None:
    event = _publish(staff, organization)
    seated, waiting, other = _learners(3)
    register_for_event(event, seated)
    register_for_event(event, waiting)

    assert viewer_waitlist_position(event, waiting) == 1
    assert viewer_waitlist_position(event, other) is None
    assert viewer_waitlist_position(event, seated) is None


@pytest.mark.django_db
def test_waitlist_kinds_are_transactional_and_listed_with_labels(
    staff: User, organization: Organization
) -> None:
    learner = _learners(1)[0]
    rows = {row["kind"]: row for row in list_channel_preferences(learner)}

    for kind in (NotificationKind.WAITLIST_PROMOTED, NotificationKind.WAITLIST_OFFER):
        assert rows[kind]["transactional"] is True
        assert rows[kind]["title"]
        with pytest.raises(ValidationError):
            set_channel_preference(learner, kind, email=False)
        assert set_channel_preference(learner, kind, in_app=False).email is True
    assert NotificationPreference.objects.filter(user=learner).count() == 2


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_cancel_rsvp_and_capacity_change_keep_the_queue_consistent(
    staff: User, organization: Organization, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    event = _publish(staff, organization, capacity=2)
    seated = _learners(2, prefix="pg-seated")
    queued = _learners(2, prefix="pg-queued")
    newcomer = _learners(1, prefix="pg-newcomer")[0]
    seats = [register_for_event(event, learner) for learner in seated]
    for learner in queued:
        register_for_event(event, learner)

    def cancel(learner: User, registration: Registration) -> None:
        close_old_connections()
        cancel_registration(learner, registration)

    def rsvp(learner: User) -> None:
        close_old_connections()
        register_for_event(Event.objects.get(pk=event.pk), learner)

    def grow() -> None:
        close_old_connections()
        update_event(staff, Event.objects.get(pk=event.pk), capacity=3)

    outcomes = race(
        partial(cancel, seated[0], seats[0]),
        partial(rsvp, newcomer),
        grow,
    )
    assert all(outcome is None or isinstance(outcome, ValidationError) for outcome in outcomes), (
        outcomes
    )

    event.refresh_from_db()
    registered = Registration.objects.filter(event=event, status=REGISTERED).count()
    waiting = Registration.objects.filter(event=event, status=WAITLISTED).count()
    assert registered <= event.capacity
    # A waiting person never sits behind a free seat once every operation has finished.
    assert not (waiting and registered < event.capacity)
    # Five rows were made and one was cancelled, so none may have been lost in the race.
    assert registered + waiting == 4
