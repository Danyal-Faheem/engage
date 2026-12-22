"""Django settings for the Engage service."""

from __future__ import annotations

import ipaddress
import os
import stat
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ImproperlyConfigured

from engage.branding import DEFAULT_NAME, load_brand_settings
from engage.project.ratelimit import parse_rate

PACKAGE_DIR = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_BASE_DIR = _SOURCE_ROOT if (_SOURCE_ROOT / "manage.py").exists() else Path.cwd()
BASE_DIR = Path(os.environ.get("ENGAGE_BASE_DIR", _DEFAULT_BASE_DIR))
_FRONTEND_DIST = _SOURCE_ROOT.parent / "frontend" / "dist"


def _env(name: str, default: str = "") -> str:
    """Read a string environment variable with trimming.

    Args:
        name: Environment variable name.
        default: Value used when the variable is unset or empty. Compose passes a setting that the
            operator left out as an empty string.

    Returns:
        The trimmed environment variable string value.
    """
    return os.environ.get(name, "").strip() or default


def _env_bool(name: str, default: bool = False) -> bool:
    """Read a boolean environment variable.

    Args:
        name: Environment variable name.
        default: Default boolean value if not set.

    Returns:
        True if the environment variable represents a truthy flag, False otherwise.
    """
    value = _env(name)
    return default if not value else value.lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str) -> list[str]:
    """Read a comma-separated list of strings from an environment variable.

    Args:
        name: Environment variable name.
        default: Default comma-separated string if not set.

    Returns:
        A list of non-empty string items.
    """
    return [item.strip() for item in _env(name, default).split(",") if item.strip()]


DEBUG = _env_bool("DJANGO_DEBUG", False)
ENGAGE_INSECURE_LOCAL = _env_bool("ENGAGE_INSECURE_LOCAL", False)
_INSECURE_SECRET_KEYS = {
    "",
    "CHANGE_ME",
    "CHANGE_ME_generate_a_long_random_value",
    "local-development-only",
    "dev-only-insecure-secret-key-change-me",
}
SECRET_KEY = _env("DJANGO_SECRET_KEY")
if not DEBUG and (
    SECRET_KEY in _INSECURE_SECRET_KEYS or SECRET_KEY.upper().startswith("CHANGE_ME")
):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set to a unique secret when DJANGO_DEBUG is disabled"
    )
if not SECRET_KEY:
    if not (DEBUG and _env_bool("ENGAGE_ALLOW_INSECURE_DEV")):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set; a built-in dev key is used only when "
            "DJANGO_DEBUG=1 and ENGAGE_ALLOW_INSECURE_DEV=1"
        )
    SECRET_KEY = "dev-only-insecure-secret-key-change-me"
_raw_hosts = _env_list("APP_PUBLIC_HOSTS", "localhost,127.0.0.1")
ALLOWED_HOSTS = list(dict.fromkeys(_raw_hosts + ["localhost", "127.0.0.1"]))
CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS", "")
if not CSRF_TRUSTED_ORIGINS and ALLOWED_HOSTS:
    _schemes = ("http", "https") if (DEBUG or ENGAGE_INSECURE_LOCAL) else ("https",)
    _generated_origins: list[str] = []
    for _host in ALLOWED_HOSTS:
        _h = _host.strip()
        if not _h or "*" in _h or _h.startswith("."):
            continue
        _generated_origins.extend(f"{_scheme}://{_h}" for _scheme in _schemes)
    CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(_generated_origins))

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    "engage.accounts",
    "engage.identity",
    "engage.lti",
    "engage.organizations",
    "engage.events",
    "engage.imports",
    "engage.feedback",
    "engage.connectors",
    "engage.jobs",
    "engage.notifications",
    "engage.audit",
    "engage.moderation",
    "engage.reports",
    "engage.media",
    "engage.badges",
    "engage.integrations",
    "engage.health",
    "engage.api",
]

ENABLE_FAKE_OAUTH = _env_bool("ENGAGE_TEST_FAKE_OAUTH", False)
if ENABLE_FAKE_OAUTH:
    if not DEBUG:
        raise ImproperlyConfigured("ENGAGE_TEST_FAKE_OAUTH requires DJANGO_DEBUG=1")
    INSTALLED_APPS.append("engage.fake_oauth")

# Test-only LTI 1.3 platform. It signs real id_tokens, so it is refused outside DEBUG.
ENABLE_FAKE_LMS = _env_bool("ENGAGE_TEST_FAKE_LMS", False)
if ENABLE_FAKE_LMS:
    if not DEBUG:
        raise ImproperlyConfigured("ENGAGE_TEST_FAKE_LMS requires DJANGO_DEBUG=1")
    INSTALLED_APPS.append("engage.fake_lms")

