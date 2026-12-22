"""Club applications, founder rows and renewals in the personal-data export and erasure."""

from __future__ import annotations

from typing import Any

import pytest

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.jobs.models import Job
from engage.notifications.models import Notification, OutboundEmail
from engage.organizations.models import ApplicationFounder, OrganizationApplication
from engage.organizations.services import (
    add_application_founder,
    confirm_application_founder,
    create_club_application,
    review_club_application,
    submit_club_application,
)


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff who decide applications."""
    return User.objects.create_user(email="d2p-staff@example.edu", is_staff=True)


@pytest.fixture
def student(db: None) -> User:
    """The student whose data is exported and erased."""
    return User.objects.create_user(email="d2p-student@example.edu", display_name="Pat Student")


@pytest.fixture
def friend(db: None) -> User:
    """Another student who is named as a founder."""
    return User.objects.create_user(email="d2p-friend@example.edu", display_name="Kim Friend")


def _send(submitter: User, founders: list[User], **fields: str) -> OrganizationApplication:
    """Create an application with a purpose and the given confirmed founders, then submit it."""
    application = create_club_application(submitter, purpose="Yes.", **fields)
    for founder in founders:
        add_application_founder(submitter, application, email=founder.email or "")
        confirm_application_founder(founder, application)
    return submit_club_application(submitter, application)


@pytest.mark.django_db
def test_export_lists_the_students_own_applications_and_founder_rows(
    student: User, friend: User
) -> None:
    create_club_application(student, name="Pottery", slug="pottery", purpose="Clay.")
    other = create_club_application(friend, name="Knitting", slug="knitting")
    add_application_founder(friend, other, email=student.email or "")

    payload: dict[str, Any] = export_user_data(student)

    assert [row["proposed_name"] for row in payload["club_applications"]] == ["Pottery"]
    founder_rows = payload["club_application_founders"]
    # The student is the confirmed founder of their own draft and an unconfirmed one of Knitting.
    assert sorted(row["proposed_name"] for row in founder_rows) == ["Knitting", "Pottery"]
    assert [
        row["confirmed_at"] is None for row in founder_rows if row["proposed_name"] == "Knitting"
    ] == [True]
    assert student.email not in str(founder_rows)


@pytest.mark.django_db
def test_erasure_deletes_drafts_and_unlinks_sent_applications(
    staff: User, student: User, friend: User
) -> None:
    draft = create_club_application(student, name="Draft Only", slug="draft-only")
    add_application_founder(student, draft, email=friend.email or "")
    third = User.objects.create_user(email="d2p-third@example.edu")
    sent = _send(student, [friend, third], name="Sent Club", slug="sent-club")
    review_club_application(staff, sent, decision="decline", comment="Not this term.")
    other = create_club_application(friend, name="Friend Draft", slug="friend-draft")
    add_application_founder(friend, other, email=student.email or "")

    erase_user(student, reason="gdpr_test")

    assert not OrganizationApplication.objects.filter(pk=draft.pk).exists()
    sent.refresh_from_db()
    assert sent.submitted_by is None
    assert sent.reviewer == staff
    assert sent.review_comment == "Not this term."
    assert not ApplicationFounder.objects.filter(user=student).exists()
    other.refresh_from_db()
    assert other.submitted_by == friend
    assert ApplicationFounder.objects.filter(application=other).count() == 1


@pytest.mark.django_db
def test_erasure_clears_the_reviewer_of_an_application_the_staff_member_decided(
    staff: User, student: User, friend: User
) -> None:
    third = User.objects.create_user(email="d2p-reviewed-third@example.edu")
    sent = _send(student, [friend, third], name="Reviewed", slug="reviewed")
    review_club_application(staff, sent, decision="decline", comment="No.")

    erase_user(staff, reason="gdpr_test")

    sent.refresh_from_db()
    assert sent.reviewer is None
    assert sent.status == OrganizationApplication.Status.DECLINED


@pytest.mark.django_db
def test_erasure_declines_applications_awaiting_staff_and_frees_their_names(
    staff: User, student: User, friend: User
) -> None:
    third = User.objects.create_user(email="d2p-third-two@example.edu")
    waiting = _send(student, [friend, third], name="Waiting Club", slug="waiting-club")
    changes = _send(student, [friend, third], name="Changes Club", slug="changes-club")
    review_club_application(staff, changes, decision="request_changes", comment="Name the advisor.")
    changes.refresh_from_db()
    reviewed_at = changes.reviewed_at

    erase_user(student, reason="gdpr_test")

    for application in (waiting, changes):
        application.refresh_from_db()
        assert application.status == OrganizationApplication.Status.DECLINED
        assert application.submitted_by is None
        assert "closed their account" in application.review_comment
    changes.refresh_from_db()
    assert changes.reviewer == staff
    assert changes.reviewed_at == reviewed_at
    assert (
        AuditEvent.objects.filter(
            action="club_application.reviewed", changes__reason="submitter_erased"
        ).count()
        == 2
    )

    other = User.objects.create_user(email="d2p-other@example.edu")
    again = create_club_application(other, name="Waiting Club", slug="waiting-club", purpose="Yes.")
    assert again.status == OrganizationApplication.Status.DRAFT


@pytest.mark.django_db
def test_a_founder_notice_never_stores_who_sent_it(student: User, friend: User) -> None:
    """The inbox item and the email belong to the reader, so they outlive the sender's account."""
    application = create_club_application(student, name="Pottery", slug="pottery")

    add_application_founder(student, application, email=friend.email or "")

    notice = Notification.objects.get(user=friend)
    email = OutboundEmail.objects.get(user=friend)
    assert "You were named a founder of Pottery." in notice.body
    assert email.text == notice.body
    stored = [
        *Notification.objects.values_list("title", "body", "url"),
        *OutboundEmail.objects.values_list("subject", "text", "html"),
        *Job.objects.values_list("kind", "payload"),
    ]
    assert "Pat Student" not in str(stored)
    assert str(student.pk) not in str(stored)

    # The reader keeps the notice when the sender's account is erased.
    erase_user(student, reason="gdpr_test")
    assert Notification.objects.filter(pk=notice.pk).exists()
    assert OutboundEmail.objects.filter(pk=email.pk).exists()
