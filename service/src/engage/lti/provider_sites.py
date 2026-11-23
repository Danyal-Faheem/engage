"""Shared kind-aware matching for login-provider and LTI issuer sites."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from engage.http_guard import normalize_site_url
from engage.identity.models import LoginProvider

if TYPE_CHECKING:
    from .models import LTIRegistration

CANVAS_SHARED_ISSUER = "https://canvas.instructure.com"
_CANVAS_SHARED_HOSTS = frozenset({"canvas.instructure.com", "sso.canvaslms.com"})


def normalized_site(url: str) -> str:
    """Return a canonical site URL, falling back to trimmed lowercase without trailing slashes.

    Args:
        url: Candidate site or issuer URL.

    Returns:
        Canonical site URL string.
    """
    try:
        return normalize_site_url(url)
    except ValueError:
        return url.strip().rstrip("/").lower()


def _concrete_canvas_site(url: str) -> str | None:
    """Return the normalized origin of a Canvas URL if it identifies a concrete institution.

    Args:
        url: Candidate Canvas base URL or OIDC authorization URL.

    Returns:
        Normalized ``scheme://host[:port]`` origin when ``url`` is valid and its host is not one
        of the shared Canvas Cloud hosts (``canvas.instructure.com``, ``sso.canvaslms.com``), or
        ``None`` otherwise.
    """
    if not isinstance(url, str) or not url:
        return None
    if any(
        ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char == "\\" for char in url
    ):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not parts.scheme or not parts.netloc:
        return None
    try:
        origin = normalize_site_url(f"{parts.scheme}://{parts.netloc}")
    except ValueError:
        return None
    host = (urlsplit(origin).hostname or "").lower()
    if not host or host in _CANVAS_SHARED_HOSTS:
        return None
    return origin


def canvas_tenant_site(registration: LTIRegistration) -> str | None:
    """Return the concrete institution site for a shared-issuer Canvas registration, if known.

    Args:
        registration: LTI registration to inspect.

    Returns:
        Normalized ``scheme://host[:port]`` site when the registration's LMS-native Canvas login
        provider or non-shared ``auth_login_url`` identifies a specific Canvas institution, or
        ``None`` when the tenant is ambiguous.
    """
    provider = registration.login_provider
    if provider is not None and provider.kind == "canvas":
        site = _concrete_canvas_site(provider.base_url)
        if site is not None:
            return site
    return _concrete_canvas_site(registration.auth_login_url)


def registration_supersede_key(registration: LTIRegistration) -> tuple[str, str] | None:
    """Return the grouping key used to match registrations belonging to the same LMS tenant.

    Normal issuers match by normalized issuer site. Shared hosted Canvas registrations
    (``https://canvas.instructure.com``) match only when they share a concrete Canvas institution
    site; registrations whose concrete tenant site is unknown return ``None`` so separate Canvas
    Cloud tenants never collide or supersede each other.

    Args:
        registration: LTI registration to key.

    Returns:
        ``(issuer_site, tenant_site)`` tuple when the registration can be safely grouped, or
        ``None`` when the tenant is shared and ambiguous.
    """
    issuer_site = normalized_site(registration.issuer)
    if issuer_site != CANVAS_SHARED_ISSUER:
        return (issuer_site, "")
    tenant_site = canvas_tenant_site(registration)
    if tenant_site is None:
        return None
    return (CANVAS_SHARED_ISSUER, tenant_site)


def provider_matches_registration_for_transfer(
    provider: LoginProvider | None,
    target: LTIRegistration,
    source: LTIRegistration,
) -> bool:
    """Check whether ``source``'s login provider can be safely transferred onto ``target``.

    Args:
        provider: Candidate LoginProvider from ``source``.
        target: Registration being approved.
        source: Superseded registration currently holding ``provider``.

    Returns:
        True when ``provider`` is safe to carry across when ``target`` supersedes ``source``:
        institutional (OIDC/SAML) providers transfer whenever both registrations represent the
        same LMS tenant, while LMS-native providers must also match ``target.issuer`` (and the
        concrete Canvas institution site for the shared Canvas issuer).
    """
    if provider is None:
        return False
    if provider.kind not in LoginProvider.LMS_KINDS:
        if normalized_site(target.issuer) != CANVAS_SHARED_ISSUER:
            return normalized_site(target.issuer) == normalized_site(source.issuer)
        target_tenant = canvas_tenant_site(target)
        return target_tenant is not None and canvas_tenant_site(source) == target_tenant
    if not provider_matches_issuer_site(provider, target.issuer):
        return False
    if normalized_site(target.issuer) != CANVAS_SHARED_ISSUER:
        return True
    target_tenant = canvas_tenant_site(target)
    return (
        target_tenant is not None
        and canvas_tenant_site(source) == target_tenant
        and _concrete_canvas_site(provider.base_url) == target_tenant
    )


def provider_matches_issuer_site(provider: LoginProvider | None, issuer: str) -> bool:
    """Check whether an LMS-native login provider belongs to an LTI issuer site.

    Open edX and Moodle must match the normalized issuer exactly. Hosted Canvas uses one shared
    issuer for institution-specific Canvas domains, so only that exact shared issuer is allowed
    as a split-site exception. Institutional providers never match an LMS registration.

    Args:
        provider: Paired LoginProvider, if any.
        issuer: LTI issuer URL.

    Returns:
        Whether the provider is an LMS-native provider for the issuer.
    """
    if provider is None or provider.kind not in {"openedx", "moodle", "canvas"}:
        return False
    try:
        provider_site = normalize_site_url(provider.base_url)
        issuer_site = normalize_site_url(issuer)
    except ValueError:
        return False
    return provider_site == issuer_site or (
        provider.kind == "canvas" and issuer_site == CANVAS_SHARED_ISSUER
    )
