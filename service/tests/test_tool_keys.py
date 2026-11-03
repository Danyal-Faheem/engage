"""Tests for LTI 1.3 ToolKey model, key rotation, JWKS endpoint, and signature verification."""

from __future__ import annotations

from datetime import timedelta

import jwt
import pytest
from django.contrib.admin.sites import AdminSite
from django.core.management import call_command
from django.test import Client, RequestFactory
from django.utils import timezone

from engage.lti.admin import ToolKeyAdmin
from engage.lti.models import ToolKey
from engage.lti.tool_keys import (
    MissingToolKeyError,
    active_and_recent_public_jwks,
    generate_tool_key_pair,
    get_active_tool_key,
    rotate_tool_key,
)


@pytest.mark.django_db
def test_get_active_tool_key_without_a_key_raises_missing_key_error() -> None:
    """With no active key, signing gets a typed error that names the bootstrap command."""
    with pytest.raises(MissingToolKeyError, match="engage_rotate_tool_key --if-missing"):
        get_active_tool_key()


@pytest.mark.django_db
def test_generate_tool_key_pair_structure() -> None:
    pem, jwk = generate_tool_key_pair(kid="test-kid-123")
    assert pem.startswith("-----BEGIN PRIVATE KEY-----")
    assert pem.rstrip().endswith("-----END PRIVATE KEY-----")
    assert jwk["kid"] == "test-kid-123"
    assert jwk["kty"] == "RSA"
    assert jwk["alg"] == "RS256"
    assert jwk["use"] == "sig"
    assert "n" in jwk and len(jwk["n"]) > 50
    assert "e" in jwk and len(jwk["e"]) > 0


@pytest.mark.django_db
def test_rotate_tool_key_atomic_and_if_missing() -> None:
    # Initial rotation creates active key
    key1 = rotate_tool_key()
    assert key1 is not None
    assert key1.is_active
    assert key1.activated_at is not None
    assert key1.retired_at is None
    assert get_active_tool_key().pk == key1.pk

    # --if-missing does not rotate when active exists
    res = rotate_tool_key(if_missing=True)
    assert res is None
    assert ToolKey.objects.count() == 1
    assert get_active_tool_key().pk == key1.pk

    # Force rotation retires old and activates new
    key2 = rotate_tool_key()
    assert key2 is not None
    assert key2.pk != key1.pk
    key1.refresh_from_db()
    assert key1.retired_at is not None
    assert not key1.is_active
    assert key2.is_active
    assert get_active_tool_key().pk == key2.pk

    # Only one key is active in database
    active_keys = ToolKey.objects.filter(is_active=True)
    assert active_keys.count() == 1


@pytest.mark.django_db
def test_rotate_tool_key_management_command(capsys: pytest.CaptureFixture[str]) -> None:
    call_command("engage_rotate_tool_key")
    captured = capsys.readouterr()
    assert "Activated new LTI tool key" in captured.out
    assert ToolKey.objects.count() == 1

    call_command("engage_rotate_tool_key", "--if-missing")
    captured2 = capsys.readouterr()
    assert "Active LTI tool key already exists" in captured2.out
    assert ToolKey.objects.count() == 1


@pytest.mark.django_db
def test_private_key_not_exposed_in_str_repr_or_admin() -> None:
    key = rotate_tool_key()
    assert key is not None
    str_repr = str(key)
    repr_str = repr(key)

    assert "PRIVATE KEY" not in str_repr
    assert key.private_key_pem not in str_repr
    assert "PRIVATE KEY" not in repr_str
    assert key.private_key_pem not in repr_str

    admin = ToolKeyAdmin(ToolKey, AdminSite())
    assert "private_key_pem" in (admin.exclude or ())
    request = RequestFactory().get("/admin/lti/toolkey/add/")
    form_cls = admin.get_form(request)
    form = form_cls()
    assert "private_key_pem" not in form.fields


@pytest.mark.django_db
def test_jwks_endpoint_headers_and_payload(client: Client) -> None:
    key = rotate_tool_key()
    assert key is not None

    response = client.get("/lti/jwks/")
    assert response.status_code == 200
    assert response["Cache-Control"] == "public, max-age=300"
    data = response.json()
    assert "keys" in data
    assert len(data["keys"]) == 1
    jwk = data["keys"][0]
    assert jwk["kid"] == key.kid
    assert jwk["kty"] == "RSA"
    assert jwk["alg"] == "RS256"