# Test-only Canvas OAuth2 and REST v1 harness. Refused outside DEBUG.
ENABLE_FAKE_CANVAS = _env_bool("ENGAGE_TEST_FAKE_CANVAS", False)
if ENABLE_FAKE_CANVAS:
    if not DEBUG:
        raise ImproperlyConfigured("ENGAGE_TEST_FAKE_CANVAS requires DJANGO_DEBUG=1")
    INSTALLED_APPS.append("engage.fake_canvas")

# Test-only OIDC and SAML 2.0 Identity Provider harness. Refused outside DEBUG.
ENABLE_FAKE_SSO = _env_bool("ENGAGE_TEST_FAKE_SSO", False)
if ENABLE_FAKE_SSO:
    if not DEBUG:
        raise ImproperlyConfigured("ENGAGE_TEST_FAKE_SSO requires DJANGO_DEBUG=1")
    INSTALLED_APPS.append("engage.fake_sso")

# Demo mode: one-click sign-in as seeded demo people, for a local trial (compose.demo.yml). It
# signs in without a password, so it is refused outside DEBUG, which no production install uses.
ENGAGE_DEMO_MODE = _env_bool("ENGAGE_DEMO_MODE", False)
if ENGAGE_DEMO_MODE:
    if not DEBUG:
        raise ImproperlyConfigured("ENGAGE_DEMO_MODE requires DJANGO_DEBUG=1")
    INSTALLED_APPS.append("engage.demo")

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "engage.project.middleware.RequestObservabilityMiddleware",
    "engage.project.middleware.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "engage.project.urls"
# Built SPA folders (index.html + assets/), first match first. The checkout's frontend/dist
# outranks ENGAGE_SPA_DIR so `make frontend-build` takes effect under tutor dev, whose image
# bakes its SPA into ENGAGE_SPA_DIR. Folders without a built index.html are skipped.
_SPA_SEARCH_PATH: list[Path] = [_FRONTEND_DIST]
if _env("ENGAGE_SPA_DIR"):
    _SPA_SEARCH_PATH.append(Path(_env("ENGAGE_SPA_DIR")))
_SPA_SEARCH_PATH.append(PACKAGE_DIR / "spa")  # SPA embedded in the wheel by `make build`
_SPA_DIRS: list[Path] = [path for path in _SPA_SEARCH_PATH if (path / "index.html").is_file()][:1]
_TEMPLATE_DIRS: list[Path] = [*_SPA_DIRS, PACKAGE_DIR / "templates"]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": _TEMPLATE_DIRS,
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
WSGI_APPLICATION = "engage.project.wsgi.application"
ASGI_APPLICATION = "engage.project.asgi.application"


def _database_from_url() -> dict[str, object]:
    """Parse DATABASE_URL into a Django DATABASES settings dictionary.

    Returns:
        A dictionary configuration for Django's DATABASES setting.

    Raises:
        ImproperlyConfigured: If DATABASE_URL is missing in production or has an unsupported scheme.
    """
    database_url = _env("DATABASE_URL")
    if not database_url:
        if not DEBUG:
            raise ImproperlyConfigured(
                "DATABASE_URL must be set to a postgres:// or postgresql:// URL "
                "when DJANGO_DEBUG is disabled"
            )
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }

    parsed = urlparse(database_url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured("DATABASE_URL must use the postgres:// or postgresql:// scheme")
    options = parse_qs(parsed.query)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "localhost",
        "PORT": str(parsed.port or 5432),
        "OPTIONS": {key: values[-1] for key, values in options.items()},
    }


DATABASES = {"default": _database_from_url()}


def _check_cache_dir_stat(st: os.stat_result) -> None:
    """Verify cache directory stat metadata satisfies ownership and permission rules.

    Args:
        st: ``os.lstat`` result for the candidate cache directory.

    Raises:
        ImproperlyConfigured: If the path is a symlink, not a directory, owned by another UID,
            or group/world-accessible.
    """
    if stat.S_ISLNK(st.st_mode):
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must not be a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must be a directory")
    if st.st_uid != os.geteuid():
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must be owned by the current user")
    if stat.S_IMODE(st.st_mode) & 0o077 != 0:
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must not be group- or world-accessible")


