"""Tests for the Moodle connector adapter (web-service transport, roster, cohorts)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from django.test import override_settings

from engage.connectors.adapters import Capability, get_adapter
from engage.connectors.adapters.moodle import (
    MOODLE_FUNCTIONS,
    MoodleConnectorAdapter,
)
from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import Connector, Course
from engage.identity.models import LoginProvider
from moodle_support import TOKEN, FakeMoodle, fixture, student, teacher

BASE = "https://moodle.example.edu"


@pytest.fixture
def connector(db: None, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Create a Moodle connector whose token comes from the environment."""
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url=BASE,
        client_id="c",
        client_secret_env="TEST_MOODLE_SECRET",
    )
    return Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        login_provider=provider,
        base_url=BASE,
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )


@pytest.fixture
def site() -> FakeMoodle:
    """Return a fake Moodle site."""
    return FakeMoodle()


@pytest.fixture
def adapter(connector: Connector, site: FakeMoodle) -> MoodleConnectorAdapter:
    """Return an adapter wired to the fake site."""
    from engage.connectors.adapters.moodle import MOODLE_ALLOWLIST

    client = ConnectorHttpClient(
        connector=connector,
        allowlist=MOODLE_ALLOWLIST,
        session=site,
        max_attempts=1,  # type: ignore[arg-type]
    )
    return MoodleConnectorAdapter(connector, client=client)


def test_registry_dispatch_and_capabilities(connector: Connector) -> None:
    """get_adapter returns the Moodle adapter, declaring the capabilities the sync relies on."""
    built = get_adapter(connector)
    assert isinstance(built, MoodleConnectorAdapter)
    caps = built.capabilities()
    assert {
        Capability.USER_IDS_IN_ROSTER,
        Capability.LTI_SUBJECT_IS_USER_ID,
        Capability.SITE_GROUPS,
    } <= caps
    assert built.resolve_user_ids(["alice"]) == {}


def test_function_allowlist_is_exact() -> None:
    """Only the read functions are allowlisted; no group or write function."""
    assert (
        frozenset(
            {
                "core_course_get_courses_by_field",
                "core_enrol_get_enrolled_users",
                "core_cohort_search_cohorts",
                "core_cohort_get_cohort_members",
            }
        )
        == MOODLE_FUNCTIONS
    )
    assert not any("group_get" in f or "create" in f for f in MOODLE_FUNCTIONS)


