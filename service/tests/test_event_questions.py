"""Tests for RSVP questions and waivers: definitions, answers, visibility, purge and privacy."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user as erase_account
from engage.accounts.privacy import export_user_data
from engage.events.models import Event, EventQuestion, Registration, RegistrationAnswer
from engage.events.services import (
    add_event_question,
    cancel_event,
    cancel_registration,
    create_event,
    delete_event_question,
    publish_event,
    register_for_event,
    update_event_question,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
)

KIND = EventQuestion.Kind
MEAL_OPTIONS = ["Vegetarian", "Vegan", "None"]


@pytest.fixture
def api() -> APIClient:
    """Fixture providing an unauthenticated API client."""
    return APIClient()


@pytest.fixture
def staff(db: Any) -> User:
    """Fixture providing a campus staff user."""
    return User.objects.create_user(
        email="staff-q@campus.edu", display_name="Campus staff", is_staff=True
    )


@pytest.fixture
def club(staff: User) -> Organization:
    """Fixture providing an active club."""
    return create_organization(staff, slug="kitchen-club", name="Kitchen Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """Fixture providing an officer of the club, who may manage its events."""
    user = User.objects.create_user(email="officer-q@campus.edu", display_name="Club officer")
    membership = create_membership_for_staff(staff, club, user, state=Membership.State.ACTIVE)
    appoint_officer(staff, membership, title="President")
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """Fixture providing an ordinary member, who may RSVP but not manage."""
    user = User.objects.create_user(email="member-q@campus.edu", display_name="Club member")
    create_membership_for_staff(staff, club, user, state=Membership.State.ACTIVE)
    return user


@pytest.fixture
def outsider(db: Any) -> User:
    """Fixture providing a campus user with no link to the club."""
    return User.objects.create_user(email="outsider-q@campus.edu", display_name="Other student")


def _published_event(
    staff: User,
    club: Organization,
    *,
    title: str = "Potluck",
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    capacity: int | None = None,
    waitlist_enabled: bool = False,
) -> Event:
    """Create and publish a campus event, starting in three days unless told otherwise."""
    start = starts_at or timezone.now() + timedelta(days=3)
    event = create_event(
        staff,
        club,
        title=title,
        starts_at=start,
        ends_at=ends_at or start + timedelta(hours=2),
        capacity=capacity,
        waitlist_enabled=waitlist_enabled,
    )
    return publish_event(staff, event)


@pytest.fixture
def event(staff: User, club: Organization) -> Event:
    """Fixture providing a published event with no questions yet."""
    return _published_event(staff, club)


def _ask(
    officer: User,
    event: Event,
    *,
    kind: str = KIND.SINGLE_CHOICE,
    label: str = "Meal",
    options: list[str] | None = None,
    required: bool = False,
    help_text: str = "",
) -> EventQuestion:
    """Add one question as the officer, with choices for choice kinds."""
    if options is None and kind in EventQuestion.CHOICE_KINDS:
        options = list(MEAL_OPTIONS)
    return add_event_question(
        officer,
        event,
        kind=kind,
        label=label,
        options=options or [],
        required=required,
        help_text=help_text,
    )


def _messages(response: Any) -> str:
    """Return the response body as text, for checking a message in it."""
    return str(response.json())


# Definitions and who may change them.


@pytest.mark.django_db
def test_only_event_managers_add_questions(
    api: APIClient, event: Event, officer: User, member: User, outsider: User, staff: User
) -> None:
    """Anonymous users, members and unaffiliated students cannot add questions. Officers can."""
    url = f"/api/v1/events/{event.id}/questions/"
    body = {"kind": "short_text", "label": "Dietary needs"}

    assert api.post(url, body, format="json").status_code == status.HTTP_403_FORBIDDEN
    for user in (member, outsider):
        api.force_authenticate(user=user)
        assert api.post(url, body, format="json").status_code == status.HTTP_403_FORBIDDEN

    api.force_authenticate(user=officer)
    created = api.post(url, body, format="json")
    assert created.status_code == status.HTTP_201_CREATED
    assert created.json()["label"] == "Dietary needs"

    api.force_authenticate(user=staff)
    assert api.post(url, {**body, "label": "Shirt size"}, format="json").status_code == 201


@pytest.mark.django_db
def test_learners_read_questions_but_cannot_change_them(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """Members see the questions in order to answer them. Only managers may change them."""
    first = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary needs")
    second = _ask(officer, event, kind=KIND.CHECKBOX_ACK, label="I agree", help_text="Waiver")
    url = f"/api/v1/events/{event.id}/questions/"

    api.force_authenticate(user=member)
    listed = api.get(url)
    assert listed.status_code == status.HTTP_200_OK
    assert [item["id"] for item in listed.json()] == [str(first.pk), str(second.pk)]
    assert listed.json()[1]["help_text"] == "Waiver"

    item_url = f"{url}{first.pk}/"
    assert api.patch(item_url, {"label": "Diet"}, format="json").status_code == 403
    assert api.delete(item_url).status_code == 403
    assert EventQuestion.objects.get(pk=first.pk).label == "Dietary needs"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"kind": "single_choice", "label": "Pick", "options": ["Only"]}, "Add at least two"),
        ({"kind": "multi_choice", "label": "Pick", "options": ["A", "A"]}, "must be different"),
        ({"kind": "single_choice", "label": "Pick", "options": ["A", " "]}, "cannot be blank"),
        ({"kind": "short_text", "label": "Note", "options": ["A"]}, "Only choice questions"),
        ({"kind": "short_text", "label": "   "}, "may not be blank"),
        ({"kind": "essay", "label": "Note"}, "not a valid choice"),
        ({"kind": "short_text", "label": "x" * 301}, "no more than 300"),
    ],
)
def test_question_definitions_are_checked(
    api: APIClient, event: Event, officer: User, payload: dict[str, Any], expected: str
) -> None:
    """Choice questions need two or more distinct options. Other kinds take none."""
    api.force_authenticate(user=officer)
    response = api.post(f"/api/v1/events/{event.id}/questions/", payload, format="json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert expected in _messages(response)
    assert not EventQuestion.objects.filter(event=event).exists()


@pytest.mark.django_db
def test_an_event_takes_at_most_twenty_questions(event: Event, officer: User) -> None:
    """The twenty-first question is refused and nothing is saved."""
    for index in range(20):
        _ask(officer, event, kind=KIND.SHORT_TEXT, label=f"Question {index}")
    with pytest.raises(ValidationError, match="at most 20 questions"):
        _ask(officer, event, kind=KIND.SHORT_TEXT, label="One too many")
    assert EventQuestion.objects.filter(event=event).count() == 20


@pytest.mark.django_db
def test_questions_change_freely_until_anyone_answers(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """Before any answer exists, a question can be reworded, retyped and removed."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    api.force_authenticate(user=officer)
    url = f"/api/v1/events/{event.id}/questions/{question.pk}/"

    renamed = api.patch(url, {"label": "Dietary needs", "kind": "long_text"}, format="json")
    assert renamed.status_code == status.HTTP_200_OK
    assert renamed.json()["kind"] == "long_text"
    assert api.delete(url).status_code == status.HTTP_204_NO_CONTENT
    assert not EventQuestion.objects.filter(event=event).exists()


