"""Academic terms: date order and overlap checks, the current-term lookup and the terms API."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.organizations.models import Term
from engage.organizations.services import current_term
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def learner(db: None) -> User:
    """A signed-in learner who may read the term list."""
    return User.objects.create_user(email="d1-learner@example.edu")


@pytest.fixture
def spring(db: None) -> Term:
    """Spring 2027, from 11 January to 14 May inclusive."""
    return Term.objects.create(
        name="Spring 2027", starts_on=date(2027, 1, 11), ends_on=date(2027, 5, 14)
    )


@pytest.mark.django_db
def test_term_must_end_after_it_starts(spring: Term) -> None:
    same_day = Term(name="Same day", starts_on=date(2027, 6, 1), ends_on=date(2027, 6, 1))
    with pytest.raises(ValidationError) as same_day_error:
        same_day.full_clean()
    assert "ends_on" in same_day_error.value.message_dict

    backwards = Term(name="Backwards", starts_on=date(2027, 6, 9), ends_on=date(2027, 6, 1))
    with pytest.raises(ValidationError), transaction.atomic():
        backwards.full_clean()

    # The database check backs up the model check for writes that skip clean().
    with pytest.raises(IntegrityError), transaction.atomic():
        Term.objects.create(name="Raw", starts_on=date(2027, 6, 9), ends_on=date(2027, 6, 1))


@pytest.mark.django_db
def test_terms_that_overlap_are_refused_but_adjacent_terms_are_fine(spring: Term) -> None:
    # Both ends are inclusive, so a term starting on the last day of Spring overlaps it.
    shares_a_day = Term(name="Late", starts_on=date(2027, 5, 14), ends_on=date(2027, 6, 30))
    with pytest.raises(ValidationError, match="overlap"):
        shares_a_day.full_clean()

    inside = Term(name="Inside", starts_on=date(2027, 2, 1), ends_on=date(2027, 2, 28))
    with pytest.raises(ValidationError, match="overlap"):
        inside.full_clean()

    next_day = Term(name="Summer", starts_on=date(2027, 5, 15), ends_on=date(2027, 8, 20))
    next_day.full_clean()
    next_day.save()
    assert Term.objects.count() == 2


@pytest.mark.django_db
def test_editing_a_term_does_not_overlap_itself(spring: Term) -> None:
    spring.ends_on = date(2027, 5, 20)
    spring.full_clean()
    spring.save()
    assert Term.objects.get(pk=spring.pk).ends_on == date(2027, 5, 20)


@pytest.mark.django_db
def test_current_term_counts_first_and_last_days_as_inside(spring: Term) -> None:
    assert current_term(today=date(2027, 1, 11)) == spring
    assert current_term(today=date(2027, 3, 1)) == spring
    assert current_term(today=date(2027, 5, 14)) == spring
    assert current_term(today=date(2027, 1, 10)) is None
    assert current_term(today=date(2027, 5, 15)) is None


@pytest.mark.django_db
def test_current_term_defaults_to_today_in_campus_time() -> None:
    today = timezone.localdate()
    term = Term.objects.create(
        name="This term", starts_on=today - timedelta(days=1), ends_on=today + timedelta(days=30)
    )
    assert current_term() == term


@pytest.mark.django_db
def test_terms_api_lists_every_term_with_is_current(api: APIClient, learner: User) -> None:
    today = timezone.localdate()
    now_term = Term.objects.create(
        name="Current",
        starts_on=today - timedelta(days=1),
        ends_on=today + timedelta(days=30),
    )
    past = Term.objects.create(name="Past", starts_on=date(2020, 1, 1), ends_on=date(2020, 5, 1))

    response = api.get("/api/v1/terms/", **auth_header_for_user(learner))

    assert response.status_code == 200
    rows = {row["name"]: row for row in response.json()}
    assert set(rows) == {now_term.name, past.name}
    assert rows["Current"]["is_current"] is True
    assert rows["Past"]["is_current"] is False
    assert rows["Past"]["starts_on"] == "2020-01-01"


@pytest.mark.django_db
def test_terms_api_requires_sign_in(api: APIClient, spring: Term) -> None:
    response = api.get("/api/v1/terms/")

    assert response.status_code in (401, 403)
