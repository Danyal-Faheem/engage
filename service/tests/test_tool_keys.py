"""Tests for LTI 1.3 ToolKey model, key rotation, JWKS endpoint, and signature verification."""

from __future__ import annotations

import contextlib
import io
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from django.contrib.admin.sites import AdminSite
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, RequestFactory
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage import secret_store
from engage.lti.admin import ToolKeyAdmin
from engage.lti.advantage import build_client_assertion
from engage.lti.deep_linking import sign_deep_linking_response
from engage.lti.models import DeepLinkSession, LTIDeployment, LTIRegistration, ToolKey
from engage.lti.tool_keys import (
    MissingToolKeyError,
    UnreadableToolKeyError,
    active_and_recent_public_jwks,
    generate_tool_key_pair,
    get_active_tool_key,
    rotate_tool_key,
    signing_key,
)

BEFORE_ENCRYPTION = [("lti", "0017_eventlineitem_resource_link_uniqueness")]
ENCRYPTED = [("lti", "0018_encrypt_tool_keys")]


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
    assert key.private_key_encrypted not in str_repr
    assert "PRIVATE KEY" not in repr_str
    assert key.private_key_encrypted not in repr_str

    admin = ToolKeyAdmin(ToolKey, AdminSite())
    assert "private_key_encrypted" in (admin.exclude or ())
    request = RequestFactory().get("/admin/lti/toolkey/add/")
    form_cls = admin.get_form(request)
    form = form_cls()
    assert "private_key_encrypted" not in form.fields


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
        private_key_encrypted=secret_store.encrypt(pem1),
        public_jwk=jwk1,
        is_active=False,
        activated_at=now - timedelta(days=10),
        retired_at=now - timedelta(days=6),
    )

    # Key 2: retired 8 days ago (should be dropped)
    pem2, jwk2 = generate_tool_key_pair(kid="kid-8days")
    ToolKey.objects.create(
        kid="kid-8days",
        private_key_encrypted=secret_store.encrypt(pem2),
        public_jwk=jwk2,
        is_active=False,
        activated_at=now - timedelta(days=20),
        retired_at=now - timedelta(days=8),
    )

    # Key 3: active
    pem3, jwk3 = generate_tool_key_pair(kid="kid-active")
    ToolKey.objects.create(
        kid="kid-active",
        private_key_encrypted=secret_store.encrypt(pem3),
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
        signing_key(key),
        algorithm="RS256",
        headers={"kid": key.kid, "alg": "RS256", "typ": "JWT"},
    )

    res = client.get("/lti/jwks/")
    assert res.status_code == 200
    jwks = res.json()["keys"]
    matched_jwk = next((j for j in jwks if j["kid"] == key.kid), None)
    assert matched_jwk is not None

    public_key = RSAAlgorithm.from_jwk(matched_jwk)
    decoded = jwt.decode(token, public_key, algorithms=["RS256"], audience="test-aud")
    assert decoded["sub"] == "user-123"


