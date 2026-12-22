"""Every model says how it belongs to an institution. ``tenancy_classes.py`` explains how."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, get_args

import pytest
from django.apps import apps
from django.db import models
from django.db.models import F, UniqueConstraint

from engage.accounts.models import User
from tenancy_classes import MODELS_BEFORE_INSTITUTION, TENANCY, Tenancy, TenancyClass

TABLE = "service/tests/tenancy_classes.py"

# Models with no required owner yet. The list may only get shorter.
UNDECIDED_MODELS = frozenset(
    {
        "audit.AuditEvent",
        "badges.BadgeClass",
        "connectors.Connector",
        "connectors.Program",
        "lti.RegistrationInvite",
        "moderation.ContentReport",
        "notifications.OutboundEmail",
        "organizations.OrganizationApplication",
    }
)


def _engage_models() -> dict[str, type[models.Model]]:
    """Return every model in an Engage app by label.

    Django's automatic many-to-many tables are left out. They follow the model that declares them.
    """
    return {
        model._meta.label: model
        for config in apps.get_app_configs()
        if config.name.startswith("engage.")
        for model in config.get_models()
        if not model._meta.proxy
    }


def _required_foreign_key(model: type[models.Model], name: str) -> models.ForeignKey[Any, Any]:
    """Return a required foreign key or one-to-one field, or fail with the reason it is not one."""
    label = model._meta.label
    field = next((field for field in model._meta.fields if field.name == name), None)
    assert isinstance(field, models.ForeignKey), f"{label} has no foreign key named {name!r}"
    assert not field.null, f"{label}.{name} can be empty, so a row could have no owner"
    return field


def _check_entry(label: str, entry: Tenancy) -> None:
    """Fail when a model does not match the class its entry gives."""
    model = apps.get_model(label)
    if entry.kind == "chain":
        for name in entry.path.split("."):
            model = _required_foreign_key(model, name).related_model
        end = TENANCY[model._meta.label].kind
        assert end in {"root", "review"}, f"the path ends at {model._meta.label}, a {end} model"
    elif entry.kind == "user":
        target = _required_foreign_key(model, entry.path).related_model
        assert target is User, f"{label}.{entry.path} does not point to an account"
    elif entry.kind == "history":
        original = TENANCY[entry.path]
        assert original.kind != "history", f"{entry.path} is a history model too"
        assert entry.personal_data == original.personal_data, f"personal_data as in {entry.path}"
    else:
        assert entry.kind in get_args(TenancyClass), f"{entry.kind!r} is not a tenancy class"
        assert not entry.path, f"a {entry.kind} model has no path"
        assert (entry.kind == "identity") == (model is User), "only the account model is identity"
        assert not (entry.kind == "install" and entry.personal_data), (
            "an install model never holds personal data"
        )


def _expression_fields(expression: Any) -> list[str]:
    """Return the field names an expression reads, in order."""
    if isinstance(expression, F):
        return [expression.name]
    sources = [source for source in expression.get_source_expressions() if source is not None]
    return [name for source in sources for name in _expression_fields(source)]


def _unique_rules(model: type[models.Model]) -> dict[str, list[str]]:
    """Return every unique rule of a model as its name and its fields, conditional rules included.

    A primary key that the database or Django generates is left out. One with a meaning, such as a
    date, is a unique rule like any other.
    """
    rules: dict[str, list[str]] = {}
    for field in model._meta.fields:
        generated = isinstance(field, models.AutoField) or (
            isinstance(field, models.UUIDField) and field.has_default()
        )
        if field.unique and not (field.primary_key and generated):
            rules[field.name] = [field.name]
    for names in model._meta.unique_together:
        rules["_".join(names)] = list(names)
    for constraint in model._meta.constraints:
        if isinstance(constraint, UniqueConstraint):
            rules[constraint.name] = list(constraint.fields) or [
                name
                for expression in constraint.expressions
                for name in _expression_fields(expression)
            ]
    return rules


def _is_foreign_key(model: type[models.Model], name: str) -> bool:
    """Return whether a field links to another row."""
    return isinstance(model._meta.get_field(name), models.ForeignKey)


def _has_institution(model: type[models.Model]) -> bool:
    """Return whether a model has its own institution column."""
    return any(field.name == "institution" for field in model._meta.fields)


def _labels(kinds: Iterable[TenancyClass]) -> list[str]:
    """Return the labels of the models in the given classes."""
    return [label for label, entry in TENANCY.items() if entry.kind in kinds]


def _skip_until_institutions_exist() -> None:
    """Skip a check about the institution column while no root model has one."""
    if not any(_has_institution(apps.get_model(label)) for label in _labels(["root"])):
        pytest.skip("No root model has an institution foreign key yet. The first one starts this.")


def test_every_model_has_a_tenancy_class() -> None:
    """A model without an entry fails, and so does an entry without a model."""
    labels = _engage_models().keys()
    missing = [
        f"Model {label} has no tenancy class. Add it to {TABLE}, which explains the classes."
        for label in sorted(labels - TENANCY.keys())
    ]
    assert not missing, "\n".join(missing)
    stale = sorted(TENANCY.keys() - labels)
    assert not stale, f"{TABLE} names models that do not exist: {', '.join(stale)}"


@pytest.mark.parametrize("label", TENANCY)
def test_the_model_matches_its_class(label: str) -> None:
    """A chain reaches an owner through required keys, and a user model requires its person."""
    _check_entry(label, TENANCY[label])


def test_no_new_model_is_left_undecided() -> None:
    """The review class is closed, so a new model has to have an owner."""
    undecided = set(_labels(["review"]))
    new = sorted(undecided - UNDECIDED_MODELS)
    assert not new, f"review takes no new models. Give these an owner: {', '.join(new)}"
    decided = sorted(UNDECIDED_MODELS - undecided)
    assert not decided, f"Decided. Remove from UNDECIDED_MODELS: {', '.join(decided)}"


@pytest.mark.parametrize("label", TENANCY)
def test_installation_wide_unique_rules_are_declared(label: str) -> None:
    """A unique rule with no foreign key holds across every institution, so its entry lists it."""
    model = apps.get_model(label)
    entry = TENANCY[label]
    found = {
        name
        for name, fields in _unique_rules(model).items()
        if not any(_is_foreign_key(model, field) for field in fields)
    }
    declared = {*entry.install_unique, *entry.opaque_unique}
    assert found == declared, (
        f"{label}: list each of these in install_unique or opaque_unique in {TABLE}: "
        f"{sorted(found - declared)}. Remove these: {sorted(declared - found)}."
    )


def test_every_root_has_an_institution() -> None:
    """Once one root names its institution, all of them do."""
    _skip_until_institutions_exist()
    for label in _labels(["root"]):
        _required_foreign_key(apps.get_model(label), "institution")


def test_newer_models_carry_their_own_institution() -> None:
    """A model added after the institution column has one, and its unique rules start with it.

    A unique rule on one foreign key alone is allowed, because the row it points to already belongs
    to one institution.
    """
    _skip_until_institutions_exist()
    for label, entry in TENANCY.items():
        if label in MODELS_BEFORE_INSTITUTION or entry.kind in {"install", "history"}:
            continue
        model = apps.get_model(label)
        _required_foreign_key(model, "institution")
        for name, fields in _unique_rules(model).items():
            single_key = len(fields) == 1 and _is_foreign_key(model, fields[0])
            assert single_key or fields[0] == "institution", (
                f"{label}: the unique rule {name} must start with institution"
            )
