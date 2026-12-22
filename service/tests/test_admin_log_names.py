"""The Django admin log never holds the name, email or LMS identifier of the person it is about."""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.apps import apps as global_apps
from django.contrib import admin
from django.contrib.admin.models import CHANGE, DELETION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db.models import DateField, DateTimeField, ForeignKey, Model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.admin_log import NamelessLogAdminMixin
from engage.events.models import Event, EventInterest, Registration
from engage.identity.models import LoginProvider, ProviderAccount
from engage.organizations.models import Follow, Membership, Organization

MIGRATION_MODULE = "engage.audit.migrations.0002_remove_names_from_admin_log"
NAME = "Pat Student"
EMAIL = "pat.student@example.edu"
LMS_USERNAME = "pat_on_the_lms"


def _run_migration() -> None:
    """Run the migration's callable against the current models."""
    importlib.import_module(MIGRATION_MODULE).remove_names_from_admin_log(global_apps, None)


@pytest.fixture
def club(admin_user: User) -> Organization:
    """A club with one upcoming event."""
    return Organization.objects.create(slug="log-club", name="Log Club", created_by=admin_user)


@pytest.fixture
def event(club: Organization, admin_user: User) -> Event:
    """An upcoming event of the club."""
    starts_at = timezone.now() + timedelta(days=5)
    return Event.objects.create(
        organization=club,
        creator=admin_user,
        title="Log Night",
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=1),
        status=Event.Status.PUBLISHED,
    )


def _edit_everything(client: Client, user: User, club: Organization, event: Event) -> set[str]:
    """Edit and delete the person's records through the admin, as staff would.

    Args:
        client: A client signed in as a superuser.
        user: The person whose records change.
        club: The club they belong to and follow.
        event: The event they registered for and bookmarked.

    Returns:
        The ids of the records that the admin must have logged.
    """
    membership = Membership.objects.create(
        organization=club, user=user, state=Membership.State.ACTIVE
    )
    registration = Registration.objects.create(event=event, user=user)
    provider = LoginProvider.objects.get_or_create(
        name="Campus LMS",
        defaults={
            "kind": "openedx",
            "base_url": "https://lms.example.edu",
            "client_id": "engage",
            "client_secret_env": "TEST_LOGIN_PROVIDER_SECRET",
        },
    )[0]
    account = ProviderAccount.objects.create(
        provider=provider, user=user, external_user_id=str(uuid4()), username=LMS_USERNAME
    )
    follow = Follow.objects.create(organization=club, user=user)
    interest = EventInterest.objects.create(event=event, user=user)
    second_event = Event.objects.create(
        organization=club,
        creator=event.creator,
        title="Second",
        starts_at=event.starts_at,
        ends_at=event.ends_at,
    )
    second_interest = EventInterest.objects.create(event=second_event, user=user)

    def change(name: str, record: Model, data: dict[str, Any]) -> None:
        url = reverse(f"admin:{name}_change", args=[record.pk])
        response = client.post(url, data)
        assert response.status_code == 302, response.context["errors"]

    change(
        "accounts_user",
        user,
        {"email": user.email, "display_name": user.display_name, "is_active": "on"},
    )
    change(
        "organizations_membership",
        membership,
        {
            "organization": str(club.pk),
            "user": str(user.pk),
            "role": Membership.Role.OFFICER,
            "state": Membership.State.ACTIVE,
            "officer_title": "Treasurer",
        },
    )
    change("events_registration", registration, {"status": Registration.Status.CANCELLED})
    change("identity_provideraccount", account, {"username": f"{LMS_USERNAME}_2"})
    client.post(reverse("admin:organizations_follow_delete", args=[follow.pk]), {"post": "yes"})
    # Several records at once are logged in bulk, which skips save() and its signals.
    client.post(
        reverse("admin:events_eventinterest_changelist"),
        {
            "action": "delete_selected",
            "_selected_action": [str(interest.pk), str(second_interest.pk)],
            "post": "yes",
        },
    )
    return {
        str(record_pk)
        for record_pk in (
            user.pk,
            membership.pk,
            registration.pk,
            account.pk,
            follow.pk,
            interest.pk,
            second_interest.pk,
        )
    }


def _log_rows() -> list[tuple[Any, ...]]:
    """Return the text columns of every log entry, oldest first."""
    return list(
        LogEntry.objects.order_by("pk").values_list(
            "content_type__model", "object_id", "object_repr", "change_message"
        )
    )