@pytest.mark.django_db
def test_jwks_retention_window_seven_days() -> None:
    now = timezone.now()

    # Key 1: retired 6 days ago (should be included)
    pem1, jwk1 = generate_tool_key_pair(kid="kid-6days")
    ToolKey.objects.create(
        kid="kid-6days",
        private_key_pem=pem1,
        public_jwk=jwk1,
        is_active=False,
        activated_at=now - timedelta(days=10),
        retired_at=now - timedelta(days=6),
    )

    # Key 2: retired 8 days ago (should be dropped)
    pem2, jwk2 = generate_tool_key_pair(kid="kid-8days")
    ToolKey.objects.create(
        kid="kid-8days",
        private_key_pem=pem2,
        public_jwk=jwk2,
        is_active=False,
        activated_at=now - timedelta(days=20),
        retired_at=now - timedelta(days=8),
    )

    # Key 3: active
    pem3, jwk3 = generate_tool_key_pair(kid="kid-active")
    ToolKey.objects.create(
        kid="kid-active",
        private_key_pem=pem3,
        public_jwk=jwk3,
        is_active=True,
        activated_at=now - timedelta(days=6),
        retired_at=None,
    )

    jwks = active_and_recent_public_jwks(now=now)
    kids = [k["kid"] for k in jwks]
    assert "kid-active" in kids
    assert "kid-6days" in kids
    assert "kid-8days" not in kids


@pytest.mark.django_db
def test_jwt_signed_with_active_key_verifies_against_jwks(client: Client) -> None:
    key = rotate_tool_key()
    assert key is not None

    payload = {
        "sub": "user-123",
        "aud": "test-aud",
        "iss": "test-iss",
        "iat": int(timezone.now().timestamp()),
    }
    token = jwt.encode(
        payload,
        key.private_key_pem,
        algorithm="RS256",
        headers={"kid": key.kid, "alg": "RS256", "typ": "JWT"},
    )

    res = client.get("/lti/jwks/")
    assert res.status_code == 200
    jwks = res.json()["keys"]
    matched_jwk = next((j for j in jwks if j["kid"] == key.kid), None)
    assert matched_jwk is not None

    from jwt.algorithms import RSAAlgorithm

    public_key = RSAAlgorithm.from_jwk(matched_jwk)
    decoded = jwt.decode(token, public_key, algorithms=["RS256"], audience="test-aud")
    assert decoded["sub"] == "user-123"


@pytest.mark.django_db
def test_tool_key_single_active_constraint_enforced() -> None:
    from django.db.utils import IntegrityError

    pem1, jwk1 = generate_tool_key_pair(kid="kid-1")
    ToolKey.objects.create(
        kid="kid-1",
        private_key_pem=pem1,
        public_jwk=jwk1,
        is_active=True,
    )

    pem2, jwk2 = generate_tool_key_pair(kid="kid-2")
    with pytest.raises(IntegrityError):
        ToolKey.objects.create(
            kid="kid-2",
            private_key_pem=pem2,
            public_jwk=jwk2,
            is_active=True,
        )


@pytest.mark.django_db
def test_tool_key_admin_cannot_add_change_or_delete_keys() -> None:
    """Admin is view-only, so no operator can deactivate or delete the active signing key."""
    key = rotate_tool_key()
    assert key is not None
    admin = ToolKeyAdmin(ToolKey, AdminSite())
    request = RequestFactory().get("/admin/lti/toolkey/")

    assert not admin.has_add_permission(request)
    assert not admin.has_change_permission(request, key)
    assert not admin.has_delete_permission(request, key)


@pytest.mark.django_db(transaction=True)
def test_migration_0005_keeps_retired_keys_inactive() -> None:
    """Upgrading a database with a retired key keeps it inactive and the constraint holds."""
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    before = [("lti", "0004_pendinglaunch_deep_linking_and_more")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    try:
        old_tool_key = executor.loader.project_state(before).apps.get_model("lti", "ToolKey")
        now = timezone.now()
        old_tool_key.objects.create(
            kid="retired-kid",
            private_key_pem="unused",
            public_jwk={"kid": "retired-kid"},
            activated_at=now - timedelta(days=2),
            retired_at=now - timedelta(days=1),
        )
        old_tool_key.objects.create(
            kid="live-kid",
            private_key_pem="unused",
            public_jwk={"kid": "live-kid"},
            activated_at=now,
        )
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())

    assert ToolKey.objects.get(kid="live-kid").is_active is True
    assert ToolKey.objects.get(kid="retired-kid").is_active is False
    assert ToolKey.objects.filter(is_active=True).count() == 1
    ToolKey.objects.all().delete()