def _validated_cache_dir(raw_path: str) -> str:
    """Validate or securely create the file-based cache directory.

    Args:
        raw_path: Raw ``ENGAGE_CACHE_DIR`` path string.

    Returns:
        Validated directory path string.

    Raises:
        ImproperlyConfigured: If the path is relative, a symlink, not a directory, owned by
            another user, or has group/other permission bits set.
    """
    path = Path(raw_path)
    if not path.is_absolute():
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must be an absolute path")
    if ".." in path.parts:
        raise ImproperlyConfigured("ENGAGE_CACHE_DIR must not contain '..' path segments")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            st = os.lstat(path)
        except OSError as exc:
            raise ImproperlyConfigured(f"Unable to initialize ENGAGE_CACHE_DIR: {exc}") from exc
    except OSError as exc:
        raise ImproperlyConfigured(f"Unable to inspect ENGAGE_CACHE_DIR: {exc}") from exc
    _check_cache_dir_stat(st)
    return str(path.resolve())


ENGAGE_CACHE_URL = _env("ENGAGE_CACHE_URL")
ENGAGE_CACHE_DIR = _env("ENGAGE_CACHE_DIR")
if ENGAGE_CACHE_URL:
    try:
        _cache_parsed = urlparse(ENGAGE_CACHE_URL)
        _ = _cache_parsed.port
    except ValueError:
        raise ImproperlyConfigured("ENGAGE_CACHE_URL has an invalid port") from None
    if _cache_parsed.scheme not in {"redis", "rediss"} or not _cache_parsed.hostname:
        raise ImproperlyConfigured(
            "ENGAGE_CACHE_URL must use the redis:// or rediss:// scheme with a host"
        )
    CACHES: dict[str, dict[str, object]] = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": ENGAGE_CACHE_URL,
        }
    }
elif ENGAGE_CACHE_DIR:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
            "LOCATION": _validated_cache_dir(ENGAGE_CACHE_DIR),
            "OPTIONS": {"MAX_ENTRIES": 10000},
        }
    }
elif not DEBUG:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "engage_cache",
            "OPTIONS": {"MAX_ENTRIES": 10000},
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        }
    }

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


def _campus_time_zone() -> str:
    """Read ``ENGAGE_TIME_ZONE``, the IANA name of the campus time zone.

    Returns:
        The zone name, or an empty string when the variable is unset or empty.

    Raises:
        ImproperlyConfigured: If the name is not a time zone this system knows.
    """
    name = _env("ENGAGE_TIME_ZONE")
    if name:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ImproperlyConfigured(
                f"ENGAGE_TIME_ZONE must be an IANA time zone such as America/New_York, got {name!r}"
            ) from None
    return name


LANGUAGE_CODE = "en-us"
# The campus time zone. It sets the campus day (reports, badges, officer seats, renewals), and the
# Django admin shows and reads times in it. The database and the API keep times in UTC.
ENGAGE_TIME_ZONE: str = _campus_time_zone()
TIME_ZONE = ENGAGE_TIME_ZONE or "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS: list[Path] = list(_SPA_DIRS)
STATIC_STORAGE_BACKEND = _env("STATIC_STORAGE_BACKEND", "whitenoise").lower()
# Uploaded images (club logos and covers). Served by engage.media.views at MEDIA_URL.
ENGAGE_MEDIA_BACKEND = _env("ENGAGE_MEDIA_BACKEND", "filesystem").lower()
if ENGAGE_MEDIA_BACKEND not in {"filesystem", "s3"}:
    raise ImproperlyConfigured("ENGAGE_MEDIA_BACKEND must be 'filesystem' or 's3'.")
ENGAGE_MEDIA_ROOT = Path(_env("ENGAGE_MEDIA_ROOT") or (BASE_DIR / "media"))
MEDIA_ROOT = str(ENGAGE_MEDIA_ROOT)
MEDIA_URL = "/media/"
if STATIC_STORAGE_BACKEND == "s3" or ENGAGE_MEDIA_BACKEND == "s3":
    AWS_STORAGE_BUCKET_NAME = _env("AWS_STORAGE_BUCKET_NAME")
    AWS_S3_REGION_NAME = _env("AWS_S3_REGION_NAME") or None  # boto3 refuses an empty region
    AWS_S3_ENDPOINT_URL = _env("AWS_S3_ENDPOINT_URL") or None
if STATIC_STORAGE_BACKEND == "s3":
    staticfiles_backend = "storages.backends.s3.S3Storage"
elif STATIC_STORAGE_BACKEND == "reverse_proxy":
    staticfiles_backend = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
else:
    staticfiles_backend = "whitenoise.storage.CompressedManifestStaticFilesStorage"

