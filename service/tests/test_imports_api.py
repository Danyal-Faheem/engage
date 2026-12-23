"""The imports API: campus staff only, one step after another, and nothing private elsewhere."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.identity.models import LoginProvider, ProviderAccount
from engage.imports.files import MAX_UPLOAD_BYTES
from engage.imports.kinds import KINDS
from engage.imports.models import ImportBatch, ImportedSeat
from engage.imports.rows import import_fields
from engage.jobs.services import run_pending_jobs
from engage.lti.models import LTIRegistration
from engage.organizations.models import Membership, Organization
from imports_support import apply, check, run

BASE = "/api/v1/imports/"
CLUBS = b"source_id,Club name,Notes\nc-1,Chess,Old\nc-2,Go,\n"
PEOPLE = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}


@pytest.fixture
def staff(db: None) -> User:
    return User.objects.create_user(
        email="imp-staff@example.edu", display_name="Campus Staff", is_staff=True
    )


@pytest.fixture
def api(staff: User) -> APIClient:
    """A client signed in as campus staff."""
    client = APIClient()
    client.force_authenticate(user=staff)
    return client


@pytest.fixture
def provider(db: None) -> LoginProvider:
    return LoginProvider.objects.create(
        kind="openedx",
        name="Campus login",
        base_url="https://lms.example.edu",
        client_id="c",
        client_secret_env="TEST_SECRET",
    )


def upload(api: APIClient, content: bytes = CLUBS, **fields: Any) -> Any:
    """Post a file, as clubs from "CampusGroups" unless told otherwise."""
    return api.post(
        BASE,
        {
            "file": SimpleUploadedFile("Clubs.csv", content),
            "kind": "clubs",
            "source_key": "campusgroups",
            "source_label": "CampusGroups",
            **fields,
        },
        format="multipart",
    )


# Access


@pytest.mark.parametrize("debug", [False, True])
def test_everyone_but_campus_staff_is_refused_everywhere(
    staff: User, settings: Any, debug: bool
) -> None:
    settings.DEBUG = debug
    batch = run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})
    officer = User.objects.create_user(email="officer@example.edu")
    Membership.objects.create(
        organization=Organization.objects.get(), user=officer, role="officer", state="active"
    )
    one = f"{BASE}{batch.pk}/"
    calls = [
        ("get", BASE),
        ("post", BASE),
        ("get", one),
        ("put", f"{one}mapping/"),
        ("get", f"{one}rows/"),
        ("get", f"{one}errors.csv"),
        ("post", f"{one}apply/"),
        ("post", f"{one}cancel/"),
        ("post", f"{one}reread/"),
        ("get", f"{BASE}choices/"),
        ("get", f"{BASE}seats/"),
        ("post", f"{BASE}seats/decide/"),
        ("get", f"{BASE}templates/clubs.csv"),
    ]
    closed_staff = User.objects.create_user(email="old@example.edu", is_staff=True)
    closed_staff.is_active = False
    for user in (None, officer, closed_staff):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        for method, path in calls:
            response = getattr(client, method)(path)
            assert response.status_code == 403, (user, method, path)
            assert b"Chess" not in response.content


def test_there_is_no_way_to_change_or_delete_an_import_directly(
    staff: User, api: APIClient
) -> None:
    batch = run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})

    for method in ("put", "patch", "delete"):
        assert getattr(api, method)(f"{BASE}{batch.pk}/").status_code == 405
    assert api.get(f"{BASE}00000000-0000-0000-0000-000000000000/").status_code == 404


# One step after another


def test_a_file_goes_from_upload_to_applied(api: APIClient) -> None:
    created = upload(api)
    assert created.status_code == 201
    batch = created.json()
    one = f"{BASE}{batch['id']}/"
    assert (batch["status"], batch["original_filename"]) == ("reading", "Clubs.csv")
    assert batch["created_by_name"] == "Campus Staff"
    assert api.post(f"{one}apply/").json() == {"validated_at": ["This field is required."]}

    run_pending_jobs()
    batch = api.get(one).json()
    assert (batch["status"], batch["headers"]) == ("uploaded", ["source_id", "Club name", "Notes"])
    assert batch["mapping"] == {"source_id": "source_id"}

    refused = api.put(f"{one}mapping/", {"mapping": batch["mapping"]}, format="json")
    assert refused.status_code == 400
    assert refused.json() == {"mapping": ["Choose a column for: name."]}
    mapping = {**batch["mapping"], "Club name": "name", "Notes": ""}
    assert (
        api.put(f"{one}mapping/", {"mapping": mapping}, format="json").json()["status"]
        == "validating"
    )

    run_pending_jobs()
    batch = api.get(one).json()
    assert (batch["status"], batch["counts"]["create"]) == ("validated", 2)
    rows = api.get(f"{one}rows/").json()
    assert rows["count"] == 2
    assert rows["results"][0] == {
        "row_number": 2,
        "action": "create",
        "values": {"source_id": "c-1", "name": "Chess"},
        "errors": [],
        "changed": [],
        "matches": {},
        "applied_at": None,
    }

    applying = api.post(f"{one}apply/", {"validated_at": batch["validated_at"]}, format="json")
    assert (applying.status_code, applying.json()["status"]) == (202, "applying")
    assert api.post(f"{one}cancel/").status_code == 400
    run_pending_jobs()
    assert api.get(one).json()["status"] == "applied"
    assert Organization.objects.count() == 2
    assert [batch["id"] for batch in api.get(BASE).json()["results"]] == [batch["id"]]


def test_only_the_check_that_staff_reviewed_can_be_applied(staff: User, api: APIClient) -> None:
    """A colleague can choose other columns while the review is open in another window."""
    batch = check(staff, "clubs", {"source_id": "c-1", "name": "Chess", "about": "Knights"})
    one = f"{BASE}{batch.pk}/"
    reviewed = {"validated_at": api.get(one).json()["validated_at"]}
    refusal = {"validated_at": ["This import was checked again. Review it first."]}
    other_columns = {"source_id": "source_id", "about": "name"}
    api.put(f"{one}mapping/", {"mapping": other_columns}, format="json")

    checking = api.post(f"{one}apply/", reviewed, format="json")
    run_pending_jobs()
    checked_again = api.post(f"{one}apply/", reviewed, format="json")

    for response in (checking, checked_again):
        assert (response.status_code, response.json()) == (400, refusal)
    now = api.get(one).json()
    assert now["status"] == "validated"
    assert not Organization.objects.exists()

    # An import that stopped goes on only with the same check too.
    ImportBatch.objects.update(status="failed")
    assert api.post(f"{one}apply/", reviewed, format="json").json() == refusal
    started = api.post(f"{one}apply/", {"validated_at": now["validated_at"]}, format="json")
    assert started.status_code == 202
    assert api.post(f"{one}apply/", reviewed, format="json").json() == [
        "This import has already started."
    ]


def test_an_import_can_be_cancelled_and_a_broken_file_read_again(api: APIClient) -> None:
    batch = upload(api, b"source_id,source_id\n1,2\n").json()
    one = f"{BASE}{batch['id']}/"
    run_pending_jobs()
    failed = api.get(one).json()
    assert failed["status"] == "failed"
    assert failed["error_message"]

    again = api.post(f"{one}reread/")
    assert (again.status_code, again.json()["status"]) == (202, "reading")
    cancelled = api.post(f"{one}cancel/")
    assert (cancelled.status_code, cancelled.json()["status"]) == (200, "cancelled")
    assert api.post(f"{one}reread/").status_code == 400


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"kind": "badges"}, "kind"),
        ({"source_key": "Campus Groups"}, "source_key"),
        ({"source_label": ""}, "source_label"),
        ({"file": SimpleUploadedFile("empty.csv", b"")}, "file"),
        ({"file": SimpleUploadedFile("photo.csv", b"\x89PNG\r\n\x1a\n\x00\x00")}, "file"),
        ({"kind": "people"}, "login_provider_id"),
        ({"login_provider_id": "provider"}, "login_provider_id"),
        ({"kind": "people", "login_provider_id": "provider", "lti_registration_id": "lti"}, ""),
    ],
)
def test_an_upload_that_cannot_work_is_refused(
    api: APIClient, provider: LoginProvider, fields: dict[str, Any], field: str
) -> None:
    registration = LTIRegistration.objects.create(
        issuer="https://moodle.example.edu",
        client_id="lti",
        auth_login_url="https://moodle.example.edu/auth",
        auth_token_url="https://moodle.example.edu/token",
        platform_jwks_url="https://moodle.example.edu/certs",
    )
    ids = {"provider": str(provider.pk), "lti": str(registration.pk)}

    response = upload(api, **{name: ids.get(str(value), value) for name, value in fields.items()})

    assert response.status_code == 400
    assert list(response.json()) == [field or "login_provider_id"]
    assert not ImportBatch.objects.exists()


@pytest.mark.parametrize("sign_in", ["login_provider", "lti_registration"])
def test_a_people_file_for_a_sign_in_that_is_turned_off_says_what_to_do(
    api: APIClient, provider: LoginProvider, sign_in: str
) -> None:
    LoginProvider.objects.update(enabled=False)
    waiting = LTIRegistration.objects.create(
        issuer="https://moodle.example.edu", client_id="lti", enabled=False
    )
    pk = provider.pk if sign_in == "login_provider" else waiting.pk

    response = upload(api, kind="people", **{f"{sign_in}_id": str(pk)})

    assert response.status_code == 400
    [message] = response.json()[f"{sign_in}_id"]
    assert "turned off" in message
    assert "Enable it" in message


def test_a_file_that_is_too_large_is_refused_before_it_is_read(api: APIClient) -> None:
    response = upload(api, b"x" * (MAX_UPLOAD_BYTES + 100_000))

    assert response.status_code == 413
    assert "5 MB" in response.json()["detail"]


def test_uploads_are_limited_and_reading_is_not(api: APIClient) -> None:
    for _ in range(30):
        assert upload(api).status_code == 201

    assert upload(api).status_code == 429
    assert api.get(BASE).status_code == 200


# Review


def test_rows_come_in_pages_of_fifty_and_by_result(staff: User, api: APIClient) -> None:
    good = [{"source_id": f"c-{n}", "name": f"Club {n}"} for n in range(60)]
    batch = check(staff, "clubs", *good, {"source_id": "c-0", "name": "Again"})

    first = api.get(f"{BASE}{batch.pk}/rows/").json()
    errors = api.get(f"{BASE}{batch.pk}/rows/?action=error").json()

    assert (first["count"], len(first["results"])) == (61, 50)
    assert [row["row_number"] for row in errors["results"]] == [62]
    assert errors["results"][0]["errors"] == [
        {"field": "source_id", "code": "repeated", "message": "Row 2 has the same ID."}
    ]


def test_staff_can_count_and_list_the_rows_that_need_a_look(
    staff: User, api: APIClient, provider: LoginProvider
) -> None:
    """A second account for somebody is one row in thousands, and it is not an error."""
    User.objects.create_user(email="sara@example.edu", display_name="Sara Khan")
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})
    batch = check(
        staff,
        "people",
        PEOPLE,
        {"source_id": "p-2", "subject": "sub-2", "display_name": "Tom"},
        {**PEOPLE, "source_id": "p-3", "subject": "sub-3", "email_hint": "sara@example.edu"},
        {"source_id": "p-4", "subject": "", "display_name": "Nobody"},
        login_provider=provider,
    )
    rows = f"{BASE}{batch.pk}/rows/"

    def listed(query: str) -> list[int]:
        """Return the numbers of the rows that a filter lists."""
        return [row["row_number"] for row in api.get(f"{rows}?{query}").json()["results"]]

    assert api.get(f"{BASE}{batch.pk}/").json()["counts"]["remarks"] == 1
    assert (listed("remarks=true"), listed("waiting=true")) == ([4], [2, 3, 4])
    assert (listed("remarks=false"), listed("")) == ([2, 3, 4, 5], [2, 3, 4, 5])
    assert listed("remarks=true&action=update") == []
    batch.rows.filter(row_number=2).update(applied_at=timezone.now())
    assert listed("waiting=true") == [3, 4]

    assert apply(staff, batch).counts["remarks"] == 1
    assert (listed("remarks=true"), listed("waiting=true")) == ([4], [])

    # A seat that waits is news about every officer. A seat that is not given is not.
    officer = {"club_source_id": "c-1", "role": "officer"}
    left = {"joined_on": "2023-09-01", "left_on": "2024-05-01"}
    officers = run(
        staff,
        "memberships",
        {**officer, "person_source_id": "p-2"},
        {**officer, "person_source_id": "p-3", **left},
    )
    assert (officers.counts["create"], officers.counts["remarks"]) == (2, 1)
    # No row is written the second time, so there is nothing to look at.
    changed = {**officer, "person_source_id": "p-2", "officer_title": "Chair"}
    assert run(staff, "memberships", changed).counts["remarks"] == 0


def test_an_update_names_the_fields_that_it_changes(staff: User, api: APIClient) -> None:
    club = {"source_id": "c-1", "name": "Chess", "description": "Old", "visibility": "listed"}
    run(staff, "clubs", club)
    Organization.objects.update(description="Edited here")
    changed = {**club, "name": "Chess Club", "description": "New", "visibility": "unlisted"}
    batch = check(staff, "clubs", changed, {"source_id": "c-2", "name": "Go"})

    def fields() -> list[list[str]]:
        """Return the fields that each row changes."""
        rows = api.get(f"{BASE}{batch.pk}/rows/").json()["results"]
        return [row["changed"] for row in rows]

    assert fields() == [["name", "visibility"], []]
    # The import decides again, and says what it did.
    Organization.objects.update(name="Renamed here")
    apply(staff, batch)
    assert fields() == [["visibility"], []]


def test_rows_name_what_engage_has_for_their_ids(
    staff: User, api: APIClient, provider: LoginProvider
) -> None:
    """A file under the wrong system has IDs that exist, of other people and clubs."""
    tom = User.objects.create_user(email="tom@example.edu", display_name="Tom Lee")
    ProviderAccount.objects.create(provider=provider, user=tom, external_user_id="sub-2")
    event = {
        "source_id": "e-1",
        "club_source_id": "c-1",
        "title": "Spring open",
        "starts_at": "2024-04-01 18:00",
        "ends_at": "2024-04-01 20:00",
    }
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})
    run(staff, "people", PEOPLE, login_provider=provider)
    run(staff, "events", event)
    Organization.objects.update(name="Chess Society")
    run(staff, "clubs", {"source_id": "c-1", "name": "Other club"}, source="other")

    def matches(kind: str, *rows: dict[str, str], **binding: Any) -> list[dict[str, str]]:
        """Check a file and return what Engage has for each row."""
        batch = check(staff, kind, *rows, **binding)
        results = api.get(f"{BASE}{batch.pk}/rows/").json()["results"]
        return [row["matches"] for row in results]

    unknown = {"source_id": "c-9", "name": "Go"}
    assert matches("clubs", {"source_id": "c-1", "name": "Bridge"}, unknown) == [
        {"club": "Chess Society"},
        {},
    ]
    # The account that signs in with the ID, whether an import made it or not.
    people = [PEOPLE, {**PEOPLE, "source_id": "p-2", "subject": "sub-2"}]
    nobody = {**PEOPLE, "source_id": "p-3", "subject": "sub-3"}
    assert matches("people", *people, nobody, login_provider=provider) == [
        {"person": "KHAN S"},
        {"person": "Tom Lee"},
        {},
    ]
    assert matches("events", event, {**event, "source_id": "e-2"}) == [
        {"club": "Chess Society", "event": "Spring open"},
        {"club": "Chess Society"},
    ]
    assert matches(
        "memberships",
        {"club_source_id": "c-1", "person_source_id": "p-1"},
        {"club_source_id": "c-9", "person_source_id": "p-1"},
    ) == [{"club": "Chess Society", "person": "KHAN S"}, {"person": "KHAN S"}]
    came = {"event_source_id": "e-1", "person_source_id": "p-1"}
    assert matches("attendance", came, {**came, "person_source_id": "p-9"}) == [
        {"event": "Spring open", "person": "KHAN S"},
        {"event": "Spring open"},
    ]


@pytest.mark.parametrize("kind", ["people", "memberships", "attendance"])
def test_a_page_of_rows_takes_as_many_queries_as_one_row(
    staff: User,
    api: APIClient,
    provider: LoginProvider,
    django_assert_num_queries: Any,
    kind: str,
) -> None:
    """The people come from two sign-ins, because each has another way to the account."""
    platform = LTIRegistration.objects.create(
        issuer="https://moodle.example.edu", client_id="lti", enabled=True
    )
    run(staff, "clubs", {"source_id": "x-1", "name": "Chess"})
    past = {"starts_at": "2024-04-01 18:00", "ends_at": "2024-04-01 20:00"}
    run(staff, "events", {"source_id": "x-1", "club_source_id": "x-1", "title": "Gala", **past})
    numbers = range(40)
    everyone = [
        {"source_id": f"p-{n}", "subject": f"sub-{n}", "display_name": f"Person {n}"}
        for n in numbers
    ]
    run(staff, "people", *everyone[:20], login_provider=provider)
    run(staff, "people", *everyone[20:], lti_registration=platform)
    column = {"memberships": "club_source_id", "attendance": "event_source_id"}.get(kind, "")
    rows = [{column: "x-1", "person_source_id": f"p-{n}"} for n in numbers]
    binding: dict[str, Any] = {}
    if kind == "people":
        rows, binding = everyone, {"login_provider": provider}
    one = check(staff, kind, rows[0], **binding)
    many = check(staff, kind, *rows, **binding)

    # The import, the number of its rows, the rows, and at most two for each of their IDs.
    with django_assert_num_queries({"people": 4}.get(kind, 6)):
        assert len(api.get(f"{BASE}{one.pk}/rows/").json()["results"]) == 1
    with django_assert_num_queries({"people": 4}.get(kind, 6)):
        results = api.get(f"{BASE}{many.pk}/rows/").json()["results"]

    named = [row["matches"].get("person") for row in results]
    assert named[:20] == [f"Person {n}" for n in range(20)]
    assert named[20:] == (
        [None] * 20 if kind == "people" else [f"Person {n}" for n in numbers[20:]]
    )


def test_the_error_file_is_safe_to_open_in_a_spreadsheet(staff: User, api: APIClient) -> None:
    batch = check(
        staff,
        "clubs",
        {"source_id": "=HYPERLINK(1)", "name": "Chess", "category": "Yachting"},
        {"source_id": "c-2", "name": "Go", "category": ""},
    )

    response = api.get(f"{BASE}{batch.pk}/errors.csv")

    assert response["Content-Type"].startswith("text/csv")
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Disposition"] == 'attachment; filename="import-clubs-errors.csv"'
    header, *rows = csv.reader(io.StringIO(response.content.decode()))
    assert header == ["row", "result", "id", "person_id", "column", "message"]
    ((number, result, source_id, person, column, message),) = rows
    assert (number, result, source_id, person, column) == (
        "2",
        "error",
        "'=HYPERLINK(1)",
        "",
        "category",
    )
    assert message.startswith("Use one of these")


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_template_has_the_columns_of_its_kind_and_no_rows(api: APIClient, kind: str) -> None:
    response = api.get(f"{BASE}templates/{kind}.csv")

    assert response.status_code == 200
    assert list(csv.reader(io.StringIO(response.content.decode()))) == [list(import_fields(kind))]
    assert api.get(f"{BASE}templates/badges.csv").status_code == 404


def test_staff_can_choose_from_what_there_is(
    staff: User, api: APIClient, provider: LoginProvider, settings: Any
) -> None:
    settings.TIME_ZONE = "Asia/Dubai"
    LoginProvider.objects.create(kind="saml", name="Switched off", enabled=False)
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"}, source="old")
    ImportBatch.objects.update(source_label="First name")
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"}, source="old")

    choices = api.get(f"{BASE}choices/").json()

    assert [kind["kind"] for kind in choices["kinds"]] == list(KINDS)
    assert choices["kinds"][0]["columns"][:3] == [
        {"name": "source_id", "required": True},
        {"name": "name", "required": True},
        {"name": "slug", "required": False},
    ]
    assert choices["sources"] == [{"source_key": "old", "source_label": "Old"}]
    assert choices["login_providers"] == [
        {"id": str(provider.pk), "name": "Campus login (Open edX)"}
    ]
    assert choices["lti_registrations"] == []
    assert choices["campus_time_zone"] == "Asia/Dubai"


# People


def test_the_address_from_a_file_is_only_on_the_review_rows(
    staff: User, api: APIClient, provider: LoginProvider
) -> None:
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})
    row = {**PEOPLE, "email_hint": "sara@example.edu"}
    batch = run(staff, "people", row, login_provider=provider)
    run(staff, "memberships", {"club_source_id": "c-1", "person_source_id": "p-1"})
    club = Organization.objects.get()

    rows = api.get(f"{BASE}{batch.pk}/rows/").json()
    elsewhere = [
        api.get(path).json()
        for path in (
            BASE,
            f"{BASE}{batch.pk}/",
            f"{BASE}seats/",
            f"/api/v1/organizations/{club.slug}/members/",
        )
    ]

    assert rows["results"][0]["values"]["email_hint"] == "sara@example.edu"
    assert "sara@example.edu" not in json.dumps(elsewhere)
    assert elsewhere[1]["sign_in_name"] == "Campus login (Open edX)"


def test_managers_see_who_has_not_signed_in_and_nobody_else_does(
    staff: User, api: APIClient, provider: LoginProvider
) -> None:
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess", "visibility": "listed"})
    run(staff, "people", PEOPLE, login_provider=provider)
    run(staff, "memberships", {"club_source_id": "c-1", "person_source_id": "p-1"})
    club = Organization.objects.get()
    member = User.objects.create_user(email="tom@example.edu", display_name="Tom")
    Membership.objects.create(organization=club, user=member, state="active")
    path = f"/api/v1/organizations/{club.slug}/members/"

    managed = {row["user"]["display_name"]: row["has_signed_in"] for row in api.get(path).json()}
    student = APIClient()
    student.force_authenticate(user=member)
    public = student.get(path).json()

    assert managed == {"KHAN S": False, "Tom": True}
    assert {row["display_name"] for row in public} == {"KHAN S", "Tom"}
    assert "has_signed_in" not in public[0]


def test_staff_decide_officer_seats_across_imports(
    staff: User, api: APIClient, provider: LoginProvider, django_assert_num_queries: Any
) -> None:
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"}, {"source_id": "c-2", "name": "Go"})
    run(staff, "people", PEOPLE, login_provider=provider)
    officer = {"person_source_id": "p-1", "role": "officer", "officer_title": "Chair"}
    for club in ("c-1", "c-2"):
        run(staff, "memberships", {**officer, "club_source_id": club})
    ImportBatch.objects.filter(kind="clubs").update(source_label="Another name")

    with django_assert_num_queries(2):
        waiting = api.get(f"{BASE}seats/").json()["results"]
    assert [seat["organization"]["name"] for seat in waiting] == ["Chess", "Go"]
    assert waiting[0] | {"id": 0, "organization": None} == {
        "id": 0,
        "organization": None,
        "member_name": "KHAN S",
        "has_signed_in": False,
        "source_label": "Old",
        "officer_title": "Chair",
        "term_name": "",
        "ends_on": None,
        "outcome": "pending",
        "skip_reason": "",
    }

    chess, go = (seat["id"] for seat in waiting)
    User.objects.filter(pk=ProviderAccount.objects.get().user_id).update(is_active=True)
    approved = api.post(
        f"{BASE}seats/decide/", {"seat_ids": [chess], "approve": True}, format="json"
    )
    declined = api.post(f"{BASE}seats/decide/", {"seat_ids": [go], "approve": False}, format="json")

    assert [seat["outcome"] for seat in approved.json()] == ["appointed"]
    assert [seat["outcome"] for seat in declined.json()] == ["declined"]
    assert api.get(f"{BASE}seats/").json()["results"] == []
    assert ImportedSeat.objects.count() == 2
    assert Membership.objects.get(role="officer").organization.name == "Chess"
    assert (
        api.post(f"{BASE}seats/decide/", {"seat_ids": [], "approve": True}, format="json")
    ).status_code == 400