@pytest.mark.django_db
def test_questions_are_append_only_once_anyone_has_answered(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """After an answer exists, only sort, required and new questions may change."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary needs")
    register_for_event(event, member, answers={str(question.pk): "Nut allergy"})
    api.force_authenticate(user=officer)
    url = f"/api/v1/events/{event.id}/questions/{question.pk}/"

    for locked in (
        {"label": "Diet"},
        {"kind": "long_text"},
        {"help_text": "Changed waiver text"},
    ):
        response = api.patch(url, locked, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST, locked
        assert "already answered" in _messages(response)

    # Re-sending the same value is not a change, and reordering or toggling is allowed.
    assert api.patch(url, {"label": "Dietary needs"}, format="json").status_code == 200
    reordered = api.patch(url, {"sort": 7, "required": True}, format="json")
    assert reordered.status_code == status.HTTP_200_OK
    assert reordered.json()["required"] is True

    # Deleting an answered question is refused, and so is removing any question at all.
    assert api.delete(url).status_code == status.HTTP_400_BAD_REQUEST
    unanswered = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Shirt size")
    refused = api.delete(f"/api/v1/events/{event.id}/questions/{unanswered.pk}/")
    assert refused.status_code == status.HTTP_400_BAD_REQUEST
    assert EventQuestion.objects.filter(pk=unanswered.pk).exists()

    # Adding a question is still allowed.
    added = api.post(
        f"/api/v1/events/{event.id}/questions/",
        {"kind": "checkbox_ack", "label": "I agree", "help_text": "Waiver", "required": True},
        format="json",
    )
    assert added.status_code == status.HTTP_201_CREATED


@pytest.mark.django_db
def test_cancelled_events_cannot_change_questions(staff: User, event: Event, officer: User) -> None:
    """A cancelled event is immutable, questions included."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    cancel_event(staff, event)
    with pytest.raises(ValidationError, match="Cancelled events are immutable"):
        _ask(officer, event, kind=KIND.SHORT_TEXT, label="Late question")
    with pytest.raises(ValidationError, match="Cancelled events are immutable"):
        update_event_question(officer, question, label="Renamed")
    with pytest.raises(ValidationError, match="Cancelled events are immutable"):
        delete_event_question(officer, question)


@pytest.mark.django_db
def test_create_saves_questions_with_the_event(
    api: APIClient, officer: User, club: Organization
) -> None:
    """Questions sent with a new event are saved in order, with the event."""
    start = timezone.now() + timedelta(days=5)
    body = {
        "organization": str(club.pk),
        "title": "Bake sale",
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=1)).isoformat(),
        "timezone": "UTC",
        "questions": [
            {
                "kind": "single_choice",
                "label": "Meal",
                "options": ["Vegan", "None"],
                "required": True,
            },
            {
                "kind": "checkbox_ack",
                "label": "I agree",
                "help_text": "Waiver text",
                "required": True,
            },
        ],
    }
    api.force_authenticate(user=officer)
    response = api.post("/api/v1/events/", body, format="json")
    assert response.status_code == status.HTTP_201_CREATED
    event = Event.objects.get(pk=response.json()["id"])
    assert [q.label for q in event.questions.all()] == ["Meal", "I agree"]
    assert response.json()["questions"][1]["help_text"] == "Waiver text"