if ENGAGE_MEDIA_BACKEND == "s3":
    # Media objects live under media/ in the bucket. Their names are content hashes, so the URLs
    # are plain public URLs; the bucket policy must allow public reads of that prefix. Names must
    # never be overwritten: a second row with the same name would share, and could lose, the file.
    media_storage: dict[str, object] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "location": "media",
            "querystring_auth": False,
        },
    }
else:
    media_storage = {"BACKEND": "django.core.files.storage.FileSystemStorage"}

STORAGES = {
    "default": media_storage,
    "staticfiles": {"BACKEND": staticfiles_backend},
}

# Only trust X-Forwarded-Proto when a proxy we run sets it; otherwise clients can spoof it.
SECURE_PROXY_SSL_HEADER = (
    ("HTTP_X_FORWARDED_PROTO", "https") if _env_bool("ENGAGE_TRUST_PROXY") else None
)


def _validated_positive_int(name: str, default: int) -> int:
    """Read an integer setting and require it to be at least 1.

    Args:
        name: Environment variable name.
        default: Value used when the variable is unset or empty.

    Returns:
        The parsed integer.

    Raises:
        ImproperlyConfigured: If the value is not an integer or is below 1.
    """
    raw = _env(name) or str(default)
    try:
        value = int(raw)
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be an integer >= 1, got {raw!r}") from None
    if value < 1:
        raise ImproperlyConfigured(f"{name} must be an integer >= 1, got {raw!r}")
    return value


# Number of reverse proxies that append to X-Forwarded-For; only used when ENGAGE_TRUST_PROXY=1.
ENGAGE_TRUSTED_PROXY_COUNT: int = _validated_positive_int("ENGAGE_TRUSTED_PROXY_COUNT", 1)


def _validated_rate(name: str, default: str) -> str:
    """Read and validate a rate-limit setting string using ``parse_rate``."""
    value = _env(name, default)
    try:
        parse_rate(value)
    except ValueError as exc:
        raise ImproperlyConfigured(f"Invalid rate format for {name}={value!r}: {exc}") from exc
    return value


ENGAGE_THROTTLE_USER: str = _validated_rate("ENGAGE_THROTTLE_USER", "300/min")
ENGAGE_THROTTLE_ANON: str = _validated_rate("ENGAGE_THROTTLE_ANON", "60/min")
# Login initiate counts every request. Callback and SAML ACS count only failed attempts.
ENGAGE_THROTTLE_AUTH_LOGIN: str = _validated_rate("ENGAGE_THROTTLE_AUTH_LOGIN", "300/min")
ENGAGE_THROTTLE_AUTH_CALLBACK: str = _validated_rate("ENGAGE_THROTTLE_AUTH_CALLBACK", "60/min")
ENGAGE_THROTTLE_SAML_ACS: str = _validated_rate("ENGAGE_THROTTLE_SAML_ACS", "60/min")
ENGAGE_THROTTLE_CALENDAR_FEED: str = _validated_rate("ENGAGE_THROTTLE_CALENDAR_FEED", "60/min")
# Counts only calendar feed and shared record requests refused for their token, so working links
# behind a shared campus address never use it up.
ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS: str = _validated_rate(
    "ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS", "600/min"
)
ENGAGE_THROTTLE_EXPORT: str = _validated_rate("ENGAGE_THROTTLE_EXPORT", "5/hour")
# Writes a signed-in person makes, counted per account. Attendance corrections are high on
# purpose: an officer fixing a roster at the door must not be stopped.
ENGAGE_THROTTLE_FEEDBACK: str = _validated_rate("ENGAGE_THROTTLE_FEEDBACK", "30/hour")
ENGAGE_THROTTLE_CALENDAR_TOKEN: str = _validated_rate("ENGAGE_THROTTLE_CALENDAR_TOKEN", "10/hour")
ENGAGE_THROTTLE_PUSH_SUBSCRIBE: str = _validated_rate("ENGAGE_THROTTLE_PUSH_SUBSCRIBE", "30/hour")
ENGAGE_THROTTLE_ATTENDANCE_CORRECTION: str = _validated_rate(
    "ENGAGE_THROTTLE_ATTENDANCE_CORRECTION", "120/hour"
)
ENGAGE_THROTTLE_COHOST: str = _validated_rate("ENGAGE_THROTTLE_COHOST", "30/hour")
# Campus-wide and per-club .ics feeds that need no sign-in. Off by default: an institution choice.
ENGAGE_PUBLIC_CALENDAR: bool = _env_bool("ENGAGE_PUBLIC_CALENDAR", False)
# Open Graph tags on public event and club pages, so a pasted link shows its title and picture.
# Off by default, like the public calendar: an institution choice. See docs/privacy.md.
ENGAGE_LINK_PREVIEWS: bool = _env_bool("ENGAGE_LINK_PREVIEWS", False)
# Club registration. "open" lets any active user start a club application; "staff_only" limits
# applying to campus staff. The founder minimum counts the submitter, and the grace period runs
# from the later of the term's first day and the day its renewal window opened.
ENGAGE_CLUB_APPLICATIONS: str = _env("ENGAGE_CLUB_APPLICATIONS", "open").lower()
if ENGAGE_CLUB_APPLICATIONS not in {"open", "staff_only"}:
    raise ImproperlyConfigured("ENGAGE_CLUB_APPLICATIONS must be 'open' or 'staff_only'.")
