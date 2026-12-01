"""Club renewals: one window per term, the grace period, late renewal and course spaces."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.jobs import worker as worker_module
from engage.notifications.models import Notification, NotificationKind
from engage.organizations.models import (
    Membership,
    Organization,
    OrganizationRenewal,
    Term,
)
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
    lapse_clubs_without_renewal,
    open_renewal_window_if_due,
    reactivate_organization,
    renewal_grace_ends_on,
    renewal_status_for,
    review_club_renewal,
    submit_club_renewal,
    visible_organizations_for,
)

Status = OrganizationRenewal.Status


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff who decide renewals."""
    return User.objects.create_user(email="d2r-staff@example.edu", is_staff=True)


@pytest.fixture
def term(db: None) -> Term:
    """A term that started ten days ago and runs for another eighty."""
    today = timezone.localdate()
    return Term.objects.create(
        name="Autumn 2026",
        starts_on=today - timedelta(days=10),
        ends_on=today + timedelta(days=80),
    )


@pytest.fixture
def officer(staff: User) -> User:
    """A club officer, who gets renewal notices."""
    return User.objects.create_user(email="d2r-officer@example.edu", display_name="Olive Officer")


def _club(
    staff: User, officer: User, *, slug: str = "d2r-club", days_old: int = 30
) -> Organization:
    """Create a club that existed before the term began, with one officer."""
    club = create_organization(staff, slug=slug, name=slug.replace("-", " ").title())
    Organization.objects.filter(pk=club.pk).update(
        created_at=timezone.now() - timedelta(days=days_old)
    )
    create_membership_for_staff(staff, club, officer, role=Membership.Role.OFFICER)
    club.refresh_from_db()
    return club


def _grace_end(term: Term) -> date:
    """Return the last day of a term's grace period, after its window has opened.

    Args:
        term: The term whose window was opened by another object.

    Returns:
        The last day a club may renew and stay active.
    """
    term.refresh_from_db()
    ends_on = renewal_grace_ends_on(term)
    assert ends_on is not None
    return ends_on


def _renewal_notices(user: User) -> int:
    """Count the renewal notices a user has been sent."""
    return Notification.objects.filter(user=user, kind=NotificationKind.CLUB_RENEWAL).count()


@pytest.mark.django_db
def test_the_window_opens_once_and_tells_each_officer_once(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)

    opened = open_renewal_window_if_due()
    assert opened == term
    term.refresh_from_db()
    assert term.renewal_opened_at is not None
    assert _renewal_notices(officer) == 1
    notice = Notification.objects.get(user=officer, kind=NotificationKind.CLUB_RENEWAL)
    assert notice.title == f"Renew {club.name} for {term.name}"
    assert notice.url == f"/clubs/{club.slug}"

    assert open_renewal_window_if_due() is None
    assert _renewal_notices(officer) == 1
    assert AuditEvent.objects.filter(action="term.renewal_window_opened").count() == 1


@pytest.mark.django_db
def test_a_club_created_after_the_term_began_is_not_asked_to_renew_it(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer, slug="d2r-new", days_old=0)

    open_renewal_window_if_due()

    assert _renewal_notices(officer) == 0
    assert renewal_status_for(club).renewal is None


@pytest.mark.django_db
def test_a_term_that_is_not_current_does_not_open(staff: User, officer: User) -> None:
    _club(staff, officer)
    Term.objects.create(
        name="Future",
        starts_on=timezone.localdate() + timedelta(days=200),
        ends_on=timezone.localdate() + timedelta(days=300),
    )

    assert open_renewal_window_if_due() is None
    assert _renewal_notices(officer) == 0


@pytest.mark.django_db
def test_the_grace_period_runs_from_the_later_of_term_start_and_window_opening(
    term: Term, settings: Any
) -> None:
    settings.ENGAGE_CLUB_RENEWAL_GRACE_DAYS = 30
    term.renewal_opened_at = timezone.now()
    term.save()

    assert renewal_grace_ends_on(term) == timezone.localdate() + timedelta(days=30)


