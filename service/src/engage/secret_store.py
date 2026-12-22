"""Encrypted storage for connector and login-provider secrets kept in the database.

The keys come from ``ENGAGE_SECRETS_KEY`` (one Fernet key, or a comma-separated list for
rotation: the first key encrypts, every key decrypts). A secret is never logged, returned by an
API or placed in a form by this module. A secret named by an environment variable always wins over
a stored one, so the environment-only way of working keeps working.
"""

from __future__ import annotations

import logging
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

logger = logging.getLogger(__name__)

CODE_KEY_MISSING = "secrets_key_missing"
CODE_KEY_INVALID = "secrets_key_invalid"
CODE_UNDECRYPTABLE = "secret_undecryptable"

# Staff choose the variable that holds an LMS secret, and Engage sends its value to an address that
# staff also choose. So a variable that holds one of Engage's own secrets is never used for that.
# A test fails when settings.py reads a new variable and nobody decided whether it belongs here.
BLOCKED_SECRET_ENV_PREFIXES: frozenset[str] = frozenset(
    {
        "DJANGO_",
        "DATABASE_",
        "POSTGRES_",
        "AWS_",
        "SECRET_KEY",
    }
)
BLOCKED_SECRET_ENV_VARS: frozenset[str] = frozenset(
    {
        "DJANGO_SECRET_KEY",
        "DATABASE_URL",
        "SECRET_KEY",
        "DJANGO_SETTINGS_MODULE",
        "EMAIL_HOST_PASSWORD",
        "EMAIL_HOST_USER",
        "ENGAGE_CACHE_URL",
        "ENGAGE_METRICS_TOKEN",
        "ENGAGE_SECRETS_KEY",
        "ENGAGE_SENTRY_DSN",
        "ENGAGE_VAPID_PRIVATE_KEY",
        # Not read by settings.py, but present in the environment of some installs. A proxy URL can
        # hold a password.
        "ALL_PROXY",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ENGAGE_DB_ADMIN_PASSWORD",
        "ENGAGE_DB_PASSWORD",
        "ENGAGE_EMAIL_HOST_PASSWORD",
        "ENGAGE_SECRET_KEY",
        "PGPASSWORD",
        "SENTRY_DSN",
    }
)


class SecretStoreError(Exception):
    """The secret store cannot encrypt or decrypt; the message never contains a secret."""

    def __init__(self, code: str, detail: str) -> None:
        """Create the error.

        Args:
            code: Stable machine-readable code.
            detail: Operator-facing explanation, free of secret values.
        """
        super().__init__(detail)
        self.code = code
        self.detail = detail


def configured_keys() -> list[str]:
    """Return the configured Fernet keys, newest first.

    Returns:
        The non-empty entries of ``settings.ENGAGE_SECRETS_KEYS``.
    """
    return [key for key in getattr(settings, "ENGAGE_SECRETS_KEYS", ()) if key]


def _cipher() -> MultiFernet:
    """Build the cipher from the configured keys.

    Returns:
        A ``MultiFernet`` that encrypts with the first key and decrypts with all of them.

    Raises:
        SecretStoreError: If no key is configured or one of them is not a valid Fernet key.
    """
    keys = configured_keys()
    if not keys:
        raise SecretStoreError(
            CODE_KEY_MISSING, "ENGAGE_SECRETS_KEY is not set, so secrets cannot be stored."
        )
    try:
        return MultiFernet([Fernet(key.encode("ascii")) for key in keys])
    except (ValueError, TypeError, UnicodeEncodeError):
        raise SecretStoreError(
            CODE_KEY_INVALID,
            "ENGAGE_SECRETS_KEY holds a value that is not a valid Fernet key "
            "(32 url-safe base64 bytes).",
        ) from None


def key_problem() -> SecretStoreError | None:
    """Report whether the secret store is usable.

    Returns:
        The reason it is not usable, or ``None`` when encryption works.
    """
    try:
        _cipher()
    except SecretStoreError as err:
        return err
    return None


def generate_key() -> str:
    """Create a new Fernet key for an operator to put in ``ENGAGE_SECRETS_KEY``.

    Returns:
        A url-safe base64 key.
    """
    return Fernet.generate_key().decode("ascii")


def encrypt(plain: str) -> str:
    """Encrypt a secret under the first configured key.

    Args:
        plain: The secret.

    Returns:
        The Fernet token as text.

    Raises:
        SecretStoreError: If no usable key is configured.
    """
    return _cipher().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    """Decrypt a stored secret with any configured key.

    Args:
        token: A value produced by ``encrypt``.

    Returns:
        The secret.

    Raises:
        SecretStoreError: If no usable key is configured or none of them opens the token.
    """
    try:
        return _cipher().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError):
        raise SecretStoreError(
            CODE_UNDECRYPTABLE, "A stored secret cannot be decrypted with the configured keys."
        ) from None


def reencrypt(token: str) -> str:
    """Re-encrypt a stored secret under the first key.

    Args:
        token: A value produced by ``encrypt`` under any configured key.

    Returns:
        A new token under the first key.

    Raises:
        SecretStoreError: If no usable key is configured or none of them opens the token.
    """
    try:
        return _cipher().rotate(token.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError):
        raise SecretStoreError(
            CODE_UNDECRYPTABLE, "A stored secret cannot be decrypted with the configured keys."
        ) from None


def is_blocked_secret_env(name: str) -> bool:
    """Say whether a variable belongs to Engage itself and must not serve as an LMS secret.

    Args:
        name: Environment variable name.

    Returns:
        True for the variables that hold Engage's own secrets.
    """
    upper_name = name.strip().upper()
    return upper_name in BLOCKED_SECRET_ENV_VARS or upper_name.startswith(
        tuple(BLOCKED_SECRET_ENV_PREFIXES)
    )


def describe_secret_source(env_name: str, encrypted: str) -> str:
    """Say where a secret would come from, for admin and doctor output.

    Args:
        env_name: Environment variable name, possibly blank.
        encrypted: Stored Fernet token, possibly blank.

    Returns:
        ``"blocked"`` when the variable belongs to Engage itself, ``"environment"`` when it is set
        and non-empty, ``"database"`` when a stored value exists, else ``"none"``.
    """
    if env_name and is_blocked_secret_env(env_name):
        return "blocked"
    if env_name and os.environ.get(env_name, "").strip():
        return "environment"
    return "database" if encrypted else "none"


def resolve_client_secret(env_name: str, encrypted: str, *, owner: str = "") -> str:
    """Resolve a client secret: the named environment variable first, else the stored value.

    Args:
        env_name: Environment variable name, possibly blank.
        encrypted: Stored Fernet token, possibly blank.
        owner: Row identifier for the log lines. Never a secret.

    Returns:
        The secret, or an empty string when none is available or it cannot be decrypted. A
        variable that belongs to Engage itself counts as unset, so a row saved before its name was
        refused cannot send it anywhere.
    """
    if env_name and is_blocked_secret_env(env_name):
        logger.warning(
            "Did not use %s as the secret of %s: it is one of Engage's own settings. Put the "
            "secret in its own variable and name that one.",
            env_name,
            owner or "a record",
        )
    elif env_name:
        value = os.environ.get(env_name, "")
        if value.strip():
            return value
    if not encrypted:
        return ""
    try:
        return decrypt(encrypted)
    except SecretStoreError as err:
        logger.warning("Stored secret unavailable for %s: %s", owner or "a record", err.code)
        return ""
