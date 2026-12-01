"""Club applications: the state machine, duplicate names, founders, staff-only mode and approval."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.organizations.models import (
    ApplicationFounder,
    Membership,
    Organization,
    OrganizationApplication,
    Term,
)
from engage.organizations.services import (
    add_application_founder,
    confirm_application_founder,
    create_club_application,
    create_organization,
    current_term,
    review_club_application,
    submit_club_application,
    update_club_application,
)

Status = OrganizationApplication.Status


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff who review applications."""
    return User.objects.create_user(email="d2-staff@example.edu", is_staff=True)


@pytest.fixture
def submitter(db: None) -> User:
    """The student who starts the club application."""
    return User.objects.create_user(email="d2-submitter@example.edu", display_name="Sam Submitter")


@pytest.fixture
def founders(db: None) -> list[User]:
    """Two more students who become founders, three confirmed with the submitter."""
    return [
        User.objects.create_user(email=f"d2-founder{i}@example.edu", display_name=f"Founder {i}")
        for i in range(2)
    ]


def _draft(submitter: User, name: str = "Chess Society", slug: str = "chess-society") -> Any:
    """Start a draft with a purpose, as a student would."""
    return create_club_application(
        submitter,
        name=name,
        slug=slug,
        purpose="Weekly games and a termly open tournament.",
        category=Organization.Category.SOCIAL_COMMUNITY,
    )


def _ready(submitter: User, founders: list[User], **kwargs: Any) -> OrganizationApplication:
    """Make a draft with two founders who have both confirmed, ready to submit."""
    application = _draft(submitter, **kwargs)
    for founder in founders:
        add_application_founder(submitter, application, email=founder.email or "")
        confirm_application_founder(founder, application)
    return application


@pytest.mark.django_db
def test_a_new_draft_has_its_submitter_as_a_confirmed_founder(submitter: User) -> None:
    application = _draft(submitter)

    assert application.status == Status.DRAFT
    assert application.submitted_by == submitter
    founder = ApplicationFounder.objects.get(application=application, user=submitter)
    assert founder.confirmed_at is not None
    assert AuditEvent.objects.filter(action="club_application.created").count() == 1


@pytest.mark.django_db
def test_submit_needs_a_purpose_and_enough_confirmed_founders(
    submitter: User, founders: list[User]
) -> None:
    application = create_club_application(submitter, name="Film Club", slug="film-club")
    with pytest.raises(ValidationError, match="Describe what the club does"):
        submit_club_application(submitter, application)

    application.purpose = "Watch and discuss films."
    application.save()
    with pytest.raises(ValidationError, match="at least 3 confirmed founders"):
        submit_club_application(submitter, application)

    add_application_founder(submitter, application, email=founders[0].email or "")
    add_application_founder(submitter, application, email=founders[1].email or "")
    # Unconfirmed founders do not count, so only the submitter is counted here.
    with pytest.raises(ValidationError, match="1 confirmed so far"):
        submit_club_application(submitter, application)
    confirm_application_founder(founders[0], application)
    with pytest.raises(ValidationError, match="2 confirmed so far"):
        submit_club_application(submitter, application)

    confirm_application_founder(founders[1], application)
    submitted = submit_club_application(submitter, application)
    assert submitted.status == Status.SUBMITTED
    assert submitted.submitted_at is not None


@pytest.mark.django_db
def test_the_founder_minimum_comes_from_the_setting(
    settings: Any, submitter: User, founders: list[User]
) -> None:
    settings.ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS = 2
    application = create_club_application(submitter, name="Rowing", slug="rowing")
    application.purpose = "Rowing on the river."
    application.save()
    add_application_founder(submitter, application, email=founders[0].email or "")
    confirm_application_founder(founders[0], application)

    assert submit_club_application(submitter, application).status == Status.SUBMITTED