@pytest.mark.django_db
def test_a_club_that_does_not_renew_becomes_inactive_after_the_grace_period_once(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    deadline = _grace_end(term)

    assert lapse_clubs_without_renewal(today=deadline) == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE

    assert lapse_clubs_without_renewal(today=deadline + timedelta(days=1)) == 1
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE
    assert lapse_clubs_without_renewal(today=deadline + timedelta(days=2)) == 0
    assert AuditEvent.objects.filter(action="organization.inactivated").count() == 1
    assert Notification.objects.filter(
        user=officer, kind=NotificationKind.CLUB_RENEWAL, title=f"{club.name} is inactive"
    ).exists()


@pytest.mark.django_db
def test_an_inactive_club_is_hidden_from_the_directory_but_its_data_is_kept(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=1))

    assert not visible_organizations_for(AnonymousUser()).filter(pk=club.pk).exists()
    assert Membership.objects.filter(organization=club, user=officer).exists()


@pytest.mark.django_db
def test_a_submitted_renewal_keeps_a_club_active_past_the_grace_period(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    submit_club_renewal(officer, club, officers_confirmed=True)

    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=5))

    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_a_declined_renewal_does_not_keep_a_club_active(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    review_club_renewal(staff, renewal, decision="decline", comment="Officers have not changed.")

    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=5))

    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE


@pytest.mark.django_db
def test_course_spaces_are_never_made_inactive(staff: User, officer: User, term: Term) -> None:
    space = create_organization(
        staff, slug="d2r-space", name="Course space", kind=Organization.Kind.COURSE_SPACE
    )
    Organization.objects.filter(pk=space.pk).update(created_at=timezone.now() - timedelta(days=30))
    open_renewal_window_if_due()

    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=60))

    space.refresh_from_db()
    assert space.status == Organization.Status.ACTIVE
    assert _renewal_notices(officer) == 0


@pytest.mark.django_db
def test_a_late_renewal_for_an_inactive_club_makes_it_active_again(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=1))
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE

    renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    assert renewal.status == Status.SUBMITTED
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE

    approved = review_club_renewal(staff, renewal, decision="approve")
    club.refresh_from_db()
    assert approved.status == Status.APPROVED
    assert club.status == Organization.Status.ACTIVE
    assert AuditEvent.objects.filter(action="organization.reactivated").count() == 1
    assert Notification.objects.filter(
        user=officer, kind=NotificationKind.CLUB_RENEWAL, title=f"{club.name} is renewed"
    ).exists()