@pytest.mark.django_db
def test_an_erased_person_is_nowhere_in_the_admin_log(
    admin_client: Client, club: Organization, event: Event
) -> None:
    pat = User.objects.create_user(email=EMAIL, display_name=NAME)
    namesake = User.objects.create_user(email="other.pat@example.edu", display_name=NAME)
    edited = _edit_everything(admin_client, pat, club, event)
    namesake_edited = _edit_everything(admin_client, namesake, club, event)
    before = _log_rows()
    assert {row[1] for row in before} == edited | namesake_edited

    erase_user(pat, reason="gdpr_test")

    # Nothing names either person, and every entry still says which record it is about.
    assert _log_rows() == before
    for text in (NAME, EMAIL, "other.pat@example.edu", LMS_USERNAME):
        assert text not in str(before)
    assert ("user", str(pat.pk), f"user {pat.pk}") in {row[:3] for row in before}
    namesake.refresh_from_db()
    assert namesake.display_name == NAME


@pytest.mark.django_db
def test_the_migration_clears_old_entries_and_leaves_other_records_alone(
    admin_user: User, admin_client: Client, club: Organization, event: Event
) -> None:
    pat = User.objects.create_user(email=EMAIL, display_name=NAME)
    _edit_everything(admin_client, pat, club, event)
    written_now = _log_rows()

    def old_entry(app_label: str, model: str, object_id: str, text: str, flag: int) -> LogEntry:
        return LogEntry.objects.create(
            user=admin_user,
            content_type=ContentType.objects.get_by_natural_key(app_label, model),
            object_id=object_id,
            object_repr=text,
            action_flag=flag,
            change_message='[{"changed": {"fields": ["State"]}}]',
        )

    gone = str(uuid4())
    old = {
        old_entry("accounts", "user", str(pat.pk), EMAIL, CHANGE).pk: f"user {pat.pk}",
        # The record no longer exists, so only the entry itself says what it was.
        old_entry("organizations", "follow", gone, f"{NAME} follows Go", DELETION).pk: (
            f"follow {gone}"
        ),
        old_entry("lti", "pendinglaunch", gone, "Pending launch for LMS (77)", DELETION).pk: (
            f"pending launch {gone}"
        ),
        # This text used to hold the rating that the student gave.
        old_entry("feedback", "eventfeedback", gone, "Feedback 1 for event 77", DELETION).pk: (
            f"event feedback {gone}"
        ),
        # A club that carries the same name is not about the person.
        old_entry("organizations", "organization", gone, f"{NAME} Fan Club", CHANGE).pk: (
            f"{NAME} Fan Club"
        ),
    }
    erase_user(pat, reason="gdpr_test")

    _run_migration()
    _run_migration()

    assert _log_rows()[: len(written_now)] == written_now
    stored = dict(LogEntry.objects.filter(pk__in=old).values_list("pk", "object_repr"))
    assert stored == old


def _sample(model: type[Model], depth: int = 0) -> Model:
    """Build an unsaved record of a model whose people carry the names this file looks for.

    Args:
        model: The model to build.
        depth: How many foreign keys were followed to get here.

    Returns:
        The unsaved record, with its foreign keys filled in too.
    """
    values: dict[str, Any] = {}
    marks = {"display_name": NAME, "email": EMAIL, "username": LMS_USERNAME, "subject": EMAIL}
    for field in model._meta.concrete_fields:
        if isinstance(field, ForeignKey):
            if depth < 4:
                values[field.name] = _sample(field.related_model, depth + 1)
        elif field.name in marks:
            values[field.name] = marks[field.name]
        elif isinstance(field, DateTimeField):
            # A closed account shows as a former member, so the sample stays open.
            values[field.name] = None if field.null else timezone.now()
        elif isinstance(field, DateField):
            values[field.name] = timezone.now().date()
    return model(**values)


def _names_a_person(model: type[Model]) -> bool:
    """Say whether the text of a model's records holds a person's name or identifier."""
    text = str(_sample(model))
    return any(mark in text for mark in (NAME, EMAIL, LMS_USERNAME))


def test_every_admin_whose_records_name_a_person_logs_ids_only() -> None:
    """A new admin for such a model fails here until it uses the mixin."""
    naming = {model for model in admin.site._registry if _names_a_person(model)}
    unprotected = {
        model._meta.label
        for model in naming
        if not isinstance(admin.site._registry[model], NamelessLogAdminMixin)
    }
    assert unprotected == set()
    assert {User, Membership, Follow, Registration, ProviderAccount} <= naming
    # An inline is logged by name in the change message of its parent, which the mixin cannot see.
    inlines = [inline.model for site in admin.site._registry.values() for inline in site.inlines]
    assert [model._meta.label for model in inlines if _names_a_person(model)] == []