# Who may appoint a club's officers and end their seats: campus staff only, or also the officer who
# holds the club's primary contact seat.
ENGAGE_OFFICER_APPOINTMENTS: str = _env("ENGAGE_OFFICER_APPOINTMENTS", "staff").lower()
if ENGAGE_OFFICER_APPOINTMENTS not in {"staff", "primary_contact"}:
    raise ImproperlyConfigured("ENGAGE_OFFICER_APPOINTMENTS must be 'staff' or 'primary_contact'.")
ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS: int = _validated_positive_int(
    "ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS", 3
)
ENGAGE_CLUB_RENEWAL_GRACE_DAYS: int = _validated_positive_int("ENGAGE_CLUB_RENEWAL_GRACE_DAYS", 30)

_DATABASE_CACHE_BACKEND = "django.core.cache.backends.db.DatabaseCache"


def _drf_default_throttle_classes(cache_backend: str) -> list[str]:
    """Choose the DRF throttles that apply to API requests by default.

    The global User and Anon throttles read and write the cache on every API request. With
    ``DatabaseCache`` that adds several database queries per request, so they are enabled only for
    other cache backends. Scoped throttles (export, check-in, calendar feed) always stay enabled.

    Args:
        cache_backend: Dotted path of the default cache backend.

    Returns:
        Dotted paths of the throttle classes for ``DEFAULT_THROTTLE_CLASSES``.
    """
    scoped = "engage.api.throttling.FailOpenScopedRateThrottle"
    if cache_backend == _DATABASE_CACHE_BACKEND:
        return [scoped]
    return [
        "engage.api.throttling.FailOpenUserRateThrottle",
        "engage.api.throttling.FailOpenAnonRateThrottle",
        scoped,
    ]


REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework.authentication.SessionAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "engage.api.exceptions.custom_exception_handler",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 25,
    # Same client identity as the auth rate limiter (engage.project.ratelimit.resolve_client_ip).
    "NUM_PROXIES": ENGAGE_TRUSTED_PROXY_COUNT if SECURE_PROXY_SSL_HEADER is not None else 0,
    "DEFAULT_THROTTLE_CLASSES": _drf_default_throttle_classes(str(CACHES["default"]["BACKEND"])),
    "DEFAULT_THROTTLE_RATES": {
        "user": ENGAGE_THROTTLE_USER,
        "anon": ENGAGE_THROTTLE_ANON,
        "checkin": "10/minute",
        # Public API tokens: each token gets its own budget for read requests.
        "api_token": "120/minute",
        "calendar_feed": ENGAGE_THROTTLE_CALENDAR_FEED,
        # Each shared record link gets the calendar links' rate, in a bucket of its own.
        "public_record": ENGAGE_THROTTLE_CALENDAR_FEED,
        "export": ENGAGE_THROTTLE_EXPORT,
        # Report CSV downloads have a budget of their own, so they never use up the personal export.
        "report_export": ENGAGE_THROTTLE_EXPORT,
        # Image uploads are expensive to decode, so each client gets a small fixed budget.
        "media_upload": "20/hour",
        # Founder requests look up an account by email, so each student gets a small hourly budget.
        "club_founder": "30/hour",
        # Filing a report is cheap, so each account gets a small hourly budget against abuse.
        "content_report": "10/hour",
        # Reading a file is work for the background jobs. A campus uploads a handful of them.
        "imports": "30/hour",
        "feedback": ENGAGE_THROTTLE_FEEDBACK,
        "calendar_token": ENGAGE_THROTTLE_CALENDAR_TOKEN,
        "push_subscribe": ENGAGE_THROTTLE_PUSH_SUBSCRIBE,
        "attendance_correction": ENGAGE_THROTTLE_ATTENDANCE_CORRECTION,
        "cohost": ENGAGE_THROTTLE_COHOST,
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Engage API",
    "DESCRIPTION": "Campus engagement platform REST API",
    "VERSION": "v1",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {
        "OrganizationCategoryEnum": "engage.organizations.models.Organization.Category",
        "EventCategoryEnum": "engage.events.models.Event.Category",
        "OrganizationStatusEnum": "engage.organizations.models.Organization.Status",
        "OrganizationKindEnum": "engage.organizations.models.Organization.Kind",
        "EventStatusEnum": "engage.events.models.Event.Status",
        "RecordSourceEnum": "engage.events.models.RecordSource",
        "EventReviewDecisionEnum": "engage.events.models.EventReview.Decision",
        "NotificationKindEnum": "engage.notifications.models.NotificationKind",
        "ContentReportTargetTypeEnum": "engage.moderation.models.ContentReport.TargetType",
        "ContentReportReasonEnum": "engage.moderation.models.ContentReport.Reason",
        "ContentReportStatusEnum": "engage.moderation.models.ContentReport.Status",
        "ContentReportResolveActionEnum": "engage.moderation.models.ContentReport.ResolveAction",
        # Two models have an "audience" choice field. Name both, so neither is renamed by a hash.
        "AudienceEnum": "engage.events.models.Event.Audience",
        "AnnouncementAudienceEnum": "engage.organizations.models.Announcement.Audience",
        # The first name is older than the second "state" field, and the web app uses it.
        "StateEnum": "engage.organizations.models.Membership.State",
        "SetupItemStateEnum": "engage.health.checklist.ITEM_STATES",
        "SetupRunStateEnum": "engage.health.models.RUN_STATES",
        "ImportKindEnum": "engage.imports.models.ImportKind",
        "ImportedSeatOutcomeEnum": "engage.imports.models.ImportedSeat.Outcome",
    },
}

