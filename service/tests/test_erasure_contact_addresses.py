"""Erasure clears the person's own email address from club and application contact fields."""

from __future__ import annotations

from typing import Any

import pytest
from django.db.models.query import QuerySet
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_own_account, erase_user
from engage.organizations.models import Membership, Organization, OrganizationApplication

ADDRESS = "pat.lee@example.edu"


@pytest.fixture
def pat(db: None) -> User:
    """Return the person whose account is erased."""
    return User.objects.create_user(email=ADDRESS, display_name="Pat Lee")


def _club(slug: str, contact_email: str) -> Organization:
    """Create a listed club with a contact address."""
    return Organization.objects.create(
        slug=slug, name=slug.replace("-", " ").title(), contact_email=contact_email
    )


def _join(club: Organization, user: User, role: str = Membership.Role.MEMBER) -> Membership:
    """Give a user an active membership."""
    return Membership.objects.create(
        organization=club, user=user, role=role, state=Membership.State.ACTIVE
    )


def test_an_erased_officers_address_is_no_longer_the_clubs_contact(pat: User) -> None:
    """Another student stops seeing the address, whatever case the officer typed it in."""
    club = _club("chess-club", "")
    _join(club, pat, Membership.Role.OFFICER)
    officer = APIClient()
    officer.force_authenticate(pat)
    url = f"/api/v1/organizations/{club.slug}/"
    saved = officer.patch(url, {"contact_email": "Pat.Lee@Example.edu"}, format="json")
    assert saved.status_code == 200
    student = APIClient()
    student.force_authenticate(User.objects.create_user(email="student@example.edu"))
    assert student.get(url).json()["contact_email"] == "Pat.Lee@Example.edu"

    erase_user(pat)

    assert student.get(url).json()["contact_email"] == ""


def test_self_service_deletion_clears_the_address_from_clubs_the_person_is_not_in(
    pat: User,
) -> None:
    """The address goes from a club the person left, never joined, or that is archived."""
    left = _club("left-club", ADDRESS)
    Membership.objects.create(organization=left, user=pat, state=Membership.State.LEFT)
    never_joined = _club("other-club", ADDRESS)
    archived = _club("old-club", ADDRESS)
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)
    before = left.updated_at

    erase_own_account(pat)

    for club in (left, never_joined, archived):
        club.refresh_from_db()
        assert club.contact_email == ""
    assert left.updated_at > before


def test_other_contact_addresses_stay(pat: User) -> None:
    """Only the exact address goes, even in a club the person belonged to."""
    kept = ["club@example.edu", f"x{ADDRESS}", f"{ADDRESS}.pk", "pat_lee@example.edu"]
    clubs = [_club(f"club-{index}", address) for index, address in enumerate(kept)]
    for club in clubs:
        _join(club, pat)

    erase_user(pat)

    for club, address in zip(clubs, kept, strict=True):
        club.refresh_from_db()
        assert club.contact_email == address


def test_an_erased_advisor_is_removed_from_other_peoples_applications(pat: User) -> None:
    """The advisor's address and the name beside it go. Another advisor stays."""
    applicant = User.objects.create_user(email="applicant@example.edu", display_name="Applicant")
    advised = OrganizationApplication.objects.create(
        proposed_name="Go Club",
        proposed_slug="go-club",
        purpose="Play go.",
        advisor_name="Dr Pat Lee",
        advisor_email=ADDRESS.upper(),
        submitted_by=applicant,
        status=OrganizationApplication.Status.SUBMITTED,
    )
    other = OrganizationApplication.objects.create(
        proposed_name="Bridge Club",
        proposed_slug="bridge-club",
        advisor_name="Pat Lee",
        advisor_email="another.pat@example.edu",
        submitted_by=applicant,
    )

    erase_user(pat)

    advised.refresh_from_db()
    assert (advised.advisor_name, advised.advisor_email) == ("", "")
    assert advised.status == OrganizationApplication.Status.SUBMITTED
    assert advised.submitted_by == applicant
    other.refresh_from_db()
    assert (other.advisor_name, other.advisor_email) == ("Pat Lee", "another.pat@example.edu")


@pytest.mark.parametrize("email", [None, ""])
def test_erasing_an_account_without_an_address_matches_no_blank_field(
    db: None, email: str | None
) -> None:
    """An account with no address must not match the applications that name no advisor address."""
    user = User.objects.create_user(email="temporary@example.edu", display_name="No Address")
    User.objects.filter(pk=user.pk).update(email=email)
    application = OrganizationApplication.objects.create(
        proposed_name="Film Club", proposed_slug="film-club", advisor_name="Dr Ada Lovelace"
    )

    erase_user(user)

    application.refresh_from_db()
    assert application.advisor_name == "Dr Ada Lovelace"


def test_a_club_found_by_address_is_locked_before_any_membership(
    pat: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every other writer locks the club first, so the reverse order could deadlock."""
    _club("named-club", ADDRESS)
    locked: list[str] = []
    original = QuerySet.select_for_update

    def record(self: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        locked.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    erase_user(pat)

    assert locked.index("Organization") < locked.index("Membership")