@pytest.mark.django_db
def test_tool_key_single_active_constraint_enforced() -> None:
    from django.db.utils import IntegrityError

    pem1, jwk1 = generate_tool_key_pair(kid="kid-1")
    ToolKey.objects.create(
        kid="kid-1",
        private_key_encrypted=secret_store.encrypt(pem1),
        public_jwk=jwk1,
        is_active=True,
    )

    pem2, jwk2 = generate_tool_key_pair(kid="kid-2")
    with pytest.raises(IntegrityError):
        ToolKey.objects.create(
            kid="kid-2",
            private_key_encrypted=secret_store.encrypt(pem2),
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


@pytest.mark.django_db
def test_private_key_is_stored_encrypted_and_blanked_when_retired() -> None:
    """The active key is ciphertext that still signs; retiring it keeps only its public half."""
    first = rotate_tool_key()
    assert first is not None
    first.refresh_from_db()
    assert "PRIVATE KEY" not in first.private_key_encrypted
    assert "PRIVATE KEY" in secret_store.decrypt(first.private_key_encrypted)

    second = rotate_tool_key()
    assert second is not None
    first.refresh_from_db()
    assert first.private_key_encrypted == ""
    with pytest.raises(UnreadableToolKeyError):
        signing_key(first)
    assert {jwk["kid"] for jwk in active_and_recent_public_jwks()} == {first.kid, second.kid}


@pytest.mark.django_db
@pytest.mark.parametrize("keys", [(), ("not-a-fernet-key",)], ids=["missing", "invalid"])
def test_rotation_without_a_usable_secrets_key_keeps_the_current_key(
    settings: Any, keys: tuple[str, ...]
) -> None:
    """Rotation refuses rather than store a plain key, and the active key is left as it was."""
    current = rotate_tool_key()
    assert current is not None
    stored = current.private_key_encrypted
    settings.ENGAGE_SECRETS_KEYS = keys

    call_command("engage_rotate_tool_key", "--if-missing")
    with pytest.raises(CommandError, match="ENGAGE_SECRETS_KEY") as error:
        call_command("engage_rotate_tool_key")

    assert "PRIVATE KEY" not in str(error.value)
    current.refresh_from_db()
    assert current.is_active
    assert current.private_key_encrypted == stored
    assert ToolKey.objects.count() == 1


@pytest.mark.django_db
def test_rotation_replaces_a_key_that_cannot_be_decrypted(settings: Any, client: Client) -> None:
    """After ENGAGE_SECRETS_KEY is lost, JWKS still answers and rotation restores signing."""
    lost = rotate_tool_key()
    assert lost is not None
    settings.ENGAGE_SECRETS_KEYS = (secret_store.generate_key(),)

    with pytest.raises(UnreadableToolKeyError, match="engage_rotate_tool_key") as error:
        signing_key(get_active_tool_key())
    assert lost.private_key_encrypted not in str(error.value)
    assert [jwk["kid"] for jwk in client.get("/lti/jwks/").json()["keys"]] == [lost.kid]

    replacement = rotate_tool_key()
    assert replacement is not None
    assert signing_key(get_active_tool_key()).key_size == 2048


@pytest.mark.django_db
@pytest.mark.parametrize("signer", ["client_assertion", "deep_linking"])
def test_a_failed_signature_leaves_no_private_key_text_in_the_traceback(
    settings: Any, monkeypatch: pytest.MonkeyPatch, signer: str
) -> None:
    """Error reports show the local variables of each frame, so none may hold the PEM text."""
    key = rotate_tool_key()
    assert key is not None
    pem_line = secret_store.decrypt(key.private_key_encrypted).splitlines()[1]
    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu"

    def fail(payload: dict[str, Any], signing_material: object, **options: object) -> str:
        raise RuntimeError("signing failed")

    monkeypatch.setattr(jwt, "encode", fail)
    registration = LTIRegistration(
        client_id="c", issuer="https://lms.example.edu", auth_token_url="https://lms.example.edu/t"
    )
    with pytest.raises(RuntimeError, match="signing failed") as error:
        if signer == "client_assertion":
            build_client_assertion(registration)
        else:
            deployment = LTIDeployment(registration=registration, deployment_id="1")
            session = DeepLinkSession(registration=registration, deployment=deployment)
            sign_deep_linking_response(session, [])

    # The first frame is this test, which holds the PEM text itself.
    frames = [frame for frame, _line in traceback.walk_tb(error.tb)][1:]
    assert len(frames) >= 2
    assert not [frame for frame in frames if pem_line in repr(frame.f_locals)]


@pytest.fixture
def migrate_lti(transactional_db: None) -> Iterator[Callable[[list[tuple[str, str]]], Any]]:
    """Move the lti app between migrations, and return to the latest one after the test.

    Returns:
        A function that migrates to the given state and returns its historical ToolKey model.
    """

    def migrate(targets: list[tuple[str, str]]) -> Any:
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        state = MigrationExecutor(connection).loader.project_state(targets)
        return state.apps.get_model("lti", "ToolKey")

    yield migrate
    # Emptied first, so the way forward needs no secrets key whatever the test left behind.
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM lti_toolkey")
    latest = MigrationExecutor(connection)
    latest.migrate(latest.loader.graph.leaf_nodes())


def _add_plain_keys(model: Any) -> tuple[str, dict[str, str]]:
    """Store what the previous release holds: one active and two retired keys, all plain PEM.

    Args:
        model: Historical ToolKey model from before the encryption migration.

    Returns:
        The PEM and public JWK of the active key.
    """
    now = timezone.now()
    for kid, age in (("retired-new", 2), ("retired-old", 40)):
        pem, jwk = generate_tool_key_pair(kid=kid)
        model.objects.create(
            kid=kid,
            private_key_pem=pem,
            public_jwk=jwk,
            is_active=False,
            activated_at=now - timedelta(days=age + 1),
            retired_at=now - timedelta(days=age),
        )
    pem, jwk = generate_tool_key_pair(kid="live")
    model.objects.create(
        kid="live", private_key_pem=pem, public_jwk=jwk, is_active=True, activated_at=now
    )
    return pem, jwk


def test_migration_encrypts_the_active_key_and_goes_back_and_forward(
    migrate_lti: Callable[[list[tuple[str, str]]], Any],
) -> None:
    """The active key survives a round trip, retired private halves do not, and it still signs."""
    old_model = migrate_lti(BEFORE_ENCRYPTION)
    pem, jwk = _add_plain_keys(old_model)

    def assert_encrypted() -> None:
        stored = dict(ToolKey.objects.values_list("kid", "private_key_encrypted"))
        assert stored["retired-new"] == stored["retired-old"] == ""
        assert "PRIVATE KEY" not in stored["live"]
        assert secret_store.decrypt(stored["live"]) == pem
        token = jwt.encode({"sub": "s"}, signing_key(get_active_tool_key()), algorithm="RS256")
        assert jwt.decode(token, RSAAlgorithm.from_jwk(jwk), algorithms=["RS256"]) == {"sub": "s"}
        assert {k["kid"] for k in active_and_recent_public_jwks()} == {"live", "retired-new"}

    migrate_lti(ENCRYPTED)
    assert_encrypted()

    old_model = migrate_lti(BEFORE_ENCRYPTION)
    assert dict(old_model.objects.values_list("kid", "private_key_pem")) == {
        "live": pem,
        "retired-new": "",
        "retired-old": "",
    }

    migrate_lti(ENCRYPTED)
    assert_encrypted()


@pytest.mark.parametrize("keys", [(), ("not-a-fernet-key",)], ids=["missing", "invalid"])
def test_migration_changes_nothing_without_a_usable_secrets_key(
    settings: Any, migrate_lti: Callable[[list[tuple[str, str]]], Any], keys: tuple[str, ...]
) -> None:
    """With a key to encrypt and no way to do it, the previous release's table stays intact."""
    old_model = migrate_lti(BEFORE_ENCRYPTION)
    _add_plain_keys(old_model)
    before = list(old_model.objects.order_by("kid").values())
    settings.ENGAGE_SECRETS_KEYS = keys

    with pytest.raises(RuntimeError, match="Upgrade stopped.*ENGAGE_SECRETS_KEY") as error:
        migrate_lti(ENCRYPTED)

    assert "BEGIN" not in str(error.value)
    assert list(old_model.objects.order_by("kid").values()) == before
    assert ENCRYPTED[0] not in MigrationRecorder(connection).applied_migrations()


def test_migration_back_changes_nothing_with_the_wrong_secrets_key(
    settings: Any, migrate_lti: Callable[[list[tuple[str, str]]], Any]
) -> None:
    """Going back needs the key that encrypted the row, and says so before changing the table."""
    _add_plain_keys(migrate_lti(BEFORE_ENCRYPTION))
    migrate_lti(ENCRYPTED)
    before = list(ToolKey.objects.order_by("kid").values())
    settings.ENGAGE_SECRETS_KEYS = (secret_store.generate_key(),)

    with pytest.raises(RuntimeError, match="Rollback stopped"):
        migrate_lti(BEFORE_ENCRYPTION)

    assert list(ToolKey.objects.order_by("kid").values()) == before
    assert ENCRYPTED[0] in MigrationRecorder(connection).applied_migrations()


def test_migration_of_an_empty_table_needs_no_secrets_key(
    settings: Any, migrate_lti: Callable[[list[tuple[str, str]]], Any]
) -> None:
    """A fresh install migrates both ways before ENGAGE_SECRETS_KEY is set."""
    settings.ENGAGE_SECRETS_KEYS = ()
    migrate_lti(BEFORE_ENCRYPTION)
    migrate_lti(ENCRYPTED)
    assert not ToolKey.objects.exists()


def _wait_until_another_session_is_blocked() -> None:
    """Return once some session waits for a lock, so two transactions really overlap.

    Raises:
        TimeoutError: If nothing waits for a lock within ten seconds.
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            if cursor.fetchone()[0]:
                return
        time.sleep(0.02)
    raise TimeoutError("no session waited for a lock")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("key_exists", [True, False], ids=["rotation", "first key"])
@pytest.mark.parametrize("if_missing", [False, True], ids=["plain", "if-missing"])
def test_concurrent_rotations_leave_one_active_key(
    race: Callable[..., list[BaseException | None]], key_exists: bool, if_missing: bool
) -> None:
    """The rotation that loses reports it, or counts the winner's key as already there."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    if key_exists:
        rotate_tool_key()
    both_generating = threading.Barrier(2)
    first_holds_the_lock = threading.Event()

    def slow_key_pair(kid: str) -> tuple[str, dict[str, str]]:
        if not key_exists:
            both_generating.wait(timeout=10)
        elif not first_holds_the_lock.is_set():
            first_holds_the_lock.set()
            _wait_until_another_session_is_blocked()
        return generate_tool_key_pair(kid=kid)

    first_out, second_out = io.StringIO(), io.StringIO()

    def first() -> None:
        # With an active key, --if-missing alone would skip at once and never race.
        call_command(
            "engage_rotate_tool_key", if_missing=if_missing and not key_exists, stdout=first_out
        )

    def second() -> None:
        if key_exists:
            assert first_holds_the_lock.wait(timeout=10)
        call_command("engage_rotate_tool_key", if_missing=if_missing, stdout=second_out)

    with patch("engage.lti.tool_keys.generate_tool_key_pair", side_effect=slow_key_pair):
        outcomes = race(first, second)

    active = ToolKey.objects.get(is_active=True)
    assert secret_store.decrypt(active.private_key_encrypted).startswith("-----BEGIN PRIVATE KEY")
    assert not ToolKey.objects.filter(is_active=False).exclude(private_key_encrypted="").exists()
    assert ToolKey.objects.count() == (2 if key_exists else 1)
    output = first_out.getvalue() + second_out.getvalue()
    assert f"Activated new LTI tool key: kid={active.kid}" in output
    if if_missing:
        assert outcomes == [None, None]
        assert "Active LTI tool key already exists" in output
    else:
        [error] = [outcome for outcome in outcomes if outcome is not None]
        assert isinstance(error, CommandError)
        assert "Another rotation finished first" in str(error)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["rotation", "re-encryption"])