LTI_FRAME_ANCESTORS = _env_list("LTI_FRAME_ANCESTORS", "")
ENGAGE_LTI_VALIDATOR: str = _env("ENGAGE_LTI_VALIDATOR", "pyjwt").lower()
if ENGAGE_LTI_VALIDATOR not in {"pyjwt", "dual", "pylti1p3"}:
    raise ImproperlyConfigured("ENGAGE_LTI_VALIDATOR must be one of 'pyjwt', 'dual', or 'pylti1p3'")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
FORMS_URLFIELD_ASSUME_HTTPS = True
LOGIN_URL = "/login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Distinct from Django defaults so an LMS on a parent domain (e.g. Open edX Tutor's
# sessionid/csrftoken scoped to LMS_HOST) does not collide with engage.<lms_host>.
SESSION_COOKIE_NAME = "engage_sessionid"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not (DEBUG or ENGAGE_INSECURE_LOCAL)
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
CSRF_COOKIE_NAME = "engage_csrftoken"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not (DEBUG or ENGAGE_INSECURE_LOCAL)

EMAIL_BACKEND = _env(
    "ENGAGE_EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_TIMEOUT = int(_env("EMAIL_TIMEOUT", "5"))
EMAIL_HOST = _env("EMAIL_HOST", "localhost")
EMAIL_PORT = int(_env("EMAIL_PORT", "25"))
EMAIL_HOST_USER = _env("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = _env("EMAIL_HOST_PASSWORD")
EMAIL_USE_TLS = _env_bool("EMAIL_USE_TLS")
EMAIL_USE_SSL = _env_bool("EMAIL_USE_SSL")
DEFAULT_FROM_EMAIL = _env("DEFAULT_FROM_EMAIL", "engage@localhost")
# Web Push (VAPID). All three must be set and match, or push is off (notifications/push.py).
# Generate a pair with manage.py engage_generate_vapid_keys. The private key is a secret.
ENGAGE_VAPID_PUBLIC_KEY: str = _env("ENGAGE_VAPID_PUBLIC_KEY")
ENGAGE_VAPID_PRIVATE_KEY: str = _env("ENGAGE_VAPID_PRIVATE_KEY")
ENGAGE_VAPID_SUBJECT: str = _env("ENGAGE_VAPID_SUBJECT")

# Branding (validated; invalid values are ignored with a warning).
_BRAND = load_brand_settings(os.environ)
ENGAGE_THEME_PRESET: str = _BRAND["preset"]
ENGAGE_BRAND_PRIMARY_COLOR: str = _BRAND["primary"]
ENGAGE_BRAND_LOGO_URL: str = _BRAND["logo_url"]
ENGAGE_BRAND_NAME: str = _BRAND["name"] or DEFAULT_NAME
ENGAGE_SPACE_ARCHIVE_AFTER_DAYS = int(_env("ENGAGE_SPACE_ARCHIVE_AFTER_DAYS", "180"))
# Retention below one day is refused: engage_purge_expired would delete every row at once, or, for a
# negative value, the answers of events that are still to come.
ENGAGE_SYNC_RETENTION_DAYS: int = _validated_positive_int("ENGAGE_SYNC_RETENTION_DAYS", 30)
ENGAGE_AUDIT_RETENTION_DAYS: int = _validated_positive_int("ENGAGE_AUDIT_RETENTION_DAYS", 730)
# Days after an event ends before its RSVP answers are purged by engage_purge_expired.
ENGAGE_EVENT_ANSWER_RETENTION_DAYS: int = _validated_positive_int(
    "ENGAGE_EVENT_ANSWER_RETENTION_DAYS", 90
)
# The most rows one import file may have.
ENGAGE_IMPORT_MAX_ROWS: int = _validated_positive_int("ENGAGE_IMPORT_MAX_ROWS", 20000)
# Days to keep the rows of a finished import, which hold what the file says about people.
ENGAGE_IMPORT_RETENTION_DAYS: int = _validated_positive_int("ENGAGE_IMPORT_RETENTION_DAYS", 30)
# Days after the last import of a person before an account they never signed in to is erased.
ENGAGE_IMPORT_UNCLAIMED_DAYS: int = _validated_positive_int("ENGAGE_IMPORT_UNCLAIMED_DAYS", 400)
# Whether check-ins, seats and memberships from an import earn badges for the time before it.
ENGAGE_IMPORT_COUNTS_FOR_BADGES: bool = _env_bool("ENGAGE_IMPORT_COUNTS_FOR_BADGES", False)
# Which officer-published events wait for a staff review before they go live. Staff publishing
# always skips review. ``campus_audience`` reviews campus events only; ``all`` reviews every event.
ENGAGE_EVENT_APPROVAL: str = _env("ENGAGE_EVENT_APPROVAL", "none").lower()
if ENGAGE_EVENT_APPROVAL not in {"none", "campus_audience", "all"}:
    raise ImproperlyConfigured("ENGAGE_EVENT_APPROVAL must be 'none', 'campus_audience' or 'all'.")
ENGAGE_SYNC_MAX_ENROLLMENTS: int = int(_env("ENGAGE_SYNC_MAX_ENROLLMENTS", "50000"))
# Moodle role shortnames that map to course staff and learners (comma separated).
ENGAGE_MOODLE_STAFF_ROLES: tuple[str, ...] = tuple(
    r.strip()
    for r in _env("ENGAGE_MOODLE_STAFF_ROLES", "editingteacher,teacher").split(",")
    if r.strip()
)
ENGAGE_MOODLE_LEARNER_ROLES: tuple[str, ...] = tuple(
    r.strip() for r in _env("ENGAGE_MOODLE_LEARNER_ROLES", "student").split(",") if r.strip()
)
ENGAGE_RECOMMENDATION_MIN_PEERS = int(_env("ENGAGE_RECOMMENDATION_MIN_PEERS", "3"))


def _validated_public_base_url(value: str) -> str:
    """Check that ENGAGE_PUBLIC_BASE_URL, when set, is an origin and nothing more.

    LTI launch URLs and Dynamic Registration URLs are built by appending paths to it, so a query,
    a fragment, credentials or a path prefix would corrupt every one of them. An empty value is
    allowed because outside DEBUG it is the unset default, which engage_doctor reports.

    Args:
        value: The configured value, already trimmed.

    Returns:
        The same value.

    Raises:
        ImproperlyConfigured: If the value is not a plain http(s) origin.
    """
    if not value:
        return value
    try:
        parts = urlparse(value)
        _ = parts.port  # raises ValueError for an out-of-range or non-numeric port
    except ValueError:
        raise ImproperlyConfigured("ENGAGE_PUBLIC_BASE_URL has an invalid port") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ImproperlyConfigured(
            "ENGAGE_PUBLIC_BASE_URL must be an http(s) URL with a host, "
            "for example https://engage.institution.edu"
        )
    if parts.username is not None or parts.password is not None:
        raise ImproperlyConfigured("ENGAGE_PUBLIC_BASE_URL must not contain credentials")
    if parts.query or parts.fragment or "?" in value or "#" in value:
        raise ImproperlyConfigured("ENGAGE_PUBLIC_BASE_URL must not contain a query or fragment")
    if parts.path not in {"", "/"}:
        raise ImproperlyConfigured("ENGAGE_PUBLIC_BASE_URL must be an origin without a path")
    return value


def _is_local_insecure_host(host: str) -> bool:
    """Return whether ``host`` is a loopback, private, link-local, or local dev host.

    Args:
        host: Hostname or IP address parsed from ``ENGAGE_PUBLIC_BASE_URL``.

    Returns:
        True when the host is safe for ``ENGAGE_INSECURE_LOCAL``, False for public hosts.
    """
    normalized = host.strip().rstrip(".").lower()
    if not normalized:
        return False
    try:
        ip = ipaddress.ip_address(normalized)
    except ValueError:
        pass
    else:
        return not ip.is_unspecified and (ip.is_loopback or ip.is_private or ip.is_link_local)
    if normalized == "localhost" or normalized.endswith(".localhost"):
        return True
    if normalized.endswith(".local") and normalized != ".local":
        return True
    if normalized == "local.openedx.io" or normalized.endswith(".local.openedx.io"):
        return True
    if normalized == "testserver":
        return bool(DEBUG)
    return False


# Deep Linking launch URLs and Dynamic Registration URLs are built from this, never from the request
# Host header. The placeholder is only a development default; outside DEBUG it stays empty, and
# engage_doctor fails until the operator sets the public address.
ENGAGE_PUBLIC_BASE_URL = _validated_public_base_url(
    _env("ENGAGE_PUBLIC_BASE_URL", "http://testserver" if DEBUG else "")
)
if ENGAGE_INSECURE_LOCAL:
    if not ENGAGE_PUBLIC_BASE_URL:
        raise ImproperlyConfigured(
            "ENGAGE_INSECURE_LOCAL requires ENGAGE_PUBLIC_BASE_URL to be set to a "
            "local http:// address."
        )
    if ENGAGE_PUBLIC_BASE_URL.lower().startswith("https://"):
        raise ImproperlyConfigured(
            "ENGAGE_INSECURE_LOCAL cannot be enabled when ENGAGE_PUBLIC_BASE_URL uses https://"
        )
    _public_host = urlparse(ENGAGE_PUBLIC_BASE_URL).hostname or ""
    if not _is_local_insecure_host(_public_host):
        raise ImproperlyConfigured(
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts."
        )

# LTI Dynamic Registration refuses openid_configuration and registration URLs that resolve to
# loopback, private or link-local addresses. This switch lifts that for a moodle-docker CI stack
# on the same host, and it is refused outside DEBUG like the other test-only switches.
ENGAGE_DR_ALLOW_PRIVATE_HOSTS = _env_bool("ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False)
if ENGAGE_DR_ALLOW_PRIVATE_HOSTS and not DEBUG:
    raise ImproperlyConfigured("ENGAGE_DR_ALLOW_PRIVATE_HOSTS requires DJANGO_DEBUG=1")

# Fernet key(s) for secrets stored in the database. Comma-separated for rotation: the first
# encrypts, all decrypt. Validated when used: check-in, LTI signing and the Moodle connect wizard
# fail without it, and the rest of the app still runs.
ENGAGE_SECRETS_KEYS: tuple[str, ...] = tuple(
    key.strip() for key in _env("ENGAGE_SECRETS_KEY").split(",") if key.strip()
)

X_FRAME_OPTIONS = "DENY"

ENGAGE_LOG_FORMAT: str = _env("ENGAGE_LOG_FORMAT", "text").lower()
if ENGAGE_LOG_FORMAT not in {"text", "json"}:
    raise ImproperlyConfigured("ENGAGE_LOG_FORMAT must be 'text' or 'json'")

ENGAGE_LOG_LEVEL: str = _env("ENGAGE_LOG_LEVEL", "INFO").upper()
if ENGAGE_LOG_LEVEL not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
    raise ImproperlyConfigured(
        "ENGAGE_LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"
    )

ENGAGE_METRICS_TOKEN: str = _env("ENGAGE_METRICS_TOKEN")
ENGAGE_SENTRY_DSN: str = _env("ENGAGE_SENTRY_DSN")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "scrub_sensitive": {
            "()": "engage.project.observability.SensitiveDataFilter",
        },
    },
    "formatters": {
        "text": {
            "()": "engage.project.observability.TextLogFormatter",
            "format": "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s",
        },
        "json": {
            "()": "engage.project.observability.JsonLogFormatter",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["scrub_sensitive"],
            "formatter": ENGAGE_LOG_FORMAT,
        },
    },
    "root": {
        "handlers": ["console"],
        "level": ENGAGE_LOG_LEVEL,
    },
    "loggers": {
        "engage": {
            "propagate": True,
        },
        "django": {
            "propagate": True,
        },
    },
}

if ENGAGE_SENTRY_DSN:
    from engage.project.observability import init_sentry as _init_sentry

    _init_sentry(ENGAGE_SENTRY_DSN)