@pytest.mark.django_db
def test_a_submitted_application_cannot_be_submitted_or_edited_again(
    submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    with pytest.raises(ValidationError, match="Only a draft or an application"):
        submit_club_application(submitter, application)
    with pytest.raises(ValidationError, match="can no longer be edited"):
        update_club_application(submitter, application, purpose="Something else")


@pytest.mark.django_db
def test_only_the_submitter_can_edit_or_submit_a_draft(
    submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)

    with pytest.raises(PermissionDenied):
        update_club_application(founders[0], application, purpose="Not mine")
    with pytest.raises(PermissionDenied):
        submit_club_application(founders[0], application)


@pytest.mark.django_db
def test_founders_can_only_be_added_to_a_draft(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    newcomer = User.objects.create_user(email="d2-late@example.edu")
    with pytest.raises(ValidationError, match="Founders can only be added"):
        add_application_founder(submitter, application, email=newcomer.email or "")


@pytest.mark.django_db
def test_changes_requested_application_can_be_edited_and_resubmitted(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    sent_back = review_club_application(
        staff, application, decision="request_changes", comment="Name the advisor."
    )
    assert sent_back.status == Status.CHANGES_REQUESTED
    assert sent_back.review_comment == "Name the advisor."

    update_club_application(submitter, sent_back, advisor_name="Dr Ada Lovelace")
    resubmitted = submit_club_application(submitter, sent_back)
    assert resubmitted.status == Status.SUBMITTED
    assert resubmitted.review_comment == ""


@pytest.mark.django_db
def test_declined_application_is_final(staff: User, submitter: User, founders: list[User]) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    declined = review_club_application(
        staff, application, decision="decline", comment="Too close to an existing club."
    )
    assert declined.status == Status.DECLINED
    assert declined.reviewer == staff
    with pytest.raises(ValidationError, match="Only a submitted application"):
        review_club_application(staff, declined, decision="approve")
    with pytest.raises(ValidationError, match="can no longer be edited"):
        update_club_application(submitter, declined, purpose="Try again")
    with pytest.raises(ValidationError, match="Only a draft or an application"):
        submit_club_application(submitter, declined)


@pytest.mark.django_db
def test_review_of_a_draft_is_refused(staff: User, submitter: User) -> None:
    application = _draft(submitter)

    with pytest.raises(ValidationError, match="Only a submitted application"):
        review_club_application(staff, application, decision="approve")


@pytest.mark.django_db
def test_changes_and_declines_need_a_comment(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    with pytest.raises(ValidationError, match="Say what the club needs"):
        review_club_application(staff, application, decision="request_changes", comment="  ")
    with pytest.raises(ValidationError, match="Say what the club needs"):
        review_club_application(staff, application, decision="decline")
    assert OrganizationApplication.objects.get(pk=application.pk).status == Status.SUBMITTED


@pytest.mark.django_db
def test_unknown_decision_is_refused(staff: User, submitter: User, founders: list[User]) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    with pytest.raises(ValidationError, match="Choose approve"):
        review_club_application(staff, application, decision="maybe")


@pytest.mark.django_db
def test_only_staff_can_review(submitter: User, founders: list[User]) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    with pytest.raises(PermissionDenied):
        review_club_application(submitter, application, decision="approve")
    with pytest.raises(PermissionDenied):
        review_club_application(founders[0], application, decision="decline", comment="No")


@pytest.mark.django_db
def test_duplicate_club_names_and_slugs_are_refused_ignoring_case(
    staff: User, submitter: User
) -> None:
    create_organization(staff, slug="jazz-band", name="Jazz Band")

    with pytest.raises(ValidationError, match="already exists"):
        create_club_application(submitter, name="JAZZ BAND", slug="jazz-collective")
    with pytest.raises(ValidationError, match="already exists"):
        create_club_application(submitter, name="Jazz Collective", slug="Jazz-Band")


@pytest.mark.django_db
def test_an_open_application_reserves_its_name_but_a_declined_one_does_not(
    staff: User, submitter: User, founders: list[User]
) -> None:
    first = _draft(submitter, name="Debate", slug="debate")
    other = User.objects.create_user(email="d2-other@example.edu")

    with pytest.raises(ValidationError, match="already exists"):
        create_club_application(other, name="debate", slug="debate-two")

    first.purpose = "Debate things."
    first.save()
    for founder in founders:
        add_application_founder(submitter, first, email=founder.email or "")
        confirm_application_founder(founder, first)
    submit_club_application(submitter, first)
    review_club_application(staff, first, decision="decline", comment="Not now.")

    again = create_club_application(other, name="Debate", slug="debate")
    assert again.status == Status.DRAFT


@pytest.mark.django_db
def test_renaming_into_a_taken_name_is_refused_but_keeping_it_is_fine(submitter: User) -> None:
    _draft(submitter, name="Garden", slug="garden")
    mine = _draft(submitter, name="Gardening", slug="gardening")

    update_club_application(submitter, mine, purpose="Gardens and seeds.")
    with pytest.raises(ValidationError, match="already exists"):
        update_club_application(submitter, mine, name="garden", slug="garden-two")


@pytest.mark.django_db
def test_adding_a_founder_needs_an_existing_account_and_notifies_them(
    submitter: User, founders: list[User]
) -> None:
    application = _draft(submitter)

    with pytest.raises(ValidationError, match="No account uses that email"):
        add_application_founder(submitter, application, email="nobody@example.edu")
    with pytest.raises(ValidationError, match="already a founder"):
        add_application_founder(submitter, application, email=submitter.email or "")

    add_application_founder(submitter, application, email=founders[0].email.upper())
    with pytest.raises(ValidationError, match="already a founder"):
        add_application_founder(submitter, application, email=founders[0].email or "")

    notice = Notification.objects.get(user=founders[0], kind=NotificationKind.CLUB_APPLICATION)
    assert notice.url == f"/club-applications/{application.pk}"
    assert "Confirm you're a founder" in notice.title


@pytest.mark.django_db
def test_a_closed_account_cannot_be_added_as_a_founder(
    submitter: User, founders: list[User]
) -> None:
    application = _draft(submitter)
    User.objects.filter(pk=founders[0].pk).update(is_active=False)

    with pytest.raises(ValidationError, match="No account uses that email"):
        add_application_founder(submitter, application, email=founders[0].email or "")


@pytest.mark.django_db
def test_only_a_founder_confirms_and_confirming_twice_changes_nothing(
    submitter: User, founders: list[User]
) -> None:
    application = _draft(submitter)
    add_application_founder(submitter, application, email=founders[0].email or "")

    with pytest.raises(PermissionDenied):
        confirm_application_founder(founders[1], application)

    first = confirm_application_founder(founders[0], application)
    second = confirm_application_founder(founders[0], application)
    assert first.confirmed_at == second.confirmed_at


@pytest.mark.django_db
def test_confirmation_closes_once_the_application_is_submitted(
    submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    latecomer = User.objects.create_user(email="d2-latecomer@example.edu")
    add_application_founder(submitter, application, email=latecomer.email or "")
    submit_club_application(submitter, application)

    with pytest.raises(ValidationError, match="no longer open for founder confirmation"):
        confirm_application_founder(latecomer, application)


@pytest.mark.django_db
def test_staff_only_setting_refuses_students_and_lets_staff_apply(
    settings: Any, staff: User, submitter: User
) -> None:
    settings.ENGAGE_CLUB_APPLICATIONS = "staff_only"

    with pytest.raises(PermissionDenied, match="Only campus staff"):
        create_club_application(submitter, name="Nope", slug="nope")
    application = create_club_application(staff, name="Staff Club", slug="staff-club")
    assert application.status == Status.DRAFT


@pytest.mark.django_db
def test_approval_creates_the_club_the_submitter_as_officer_and_founders_as_members(
    staff: User, submitter: User, founders: list[User]
) -> None:
    term = Term.objects.create(
        name="Spring 2027",
        starts_on=timezone.localdate() - timedelta(days=5),
        ends_on=timezone.localdate() + timedelta(days=60),
    )
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    approved = review_club_application(staff, application, decision="approve")

    assert approved.status == Status.APPROVED
    club = approved.created_organization
    assert club is not None
    assert club.status == Organization.Status.ACTIVE
    assert (club.name, club.slug, club.category) == (
        "Chess Society",
        "chess-society",
        Organization.Category.SOCIAL_COMMUNITY,
    )
    assert club.description == "Weekly games and a termly open tournament."
    officer = Membership.objects.get(organization=club, user=submitter)
    assert officer.role == Membership.Role.OFFICER
    assert officer.state == Membership.State.ACTIVE
    assert officer.term == term
    for founder in founders:
        member = Membership.objects.get(organization=club, user=founder)
        assert member.role == Membership.Role.MEMBER
        assert member.state == Membership.State.ACTIVE
    assert Membership.objects.filter(organization=club).count() == 3
    assert current_term() == term
    assert Notification.objects.filter(
        user=submitter, kind=NotificationKind.CLUB_APPLICATION, organization=club
    ).exists()


@pytest.mark.django_db
def test_approval_does_not_seat_an_unconfirmed_founder_or_run_twice(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    newcomer = User.objects.create_user(email="d2-unconfirmed@example.edu")
    add_application_founder(submitter, application, email=newcomer.email or "")
    submit_club_application(submitter, application)

    approved = review_club_application(staff, application, decision="approve")
    assert approved.created_organization is not None
    club = approved.created_organization
    assert not Membership.objects.filter(organization=club, user=newcomer).exists()

    with pytest.raises(ValidationError, match="Only a submitted application"):
        review_club_application(staff, approved, decision="approve")
    assert Organization.objects.filter(slug="chess-society").count() == 1
    assert AuditEvent.objects.filter(action="club_application.approved").count() == 1


@pytest.mark.django_db
def test_approval_is_refused_when_a_club_now_has_the_name(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)
    # A club takes the name after the application was submitted, so approval must refuse.
    create_organization(staff, slug="chess-society-two", name="Chess Society")

    with pytest.raises(ValidationError, match="already exists"):
        review_club_application(staff, application, decision="approve")
    assert OrganizationApplication.objects.get(pk=application.pk).status == Status.SUBMITTED


@pytest.mark.django_db
def test_approval_is_refused_when_the_submitter_has_closed_their_account(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)
    User.objects.filter(pk=submitter.pk).update(is_active=False)

    with pytest.raises(ValidationError, match="closed their account"):
        review_club_application(staff, application, decision="approve")


@pytest.mark.django_db
def test_every_decision_is_audited_once(staff: User, submitter: User, founders: list[User]) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)
    review_club_application(staff, application, decision="request_changes", comment="More detail.")

    actions = list(
        AuditEvent.objects.filter(action__startswith="club_application.").values_list(
            "action", flat=True
        )
    )
    assert actions.count("club_application.reviewed") == 1
    assert "club_application.submitted" in actions
    assert "club_application.founder_added" in actions


@pytest.mark.django_db
def test_without_a_term_the_officer_seat_has_no_end_date(
    staff: User, submitter: User, founders: list[User]
) -> None:
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)

    approved = review_club_application(staff, application, decision="approve")
    officer = Membership.objects.get(organization=approved.created_organization, user=submitter)
    assert officer.term is None
    assert officer.ends_on is None
    assert officer.starts_on is not None


@pytest.mark.django_db(transaction=True)
def test_postgres_two_staff_approving_at_once_create_one_club(
    race: Any, staff: User, submitter: User, founders: list[User]
) -> None:
    """Two staff approve the same submitted application at once. One club is made."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)
    second_staff = User.objects.create_user(email="d2-staff-two@example.edu", is_staff=True)

    outcomes = race(
        lambda: review_club_application(staff, application, decision="approve"),
        lambda: review_club_application(second_staff, application, decision="approve"),
    )

    failures = [outcome for outcome in outcomes if outcome is not None]
    assert len(failures) == 1
    assert isinstance(failures[0], ValidationError)
    club = Organization.objects.get(slug="chess-society")
    assert (
        Membership.objects.filter(
            organization=club, role=Membership.Role.OFFICER, user=submitter
        ).count()
        == 1
    )
    assert Membership.objects.filter(organization=club).count() == 3
    assert AuditEvent.objects.filter(action="club_application.approved").count() == 1
    assert (
        Notification.objects.filter(
            user=submitter, kind=NotificationKind.CLUB_APPLICATION, organization=club
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_postgres_two_drafts_with_one_name_at_once_keep_one(race: Any, submitter: User) -> None:
    """Two students start drafts with the same club name at once. Only one draft is saved."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    other = User.objects.create_user(email="d2-racer@example.edu", display_name="Rae Racer")

    outcomes = race(
        lambda: create_club_application(
            submitter, name="Race Club", slug="race-club-one", purpose="Yes."
        ),
        lambda: create_club_application(
            other, name="race club", slug="race-club-two", purpose="Yes."
        ),
    )

    failures = [outcome for outcome in outcomes if outcome is not None]
    assert len(failures) == 1
    assert isinstance(failures[0], ValidationError)
    assert OrganizationApplication.objects.filter(proposed_name__iexact="race club").count() == 1


@pytest.mark.django_db(transaction=True)
def test_postgres_two_drafts_with_one_web_address_at_once_keep_one(
    race: Any, submitter: User
) -> None:
    """Two students start drafts with the same web address at once. Only one draft is saved."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    other = User.objects.create_user(email="d2-racer-two@example.edu", display_name="Ro Racer")

    outcomes = race(
        lambda: create_club_application(
            submitter, name="Chess One", slug="race-address", purpose="Yes."
        ),
        lambda: create_club_application(
            other, name="Chess Two", slug="Race-Address", purpose="Yes."
        ),
    )

    failures = [outcome for outcome in outcomes if outcome is not None]
    assert len(failures) == 1
    assert isinstance(failures[0], ValidationError)
    assert OrganizationApplication.objects.filter(proposed_slug__iexact="race-address").count() == 1


@pytest.mark.django_db
def test_a_founder_notice_names_the_club_in_at_most_eighty_characters_on_one_line(
    submitter: User, founders: list[User]
) -> None:
    """The club name is the only user text in a founder notice's subject, cut and made one line."""
    application = _draft(submitter, name="Chess " + "x" * 200 + "\nBcc: someone@example.edu")

    add_application_founder(submitter, application, email=founders[0].email or "")

    notice = Notification.objects.get(user=founders[0], kind=NotificationKind.CLUB_APPLICATION)
    assert notice.title == "Confirm you're a founder of " + ("Chess " + "x" * 200)[:80].replace(
        "\n", " "
    )
    email = OutboundEmail.objects.get(to=founders[0].email, kind="club_application")
    assert email.subject == notice.title
    assert "\n" not in email.subject


@pytest.mark.django_db
def test_approval_is_refused_when_erasure_leaves_too_few_confirmed_founders(
    settings: Any, staff: User, submitter: User, founders: list[User]
) -> None:
    """A founder erases their account after submission. Approval rechecks the founder minimum."""
    settings.ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS = 3
    application = _ready(submitter, founders)
    submit_club_application(submitter, application)
    erase_user(founders[0], reason="gdpr_test")

    with pytest.raises(ValidationError, match="Only 2 confirmed founders are left"):
        review_club_application(staff, application, decision="approve")

    application.refresh_from_db()
    assert application.status == Status.SUBMITTED
    assert not Organization.objects.filter(slug="chess-society").exists()