@pytest.mark.django_db
def test_create_with_a_bad_question_saves_no_event(
    api: APIClient, officer: User, club: Organization
) -> None:
    """A question that fails its checks refuses the whole create, so no event is left behind."""
    start = timezone.now() + timedelta(days=5)
    body = {
        "organization": str(club.pk),
        "title": "Half made",
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=1)).isoformat(),
        "timezone": "UTC",
        "questions": [{"kind": "single_choice", "label": "Meal", "options": ["Only"]}],
    }
    api.force_authenticate(user=officer)
    response = api.post("/api/v1/events/", body, format="json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not Event.objects.filter(title="Half made").exists()


# Answers at RSVP.


@pytest.mark.django_db
def test_required_text_answers_need_content(event: Event, officer: User, member: User) -> None:
    """A required text answer must be written, be text, and fit the length limit."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary", required=True)
    key = str(question.pk)

    with pytest.raises(ValidationError) as missing:
        register_for_event(event, member, answers={})
    assert missing.value.message_dict == {key: ["This question is required."]}

    with pytest.raises(ValidationError) as blank:
        register_for_event(event, member, answers={key: "   "})
    assert blank.value.message_dict == {key: ["This question is required."]}

    with pytest.raises(ValidationError) as wrong_type:
        register_for_event(event, member, answers={key: 7})
    assert wrong_type.value.message_dict == {key: ["Answer with text."]}

    with pytest.raises(ValidationError) as too_long:
        register_for_event(event, member, answers={key: "x" * 501})
    assert "under 500" in too_long.value.message_dict[key][0]
    assert not Registration.objects.filter(user=member).exists()

    register_for_event(event, member, answers={key: "  Nut allergy  "})
    assert RegistrationAnswer.objects.get(question=question).value == "Nut allergy"


@pytest.mark.django_db
def test_long_text_allows_more_than_short_text(event: Event, officer: User, member: User) -> None:
    """Long text takes up to 4000 characters and refuses one more."""
    question = _ask(officer, event, kind=KIND.LONG_TEXT, label="Anything else")
    with pytest.raises(ValidationError):
        register_for_event(event, member, answers={str(question.pk): "x" * 4001})
    register_for_event(event, member, answers={str(question.pk): "x" * 4000})
    assert len(RegistrationAnswer.objects.get(question=question).value) == 4000


@pytest.mark.django_db
def test_single_choice_must_be_one_of_the_options(
    event: Event, officer: User, member: User
) -> None:
    """A single choice takes exactly one of the listed options."""
    question = _ask(officer, event, kind=KIND.SINGLE_CHOICE, options=["Vegan", "None"])
    key = str(question.pk)
    with pytest.raises(ValidationError) as excinfo:
        register_for_event(event, member, answers={key: "Kosher"})
    assert excinfo.value.message_dict == {key: ["Choose one of the options."]}
    with pytest.raises(ValidationError):
        register_for_event(event, member, answers={key: ["Vegan"]})
    register_for_event(event, member, answers={key: "Vegan"})
    assert RegistrationAnswer.objects.get(question=question).value == "Vegan"


@pytest.mark.django_db
def test_multi_choice_rules(event: Event, officer: User, member: User) -> None:
    """Several choices take a list of listed options, each once, and required means at least one."""
    question = _ask(
        officer,
        event,
        kind=KIND.MULTI_CHOICE,
        label="Meals",
        options=["Vegan", "Vegetarian", "None"],
        required=True,
    )
    key = str(question.pk)
    with pytest.raises(ValidationError) as not_a_list:
        register_for_event(event, member, answers={key: "Vegan"})
    assert not_a_list.value.message_dict == {key: ["Choose from the options."]}
    with pytest.raises(ValidationError):
        register_for_event(event, member, answers={key: ["Vegan", "Kosher"]})
    with pytest.raises(ValidationError) as twice:
        register_for_event(event, member, answers={key: ["Vegan", "Vegan"]})
    assert twice.value.message_dict == {key: ["Choose each option once."]}
    with pytest.raises(ValidationError) as none_picked:
        register_for_event(event, member, answers={key: []})
    assert none_picked.value.message_dict == {key: ["This question is required."]}

    register_for_event(event, member, answers={key: ["Vegan", "None"]})
    assert RegistrationAnswer.objects.get(question=question).value == ["Vegan", "None"]


@pytest.mark.django_db
def test_waiver_must_be_ticked_when_required(event: Event, officer: User, member: User) -> None:
    """A required agreement needs a true tick. A tick that is left open is not agreement."""
    waiver = _ask(
        officer,
        event,
        kind=KIND.CHECKBOX_ACK,
        label="I accept the waiver",
        help_text="You take part at your own risk.",
        required=True,
    )
    key = str(waiver.pk)
    for refused in (None, False):
        with pytest.raises(ValidationError) as excinfo:
            register_for_event(event, member, answers={key: refused})
        assert excinfo.value.message_dict == {key: ["Tick the box to agree."]}
    with pytest.raises(ValidationError) as text:
        register_for_event(event, member, answers={key: "yes"})
    assert text.value.message_dict == {key: ["Tick the box, or leave it empty."]}

    register_for_event(event, member, answers={key: True})
    assert RegistrationAnswer.objects.get(question=waiver).value is True


@pytest.mark.django_db
def test_optional_blank_answers_are_not_stored(event: Event, officer: User, member: User) -> None:
    """An optional question left blank, or an unticked optional box, leaves no answer row."""
    text = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Anything else")
    box = _ask(officer, event, kind=KIND.CHECKBOX_ACK, label="Newsletter")
    register_for_event(event, member, answers={str(text.pk): "  ", str(box.pk): False})
    assert not RegistrationAnswer.objects.filter(registration__user=member).exists()


@pytest.mark.django_db
def test_answers_to_another_events_questions_are_refused(
    event: Event, officer: User, member: User
) -> None:
    """An answer keyed by an unknown question is refused, and nothing is registered."""
    _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    stray = str(uuid.uuid4())
    with pytest.raises(ValidationError) as excinfo:
        register_for_event(event, member, answers={stray: "x"})
    assert excinfo.value.message_dict[stray] == ["This question does not belong to this event."]
    assert not Registration.objects.filter(user=member).exists()


@pytest.mark.django_db
def test_rsvp_api_reports_answer_errors_by_question(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """The RSVP endpoint answers 400 keyed by question id. A valid RSVP returns no answers."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary", required=True)
    url = f"/api/v1/events/{event.id}/rsvp/"
    api.force_authenticate(user=member)

    refused = api.post(url, {"answers": {}}, format="json")
    assert refused.status_code == status.HTTP_400_BAD_REQUEST
    assert refused.json() == {str(question.pk): ["This question is required."]}
    assert not Registration.objects.filter(user=member).exists()

    accepted = api.post(url, {"answers": {str(question.pk): "Nut allergy"}}, format="json")
    assert accepted.status_code == status.HTTP_200_OK
    assert accepted.json()["status"] == Registration.Status.REGISTERED
    assert "answers" not in accepted.json()