def test_unlisted_function_and_path_are_refused_before_any_request(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """A function outside the allowlist or a different path never reaches the network."""
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter._call("core_group_get_course_groups", {"courseid": 2})
    assert excinfo.value.error_code == "forbidden"
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter.client.post("/webservice/rest/other.php", data={})
    assert excinfo.value.error_code == "forbidden"
    with pytest.raises(ConnectorHttpError):
        adapter.client.get("/webservice/rest/server.php")
    assert site.calls == []


def test_token_travels_only_in_the_post_body(
    adapter: MoodleConnectorAdapter, site: FakeMoodle, caplog: pytest.LogCaptureFixture
) -> None:
    """The token is in the form body, absent from URLs and from every log record."""
    caplog.set_level(logging.DEBUG)
    adapter.get_course("2")
    assert site.calls[0]["wstoken"] == TOKEN
    assert site.calls[0]["moodlewsrestformat"] == "json"
    assert all(TOKEN not in url and "wstoken" not in url for url in site.urls)
    assert site.urls == [f"{BASE}/webservice/rest/server.php"]
    assert TOKEN not in caplog.text


def test_missing_token_is_auth_failed_without_a_request(
    adapter: MoodleConnectorAdapter, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no token configured nothing is sent."""
    monkeypatch.delenv("TEST_MOODLE_WS_TOKEN")
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter.get_course("2")
    assert excinfo.value.error_code == "auth_failed"
    assert site.calls == []


@pytest.mark.parametrize(
    ("errorcode", "expected"),
    [
        ("invalidtoken", "auth_failed"),
        ("accessexception", "forbidden"),
        ("nopermissions", "forbidden"),
        ("required_capability_exception", "forbidden"),
        ("wsaccessusersuspended", "forbidden"),
        ("wsaccessusernologin", "forbidden"),
        ("errorcoursecontextnotvalid", "forbidden"),
        ("invalidrecord", "not_found"),
        ("invalidparameter", "invalid_payload"),
        ("something_new", "upstream_error"),
    ],
)
def test_moodle_error_bodies_map_to_stable_codes(
    adapter: MoodleConnectorAdapter, site: FakeMoodle, errorcode: str, expected: str
) -> None:
    """HTTP 200 exception bodies become the stable connector error codes."""
    site.error = {"exception": "x", "errorcode": errorcode, "message": "SELECT secret FROM t"}
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter.get_course("2")
    assert excinfo.value.error_code == expected
    assert "SELECT" not in str(excinfo.value)
    assert "SELECT" not in excinfo.value.detail()


def test_real_error_samples_map_correctly(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """The recorded Moodle error bodies map as documented."""
    samples = fixture("ws_errors.json")
    expectations = {
        "invalid_token": "auth_failed",
        "function_not_in_service": "forbidden",
        "nonexistent_course": "not_found",
        "missing_required_param": "invalid_payload",
    }
    for name, code in expectations.items():
        site.error = samples[name]["body"]
        with pytest.raises(ConnectorHttpError) as excinfo:
            adapter.get_course("2")
        assert excinfo.value.error_code == code, name


def test_disabled_web_services_empty_403(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """An empty HTTP 403 means web services are disabled."""
    site.status = 403
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter.get_course("2")
    assert excinfo.value.error_code == "forbidden"
    assert "disabled" in excinfo.value.message


def test_non_json_body_is_invalid_payload(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """XML or HTML bodies are an invalid payload."""
    site.raw_body = b"<?xml version='1.0'?><RESPONSE/>"
    with pytest.raises(ConnectorHttpError) as excinfo:
        adapter.get_course("2")
    assert excinfo.value.error_code == "invalid_payload"


def test_get_course_and_catalogue(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """Courses map from Moodle fields; the site course and unknown ids are skipped."""
    course = adapter.get_course("2")
    assert course is not None
    assert (course.title, course.short_code) == ("Spike Course 101", "SPK101")
    assert course.starts_at is not None and course.ends_at is None
    assert adapter.get_course("99") is None
    assert adapter.get_course("1") is None
    assert adapter.get_course("abc") is None
    assert [c.external_id for c in adapter.iter_courses()] == ["2"]


def test_courses_sample_shape_parses(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """The recorded course payload parses."""
    sample = fixture("ws_courses_by_field_405.json")
    site.courses = sample["courses"]
    assert all(c.external_id != "1" for c in adapter.iter_courses())
    assert any(c.short_code == "SPK101" for c in adapter.iter_courses())


def test_roster_roles_activity_and_groups_from_samples(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """Role mapping, the onlyactive diff and groups come from the recorded roster rows."""
    site.rosters["2"] = fixture("ws_enrolled_users_405.json")
    site.suspended["2"] = {6, 7}
    enrollments = {e.member.external_user_id: e for e in adapter.iter_enrollments("2")}
    assert set(enrollments) == {"3", "4", "5", "6", "7"}
    assert enrollments["3"].role == "teaching_staff"
    assert enrollments["4"].role == "learner"
    assert [i for i, e in enrollments.items() if e.is_active] == ["3", "4", "5"]
    assert all(e.member.username == "" for e in enrollments.values())
    groups = {g.external_id: g for g in adapter.iter_groups("2")}
    assert groups["1"].name == "Group A"
    assert [m.external_user_id for m in groups["1"].members] == ["4", "5"]
    assert [m.external_user_id for m in groups["2"].members] == ["5", "6"]
    assert {g.kind for g in groups.values()} == {"group"}
    # One roster fetch (two passes) serves both enrolments and groups.
    functions = [c["wsfunction"] for c in site.calls]
    assert functions.count("core_enrol_get_enrolled_users") == 2


def test_roster_asks_only_for_id_roles_groups(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """The userfields option never asks for personal fields."""
    site.rosters["2"] = [teacher(3)]
    list(adapter.iter_enrollments("2"))
    form = site.calls[0]
    assert form["options[0][name]"] == "userfields"
    assert form["options[0][value]"] == "id,roles,groups"
    assert "email" not in " ".join(form.values())


def test_roster_pagination_uses_row_offsets(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """Pages of 500 rows are walked with limitfrom as a row offset."""
    site.rosters["2"] = [student(i) for i in range(10, 1210)]
    assert len(list(adapter.iter_enrollments("2"))) == 1200
    offsets = [
        c["options[1][value]"] for c in site.calls if c["options[0][value]"] == "id,roles,groups"
    ]
    assert offsets == ["0", "500", "1000"]
    assert {c["options[2][value]"] for c in site.calls[:3]} == {"500"}


def test_role_mapping_overrides(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """Non-editing teachers are staff by default, unmapped roles are ignored, overrides apply."""
    odd = {"id": 9, "roles": [{"shortname": "manager"}]}
    site.rosters["2"] = [teacher(3), teacher(4, "teacher"), student(5), odd, teacher(6, "ta")]
    default = {e.member.external_user_id: e.role for e in adapter.iter_enrollments("2")}
    assert default == {"3": "teaching_staff", "4": "teaching_staff", "5": "learner"}
    adapter._rosters.clear()
    with override_settings(
        ENGAGE_MOODLE_STAFF_ROLES=("editingteacher", "ta"), ENGAGE_MOODLE_LEARNER_ROLES=("manager",)
    ):
        mapped = {e.member.external_user_id: e.role for e in adapter.iter_enrollments("2")}
    assert mapped == {"3": "teaching_staff", "6": "teaching_staff", "9": "learner"}


def test_rows_without_roles_key_are_an_error(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """A roster with no roles (missing viewdetails on 5.3) is refused, never read as empty."""
    site.rosters["2"] = [{"id": 4, "fullname": "<redacted>", "profileimageurl": "x"}]
    with pytest.raises(ConnectorHttpError) as excinfo:
        list(adapter.iter_enrollments("2"))
    assert excinfo.value.error_code == "invalid_payload"
    assert "viewdetails" in excinfo.value.message


def test_a_single_role_less_row_is_skipped_not_fatal(
    adapter: MoodleConnectorAdapter, site: FakeMoodle, caplog: pytest.LogCaptureFixture
) -> None:
    """One enrolment without a role must not block the whole course (review 8)."""
    site.rosters["2"] = [
        teacher(3),
        student(4),
        {"id": 8, "fullname": "<redacted>"},  # no roles key at all
    ]
    with caplog.at_level(logging.INFO):
        mapped = {e.member.external_user_id: e.role for e in adapter.iter_enrollments("2")}
    assert mapped == {"3": "teaching_staff", "4": "learner"}
    assert "1 rows without roles" in caplog.text


def test_roster_fetch_stops_at_the_enrolment_cap(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """An oversize roster is not downloaded in full, in either pass (review 14)."""
    site.rosters["2"] = [student(1000 + i) for i in range(5 * 500)]
    with override_settings(ENGAGE_SYNC_MAX_ENROLLMENTS=600):
        rows = list(adapter.iter_enrollments("2"))
    assert 600 < len(rows) <= 1000  # two pages: enough for the caller to see it is oversize
    assert len(site.calls) <= 4  # two pages for the full list and two for the active list


def test_only_the_catalogue_call_gets_the_large_response_cap(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """The 16 MB cap applies to the unfiltered course list only (review 14)."""
    from engage.connectors.adapters.moodle import DEFAULT_RESPONSE_BYTES, MAX_RESPONSE_BYTES

    caps: list[int] = []
    original = adapter._call

    def spy(function: str, params: Any = None) -> Any:
        caps.append(adapter.client.max_bytes)
        return original(function, params)

    adapter._call = spy  # type: ignore[method-assign]
    list(adapter.iter_courses())
    adapter.get_course("2")
    assert caps == [MAX_RESPONSE_BYTES, DEFAULT_RESPONSE_BYTES]
    assert adapter.client.max_bytes == DEFAULT_RESPONSE_BYTES


def test_non_numeric_course_id_is_rejected_without_a_request(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """Course ids are numeric; anything else fails before a request."""
    with pytest.raises(ConnectorHttpError):
        list(adapter.iter_enrollments("../1"))
    assert site.calls == []


def test_cohort_paging_uses_page_index_and_stops_on_short_page(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """limitfrom is a PAGE index for cohort search; the loop ends at the first short page."""
    site.cohorts = [{"id": i, "name": f"Cohort {i}"} for i in range(1, 251)]
    groups = list(adapter.iter_site_groups())
    assert len(groups) == 250
    pages = [c["limitfrom"] for c in site.calls]
    assert pages == ["0", "1", "2"]
    assert site.calls[0]["context[contextid]"] == "1"
    assert site.calls[0]["includes"] == "all"


def test_cohort_paging_exact_multiple_ends_on_empty_page(
    adapter: MoodleConnectorAdapter, site: FakeMoodle
) -> None:
    """A full last page is followed by one empty request."""
    site.cohorts = [{"id": i, "name": f"C{i}"} for i in range(1, 101)]
    assert len(list(adapter.iter_site_groups())) == 100
    assert [c["limitfrom"] for c in site.calls] == ["0", "1"]


def test_cohort_members_batches(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """Members are fetched in batches of cohort ids."""
    site.cohort_members = {i: [i * 10, i * 10 + 1] for i in range(1, 61)}
    result = adapter.get_site_group_members([str(i) for i in range(1, 61)] + ["x"])
    assert len(result) == 60
    assert [m.external_user_id for m in result["3"]] == ["30", "31"]
    assert len(site.calls) == 2


def test_cohort_sample_shapes_parse(adapter: MoodleConnectorAdapter, site: FakeMoodle) -> None:
    """The recorded cohort search and member payloads parse."""
    site.cohorts = fixture("ws_cohort_search_405.json")["cohorts"]
    assert [g.name for g in adapter.iter_site_groups()][0] == "Cohort Alpha"
    site.cohort_members = {
        e["cohortid"]: e["userids"] for e in fixture("ws_cohort_members_405.json")
    }
    members = adapter.get_site_group_members(["1"])
    assert [m.external_user_id for m in members["1"]] == ["7", "4", "5", "3"]


def test_check_reports_missing_viewdetails(
    adapter: MoodleConnectorAdapter, site: FakeMoodle, connector: Connector
) -> None:
    """check() is clean for a healthy site and names viewdetails when rows lack roles."""
    Course.objects.create(connector=connector, external_id="2", tracked=True)
    site.rosters["2"] = [teacher(3)]
    assert adapter.check() == []
    site.rosters["2"] = [{"id": 3, "fullname": "<redacted>"}]
    findings = adapter.check()
    assert any("viewdetails" in f for f in findings)


def test_check_reports_bad_token(adapter: MoodleConnectorAdapter, monkeypatch: Any) -> None:
    """A rejected token is the single finding."""
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", "wrong")
    findings = adapter.check()
    assert len(findings) == 1 and "auth_failed" in findings[0]


def _run_sync(
    connector: Connector, course: Course, adapter: MoodleConnectorAdapter, mp: Any
) -> Any:
    """Run sync_course for one course with the given adapter."""
    from django.utils import timezone

    from engage.connectors.models import SyncJob
    from engage.connectors.services import sync_course

    mp.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    return sync_course(job)


def _fresh(connector: Connector, site: FakeMoodle) -> MoodleConnectorAdapter:
    """Build a new adapter (empty roster memo) over the same fake site."""
    from engage.connectors.adapters.moodle import MOODLE_ALLOWLIST

    client = ConnectorHttpClient(
        connector=connector,
        allowlist=MOODLE_ALLOWLIST,
        session=site,  # type: ignore[arg-type]
        max_attempts=1,
    )
    return MoodleConnectorAdapter(connector, client=client)


@pytest.mark.django_db
def test_sync_mirrors_roster_groups_and_refuses_empty_roster(
    connector: Connector,
    site: FakeMoodle,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Moodle roster syncs end to end; an empty roster afterwards is refused, not applied.

    Suspended people are not stored. Suspending someone later ends the enrolment and takes the
    person out of their groups, although Moodle still lists them in both.
    """
    from engage.connectors.models import (
        CourseGroup,
        CourseGroupMembership,
        Enrollment,
        ExternalUser,
    )

    course = Course.objects.create(connector=connector, external_id="2", tracked=True)
    site.rosters["2"] = fixture("ws_enrolled_users_405.json")
    site.suspended["2"] = {6, 7}
    result = _run_sync(connector, course, _fresh(connector, site), monkeypatch)
    assert result.status == "succeeded", result
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 3
    assert Enrollment.objects.filter(course=course, is_active=False).count() == 0
    stored = ExternalUser.objects.order_by("external_user_id")
    assert list(stored.values_list("external_user_id", flat=True)) == ["3", "4", "5"]
    assert CourseGroup.objects.filter(course=course).count() == 2
    in_groups = CourseGroupMembership.objects.filter(group__course=course).order_by("pk")
    grouped = set(in_groups.values_list("enrollment__external_user__external_user_id", flat=True))
    assert grouped == {"4", "5"}

    site.suspended["2"] = {5, 6, 7}
    result = _run_sync(connector, course, _fresh(connector, site), monkeypatch)
    assert result.counters["enrollments_deactivated"] == 1
    assert not Enrollment.objects.get(external_user__external_user_id="5").is_active
    assert not in_groups.filter(enrollment__external_user__external_user_id="5").exists()

    site.suspended["2"] = {6, 7}
    result = _run_sync(connector, course, _fresh(connector, site), monkeypatch)
    assert result.counters["enrollments_reactivated"] == 1

    site.rosters["2"] = []
    refused = _run_sync(connector, course, _fresh(connector, site), monkeypatch)
    assert refused.error_code == "suspicious_empty"
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 3


@pytest.mark.django_db
def test_sync_query_count_is_constant_for_moodle_rosters(
    connector: Connector,
    site: FakeMoodle,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Database queries per sync do not grow with the roster size."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    small = Course.objects.create(connector=connector, external_id="2", tracked=True)
    large = Course.objects.create(connector=connector, external_id="3", tracked=True)
    site.courses.append({"id": 3, "fullname": "Big", "shortname": "BIG", "startdate": 0})
    site.rosters["2"] = [student(i, (1, "A")) for i in range(100, 105)]
    site.rosters["3"] = [student(i, (1, "A")) for i in range(1000, 1100)]
    with CaptureQueriesContext(connection) as first:
        _run_sync(connector, small, _fresh(connector, site), monkeypatch)
    with CaptureQueriesContext(connection) as second:
        _run_sync(connector, large, _fresh(connector, site), monkeypatch)
    assert len(first) == len(second)


@pytest.mark.django_db
@pytest.mark.parametrize("target_ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254"])
@pytest.mark.parametrize("mode", ["pushed", "dynamic"])
def test_pushed_or_dynamic_moodle_connector_refuses_internal_ips(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    target_ip: str,
    mode: str,
) -> None:
    """Pushed/dynamic Moodle connectors route through SSRF guard and refuse internal IPs."""
    from unittest.mock import patch

    from engage.lti.models import LTIRegistration
    from engage.secret_store import encrypt, generate_key

    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    settings.ENGAGE_SECRETS_KEYS = [generate_key()]
    base = f"https://{target_ip}"

    reg = LTIRegistration.objects.create(
        issuer=base,
        client_id=f"lti-{mode}-{target_ip}",
        auth_login_url=f"{base}/mod/lti/auth.php",
        auth_token_url=f"{base}/mod/lti/token.php",
        platform_jwks_url=f"{base}/mod/lti/certs.php",
        source=(
            LTIRegistration.Source.DYNAMIC
            if mode == "dynamic"
            else LTIRegistration.Source.MANUAL
        ),
    )
    if mode == "pushed":
        conn = Connector.objects.create(
            kind=Connector.Kind.MOODLE,
            name=f"Moodle {mode}",
            registration=reg,
            base_url=base,
            client_secret_encrypted=encrypt(TOKEN),
        )
    else:
        monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
        conn = Connector.objects.create(
            kind=Connector.Kind.MOODLE,
            name=f"Moodle {mode}",
            registration=reg,
            base_url=base,
            client_secret_env="TEST_MOODLE_WS_TOKEN",
        )

    built = MoodleConnectorAdapter(conn)
    assert built.client._use_guard is True
    with (
        patch("engage.http_guard._connection_pool") as mock_pool,
        pytest.raises(ConnectorHttpError) as exc_info,
    ):
        built.get_course("2")
    assert exc_info.value.error_code == "forbidden"
    assert mock_pool.call_count == 0


@pytest.mark.django_db
def test_moodle_connector_with_internal_base_url_bypasses_guard(settings: Any) -> None:
    """Explicit internal_base_url bypasses guarded_request even for pushed Moodle connectors."""
    from unittest.mock import patch

    from engage.lti.models import LTIRegistration
    from engage.secret_store import encrypt, generate_key
    from moodle_support import response

    settings.ENGAGE_SECRETS_KEYS = [generate_key()]
    reg = LTIRegistration.objects.create(
        issuer="https://moodle.example.edu",
        client_id="lti-internal",
        auth_login_url="https://moodle.example.edu/mod/lti/auth.php",
        auth_token_url="https://moodle.example.edu/mod/lti/token.php",
        platform_jwks_url="https://moodle.example.edu/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
    )
    conn = Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle Internal",
        registration=reg,
        base_url="https://moodle.example.edu",
        internal_base_url="https://moodle.internal",
        client_secret_encrypted=encrypt(TOKEN),
    )
    built = MoodleConnectorAdapter(conn)
    assert built.client._use_guard is False
    with (
        patch("engage.connectors.http.guarded_request") as mock_guard,
        patch.object(
            built.client.session,
            "request",
            return_value=response({"courses": []}),
        ) as mock_session,
    ):
        assert built.get_course("2") is None
    assert mock_guard.call_count == 0
    assert mock_session.call_count == 1
    assert mock_session.call_args.kwargs["url"] == "https://moodle.internal/webservice/rest/server.php"