@pytest.mark.django_db
def test_renewal_needs_an_open_window_an_officer_and_a_confirmation(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    stranger = User.objects.create_user(email="d2r-stranger@example.edu")

    with pytest.raises(ValidationError, match="not open right now"):
        submit_club_renewal(officer, club, officers_confirmed=True)

    open_renewal_window_if_due()
    with pytest.raises(PermissionDenied):
        submit_club_renewal(stranger, club, officers_confirmed=True)
    with pytest.raises(ValidationError, match="officers are up to date"):
        submit_club_renewal(officer, club, officers_confirmed=False)


@pytest.mark.django_db
def test_a_renewal_can_be_submitted_once_and_a_declined_one_again_on_the_same_row(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    first = submit_club_renewal(officer, club, officers_confirmed=True)
    with pytest.raises(ValidationError, match="already renewed"):
        submit_club_renewal(officer, club, officers_confirmed=True)

    review_club_renewal(staff, first, decision="decline", comment="Fix the officer list.")
    again = submit_club_renewal(officer, club, officers_confirmed=True)

    assert again.pk == first.pk
    assert again.status == Status.SUBMITTED
    assert again.comment == ""
    assert OrganizationRenewal.objects.filter(organization=club, term=term).count() == 1


@pytest.mark.django_db
def test_only_staff_decide_renewals_and_a_decline_needs_a_reason(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    renewal = submit_club_renewal(officer, club, officers_confirmed=True)

    with pytest.raises(PermissionDenied):
        review_club_renewal(officer, renewal, decision="approve")
    with pytest.raises(ValidationError, match="Say why"):
        review_club_renewal(staff, renewal, decision="decline")
    with pytest.raises(ValidationError, match="Choose approve or decline"):
        review_club_renewal(staff, renewal, decision="later")


@pytest.mark.django_db
def test_a_decided_renewal_cannot_be_decided_again(staff: User, officer: User, term: Term) -> None:
    club = _club(staff, officer)
    open_renewal_window_if_due()
    renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    review_club_renewal(staff, renewal, decision="approve")

    with pytest.raises(ValidationError, match="Only a submitted renewal"):
        review_club_renewal(staff, renewal, decision="decline", comment="Too late.")


@pytest.mark.django_db
def test_the_worker_step_opens_the_window_and_lapses_clubs(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer)

    worker_module.recover_and_enqueue()

    term.refresh_from_db()
    assert term.renewal_opened_at is not None
    assert _renewal_notices(officer) == 1
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_terms_whose_window_never_opened_never_lapse_clubs(staff: User, officer: User) -> None:
    club = _club(staff, officer, days_old=500)
    Term.objects.create(
        name="Last year",
        starts_on=timezone.localdate() - timedelta(days=400),
        ends_on=timezone.localdate() - timedelta(days=300),
    )

    assert lapse_clubs_without_renewal(today=timezone.localdate() + timedelta(days=90)) == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


def _fall_then_spring(today: date) -> tuple[Term, Term]:
    """Return a past term whose window opened long ago, and the current term after it.

    Args:
        today: The campus-local day the two terms are measured from.

    Returns:
        The past term and the current term, each with its window already opened.
    """
    fall = Term.objects.create(
        name="Fall 2025", starts_on=today - timedelta(days=200), ends_on=today - timedelta(days=50)
    )
    spring = Term.objects.create(
        name="Spring 2026", starts_on=today - timedelta(days=40), ends_on=today + timedelta(days=60)
    )
    Term.objects.filter(pk=fall.pk).update(renewal_opened_at=timezone.now() - timedelta(days=200))
    Term.objects.filter(pk=spring.pk).update(renewal_opened_at=timezone.now() - timedelta(days=40))
    return fall, spring


@pytest.mark.django_db
def test_a_late_renewal_for_a_later_term_keeps_the_club_active_across_worker_passes(
    staff: User, officer: User
) -> None:
    today = timezone.localdate()
    _fall, spring = _fall_then_spring(today)
    club = _club(staff, officer, slug="d2r-late-later", days_old=400)

    assert lapse_clubs_without_renewal() == 1
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE

    renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    assert renewal.term == spring
    review_club_renewal(staff, renewal, decision="approve")
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE

    assert lapse_clubs_without_renewal() == 0
    assert lapse_clubs_without_renewal() == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE
    assert Notification.objects.filter(user=officer, title=f"{club.name} is inactive").count() == 1


@pytest.mark.django_db
def test_an_older_renewal_approved_after_a_later_lapse_does_not_ping_pong(
    staff: User, officer: User
) -> None:
    today = timezone.localdate()
    fall = Term.objects.create(
        name="Fall 2025", starts_on=today - timedelta(days=100), ends_on=today + timedelta(days=5)
    )
    Term.objects.filter(pk=fall.pk).update(renewal_opened_at=timezone.now() - timedelta(days=90))
    club = _club(staff, officer, slug="d2r-ping-pong", days_old=400)
    fall_renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    assert fall_renewal.term == fall

    # Fall ends with the Fall renewal still awaiting review. Spring opens and its grace ends.
    Term.objects.filter(pk=fall.pk).update(
        starts_on=today - timedelta(days=200), ends_on=today - timedelta(days=50)
    )
    spring = Term.objects.create(
        name="Spring 2026", starts_on=today - timedelta(days=40), ends_on=today + timedelta(days=60)
    )
    Term.objects.filter(pk=spring.pk).update(renewal_opened_at=timezone.now() - timedelta(days=40))
    assert lapse_clubs_without_renewal() == 1
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE
    inactive_notices = Notification.objects.filter(
        user=officer, title=f"{club.name} is inactive"
    ).count()
    assert inactive_notices == 1

    # Staff approve the Fall renewal. The club still owes Spring, so it stays inactive.
    review_club_renewal(staff, fall_renewal, decision="approve")
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE
    assert lapse_clubs_without_renewal() == 0
    assert lapse_clubs_without_renewal() == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE
    assert (
        Notification.objects.filter(user=officer, title=f"{club.name} is inactive").count()
        == inactive_notices
    )

    # A Spring renewal makes the club active, and the worker leaves it alone.
    spring_renewal = submit_club_renewal(officer, club, officers_confirmed=True)
    assert spring_renewal.term == spring
    review_club_renewal(staff, spring_renewal, decision="approve")
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE
    assert lapse_clubs_without_renewal() == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


def _lapsed_club(staff: User, officer: User, term: Term, slug: str) -> Organization:
    """Return a club that did not renew for a term whose grace period has ended."""
    club = _club(staff, officer, slug=slug)
    open_renewal_window_if_due()
    lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=1))
    club.refresh_from_db()
    assert club.status == Organization.Status.INACTIVE
    return club


@pytest.mark.django_db
def test_staff_can_seat_officers_and_members_in_an_inactive_club(
    staff: User, officer: User, term: Term
) -> None:
    club = _lapsed_club(staff, officer, term, "d2r-seat")
    newcomer = User.objects.create_user(email="d2r-newcomer@example.edu")
    membership = create_membership_for_staff(staff, club, newcomer)
    appointed = appoint_officer(staff, membership, title="President")
    assert appointed.role == Membership.Role.OFFICER

    seated = User.objects.create_user(email="d2r-seated@example.edu")
    row = create_membership_for_staff(staff, club, seated, role=Membership.Role.OFFICER)
    assert row.role == Membership.Role.OFFICER


@pytest.mark.django_db
def test_an_archived_club_still_refuses_new_officers_and_members_with_accurate_messages(
    staff: User, officer: User, term: Term
) -> None:
    club = _club(staff, officer, slug="d2r-archived")
    newcomer = User.objects.create_user(email="d2r-archived-new@example.edu")
    membership = create_membership_for_staff(staff, club, newcomer)
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)

    with pytest.raises(ValidationError, match="Archived organizations cannot appoint officers."):
        appoint_officer(staff, membership, title="President")
    with pytest.raises(ValidationError, match="Archived organizations cannot accept members."):
        create_membership_for_staff(
            staff, club, User.objects.create_user(email="d2r-archived-two@example.edu")
        )