@pytest.mark.django_db
def test_rsvp_api_rejects_answers_that_are_not_an_object(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """The answers must be a JSON object keyed by question id."""
    _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    api.force_authenticate(user=member)
    response = api.post(f"/api/v1/events/{event.id}/rsvp/", {"answers": ["x"]}, format="json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not Registration.objects.filter(user=member).exists()


# Seats, waitlists and re-registration.


@pytest.mark.django_db
def test_waitlisted_answers_are_kept_through_promotion(
    staff: User, club: Organization, officer: User, member: User
) -> None:
    """A waitlisted RSVP keeps its answers, and they stay when the learner is promoted."""
    full = _published_event(staff, club, title="One seat", capacity=1, waitlist_enabled=True)
    question = _ask(officer, full, kind=KIND.SINGLE_CHOICE, label="Meal", options=["Vegan", "None"])
    seat = register_for_event(full, officer)

    waiting = register_for_event(full, member, answers={str(question.pk): "Vegan"})
    assert waiting.status == Registration.Status.WAITLISTED
    assert RegistrationAnswer.objects.get(registration=waiting).value == "Vegan"

    cancel_registration(officer, seat)
    waiting.refresh_from_db()
    assert waiting.status == Registration.Status.REGISTERED
    assert RegistrationAnswer.objects.get(registration=waiting).value == "Vegan"


@pytest.mark.django_db
def test_rejoining_after_a_cancellation_replaces_the_answers(
    event: Event, officer: User, member: User
) -> None:
    """A re-RSVP after cancelling stores only the new answers. A live RSVP keeps its own."""
    question = _ask(officer, event, kind=KIND.SINGLE_CHOICE, options=["Vegan", "None"])
    key = str(question.pk)
    first = register_for_event(event, member, answers={key: "Vegan"})
    cancel_registration(member, first)

    second = register_for_event(event, member, answers={key: "None"})
    assert second.pk == first.pk
    assert list(
        RegistrationAnswer.objects.filter(registration=second).values_list("value", flat=True)
    ) == ["None"]

    # Asking again while registered changes nothing, answers included.
    again = register_for_event(event, member, answers={key: "Vegan"})
    assert again.pk == first.pk
    assert list(
        RegistrationAnswer.objects.filter(registration=second).values_list("value", flat=True)
    ) == ["None"]


@pytest.mark.django_db
def test_a_refused_rsvp_takes_no_seat(staff: User, club: Organization, officer: User) -> None:
    """When the answers are wrong, the seat stays free for someone else."""
    full = _published_event(staff, club, title="Single seat", capacity=1)
    question = _ask(officer, full, kind=KIND.SHORT_TEXT, label="Dietary", required=True)
    late = User.objects.create_user(email="late@campus.edu")
    with pytest.raises(ValidationError):
        register_for_event(full, late, answers={})
    ready = User.objects.create_user(email="ready@campus.edu")
    registration = register_for_event(full, ready, answers={str(question.pk): "None"})
    assert registration.status == Registration.Status.REGISTERED
    assert not Registration.objects.filter(user=late).exists()


# Who sees answers.


@pytest.mark.django_db
def test_roster_shows_answers_to_managers_only(
    api: APIClient, event: Event, officer: User, member: User, outsider: User
) -> None:
    """Managers see each attendee's answers on the roster. Members get nothing from it."""
    question = _ask(
        officer, event, kind=KIND.SINGLE_CHOICE, label="Meal", options=["Vegan", "None"]
    )
    register_for_event(event, member, answers={str(question.pk): "Vegan"})
    url = f"/api/v1/events/{event.id}/registrations/"

    api.force_authenticate(user=officer)
    rows = api.get(url).json()
    assert rows[0]["answers"] == [
        {"question": str(question.pk), "label": "Meal", "kind": "single_choice", "value": "Vegan"}
    ]

    for user in (member, outsider):
        api.force_authenticate(user=user)
        assert api.get(url).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_csv_adds_a_column_per_question_and_escapes_answers(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """The attendance export adds one column per question, with formulas neutralised."""
    meals = _ask(
        officer,
        event,
        kind=KIND.MULTI_CHOICE,
        label="Meals",
        options=["Vegan", "Vegetarian", "None"],
    )
    waiver = _ask(
        officer,
        event,
        kind=KIND.CHECKBOX_ACK,
        label="=SUM(1+1)",
        help_text="Waiver text",
        required=True,
    )
    note = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Note")
    register_for_event(
        event,
        member,
        answers={
            str(meals.pk): ["Vegan", "Vegetarian"],
            str(waiver.pk): True,
            str(note.pk): '=HYPERLINK("https://attacker.example","click")',
        },
    )

    api.force_authenticate(user=officer)
    response = api.get(f"/api/v1/events/{event.id}/attendance.csv")
    assert response.status_code == status.HTTP_200_OK
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[0][-3:] == ["Meals", "'=SUM(1+1)", "Note"]
    assert rows[1][-3:] == [
        "Vegan; Vegetarian",
        "Yes",
        '\'=HYPERLINK("https://attacker.example","click")',
    ]


@pytest.mark.django_db
def test_csv_column_count_follows_the_questions(
    api: APIClient, event: Event, officer: User, member: User
) -> None:
    """With no questions the export keeps its original columns, and blank answers stay blank."""
    api.force_authenticate(user=officer)
    plain = list(
        csv.reader(
            io.StringIO(
                b"".join(
                    api.get(f"/api/v1/events/{event.id}/attendance.csv").streaming_content
                ).decode()
            )
        )
    )
    assert plain[0] == ["display_name", "registration_status", "checked_in_at", "voided", "source"]

    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    register_for_event(event, member)
    rows = list(
        csv.reader(
            io.StringIO(
                b"".join(
                    api.get(f"/api/v1/events/{event.id}/attendance.csv").streaming_content
                ).decode()
            )
        )
    )
    assert rows[0][-1] == question.label
    assert rows[1][-1] == ""


# Retention and privacy.


@pytest.mark.django_db
def test_purge_deletes_answers_ninety_days_after_the_event_ends(
    staff: User, club: Organization, member: User, officer: User
) -> None:
    """Answers go 90 days after an event ends. Recent and upcoming events keep theirs."""
    now = timezone.now()
    spans = {
        "old": (now - timedelta(days=100), now - timedelta(days=100) + timedelta(hours=2)),
        "recent": (now - timedelta(days=10), now - timedelta(days=10) + timedelta(hours=2)),
        "upcoming": (now + timedelta(days=2), now + timedelta(days=2, hours=2)),
    }
    answered: dict[str, RegistrationAnswer] = {}
    for label, (start, end) in spans.items():
        event = _published_event(staff, club, title=f"{label} event", starts_at=start, ends_at=end)
        question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
        registration = Registration.objects.create(
            event=event, user=member, status=Registration.Status.REGISTERED
        )
        answered[label] = RegistrationAnswer.objects.create(
            registration=registration, question=question, value="Nut allergy"
        )

    call_command("engage_purge_expired", stdout=io.StringIO())

    assert not RegistrationAnswer.objects.filter(pk=answered["old"].pk).exists()
    assert RegistrationAnswer.objects.filter(pk=answered["recent"].pk).exists()
    assert RegistrationAnswer.objects.filter(pk=answered["upcoming"].pk).exists()


@pytest.mark.django_db
def test_retention_setting_moves_the_purge_date(
    settings: Any, staff: User, club: Organization, member: User, officer: User
) -> None:
    """ENGAGE_EVENT_ANSWER_RETENTION_DAYS sets how long answers outlive their event."""
    settings.ENGAGE_EVENT_ANSWER_RETENTION_DAYS = 5
    now = timezone.now()
    start = now - timedelta(days=10)
    event = _published_event(
        staff, club, title="Short retention", starts_at=start, ends_at=start + timedelta(hours=2)
    )
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary")
    registration = Registration.objects.create(
        event=event, user=member, status=Registration.Status.REGISTERED
    )
    RegistrationAnswer.objects.create(registration=registration, question=question, value="x")

    call_command("engage_purge_expired", stdout=io.StringIO())
    assert not RegistrationAnswer.objects.filter(registration=registration).exists()


@pytest.mark.django_db
def test_export_includes_own_answers_with_question_labels(
    event: Event, officer: User, member: User
) -> None:
    """A learner's data export includes their answers, under the question text they answered."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary needs")
    register_for_event(event, member, answers={str(question.pk): "Nut allergy"})
    export = export_user_data(member)
    assert export["registration_answers"] == [
        {
            "registration_id": export["registration_answers"][0]["registration_id"],
            "event_id": str(event.pk),
            "event_title": event.title,
            "question_label": "Dietary needs",
            "question_kind": "short_text",
            "value": "Nut allergy",
            "answered_at": export["registration_answers"][0]["answered_at"],
        }
    ]


@pytest.mark.django_db
def test_erasure_deletes_the_users_answers(event: Event, officer: User, member: User) -> None:
    """Erasing an account deletes its answers at once, not at the purge date."""
    question = _ask(officer, event, kind=KIND.SHORT_TEXT, label="Dietary needs")
    register_for_event(event, member, answers={str(question.pk): "Nut allergy"})
    erase_account(member, reason="gdpr_transient")
    assert not RegistrationAnswer.objects.exists()
    assert EventQuestion.objects.filter(pk=question.pk).exists()


# Concurrency (PostgreSQL only).


@pytest.mark.django_db(transaction=True)
def test_an_rsvp_and_an_option_change_cannot_both_win(
    staff: User, club: Organization, officer: User, race: Any
) -> None:
    """An RSVP that picks an option and an edit that removes it never both succeed.

    Both take the event row lock. Whichever runs second is refused, so no answer can name an
    option the question no longer offers.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    for index in range(5):
        event = _published_event(staff, club, title=f"Race {index}")
        question = add_event_question(
            officer,
            event,
            kind=KIND.SINGLE_CHOICE,
            label="Meal",
            options=["Vegan", "Vegetarian"],
        )
        learner = User.objects.create_user(email=f"race-answer-{index}@campus.edu")
        outcomes = race(
            partial(
                register_for_event,
                event,
                learner,
                answers={str(question.pk): "Vegan"},
            ),
            partial(
                update_event_question,
                officer,
                question,
                options=["Vegetarian", "None"],
            ),
        )
        losers = [outcome for outcome in outcomes if outcome is not None]
        assert len(losers) == 1, outcomes
        assert isinstance(losers[0], ValidationError), outcomes
        question.refresh_from_db()
        for value in RegistrationAnswer.objects.filter(question=question).values_list(
            "value", flat=True
        ):
            assert value in question.options