def test_rotation_racing_reencryption_keeps_the_active_key_readable(
    race: Callable[..., list[BaseException | None]], settings: Any, first: str
) -> None:
    """Whichever locks the key first, the new secrets key alone reads the active key after."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    [old_secret] = settings.ENGAGE_SECRETS_KEYS
    new_secret = secret_store.generate_key()
    old_key = rotate_tool_key()
    assert old_key is not None
    settings.ENGAGE_SECRETS_KEYS = (new_secret, old_secret)
    first_holds_the_lock = threading.Event()

    def hold(name: str) -> None:
        if name == first:
            first_holds_the_lock.set()
            _wait_until_another_session_is_blocked()

    def slow_key_pair(kid: str) -> tuple[str, dict[str, str]]:
        hold("rotation")
        return generate_tool_key_pair(kid=kid)

    def slow_reencrypt(token: str) -> str:
        hold("re-encryption")
        return secret_store.reencrypt(token)

    def run(name: str, command: str) -> None:
        if name != first:
            assert first_holds_the_lock.wait(timeout=10)
        call_command(command, stdout=io.StringIO())

    with (
        patch("engage.lti.tool_keys.generate_tool_key_pair", side_effect=slow_key_pair),
        patch(
            "engage.accounts.management.commands.engage_reencrypt_secrets.reencrypt",
            side_effect=slow_reencrypt,
        ),
    ):
        outcomes = race(
            lambda: run("rotation", "engage_rotate_tool_key"),
            lambda: run("re-encryption", "engage_reencrypt_secrets"),
        )

    assert outcomes == [None, None]
    settings.ENGAGE_SECRETS_KEYS = (new_secret,)
    active = get_active_tool_key()
    assert active.kid != old_key.kid
    assert signing_key(active).key_size == 2048
    old_key.refresh_from_db()
    assert (old_key.is_active, old_key.private_key_encrypted) == (False, "")


def _doctor_output() -> str:
    """Run the doctor offline and return its report, whether or not it finds failures.

    Returns:
        Everything the command printed.
    """
    out = io.StringIO()
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics complete:" in out.getvalue()
    return out.getvalue()


@pytest.mark.django_db
def test_doctor_fails_on_a_signing_key_it_cannot_decrypt(settings: Any) -> None:
    """A wrong ENGAGE_SECRETS_KEY is itself valid, so only decrypting the key finds it."""
    key = rotate_tool_key()
    assert key is not None
    settings.ENGAGE_SECRETS_KEYS = (secret_store.generate_key(),)
    output = _doctor_output()
    assert f"[FAIL] LTI signing: LTI tool key {key.kid} cannot be decrypted" in output
    assert key.private_key_encrypted not in output


@pytest.mark.django_db
@pytest.mark.parametrize("is_active", [True, False], ids=["active", "retired"])
def test_doctor_fails_on_a_plain_signing_key_until_it_is_rotated(is_active: bool) -> None:
    """A PEM left in the column is reported without printing it, and rotation clears it."""
    if not is_active:
        rotate_tool_key()
    pem, jwk = generate_tool_key_pair(kid="plain")
    ToolKey.objects.create(
        kid="plain", private_key_encrypted=pem, public_jwk=jwk, is_active=is_active
    )
    output = _doctor_output()
    assert "[FAIL] LTI signing: an LTI tool key is stored without encryption" in output
    assert pem.splitlines()[1] not in output

    rotate_tool_key()
    assert not ToolKey.objects.filter(private_key_encrypted__contains="PRIVATE KEY").exists()
    assert "[OK]   An active LTI tool key exists and can sign." in _doctor_output()


def test_doctor_reports_a_stopped_encryption_migration_instead_of_crashing(
    migrate_lti: Callable[[list[tuple[str, str]]], Any],
) -> None:
    """An operator runs the doctor after the migration stops, when the new column is missing."""
    _add_plain_keys(migrate_lti(BEFORE_ENCRYPTION))
    output = _doctor_output()
    assert "lti.0018_encrypt_tool_keys" in output
    assert "[FAIL] LTI signing: the LTI tool key cannot be read. Apply the database" in output