@pytest.mark.django_db
def test_a_lapsed_club_whose_officer_term_ended_can_be_seated_and_renewed_again(
    staff: User, officer: User, term: Term
) -> None:
    """The dead end: no live officer, so no renewal. Staff seat a new officer, who renews."""
    club = _lapsed_club(staff, officer, term, "d2r-dead-end")
    Membership.objects.filter(organization=club, user=officer).update(
        ends_on=timezone.localdate() - timedelta(days=1)
    )
    newcomer = User.objects.create_user(email="d2r-heir@example.edu")
    appoint_officer(staff, create_membership_for_staff(staff, club, newcomer), title="Treasurer")

    renewal = submit_club_renewal(newcomer, club, officers_confirmed=True)
    review_club_renewal(staff, renewal, decision="approve")
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE
    assert lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=2)) == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_staff_reactivation_is_audited_and_no_worker_pass_undoes_it(
    staff: User, officer: User, term: Term
) -> None:
    club = _lapsed_club(staff, officer, term, "d2r-reactivate")
    with pytest.raises(PermissionDenied):
        reactivate_organization(officer, club)

    reactivated = reactivate_organization(staff, club)
    assert reactivated.status == Organization.Status.ACTIVE
    assert AuditEvent.objects.filter(action="organization.reactivated").count() == 1
    assert (
        Notification.objects.filter(
            user=officer, kind=NotificationKind.CLUB_RENEWAL, title=f"{club.name} is active again"
        ).count()
        == 1
    )
    renewal = OrganizationRenewal.objects.get(organization=club, term=term)
    assert renewal.status == Status.APPROVED
    assert renewal.reviewer == staff

    assert lapse_clubs_without_renewal(today=_grace_end(term) + timedelta(days=60)) == 0
    club.refresh_from_db()
    assert club.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_reactivation_refuses_active_and_archived_clubs(staff: User, officer: User) -> None:
    club = _club(staff, officer, slug="d2r-refuse")
    with pytest.raises(ValidationError, match="already active"):
        reactivate_organization(staff, club)

    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)
    club.refresh_from_db()
    with pytest.raises(ValidationError, match="Archived organizations cannot be reactivated."):
        reactivate_organization(staff, club)
    club.refresh_from_db()
    assert club.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_reactivating_a_club_with_no_officers_still_works(staff: User, term: Term) -> None:
    club = create_organization(staff, slug="d2r-empty", name="Empty Club")
    Organization.objects.filter(pk=club.pk).update(
        created_at=timezone.now() - timedelta(days=60), status=Organization.Status.INACTIVE
    )
    club.refresh_from_db()
    assert reactivate_organization(staff, club).status == Organization.Status.ACTIVE
