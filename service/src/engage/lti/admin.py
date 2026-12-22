"""Django admin configuration for LTI models."""

from __future__ import annotations

import logging
from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from engage.accounts.models import User
from engage.admin_log import NamelessLogAdminMixin
from engage.audit.services import record
from engage.connectors.models import Connector
from engage.http_guard import GuardError, origin_of, parse_target
from engage.identity.models import LoginProvider

from .models import (
    AgsScoreJob,
    DeepLinkSession,
    EventLineItem,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
    RegistrationInvite,
    ToolKey,
)
from .provider_sites import provider_matches_issuer_site, registration_supersede_key
from .services import (
    INVITE_TTL,
    PublicUrlNotConfiguredError,
    approve_registration,
    create_registration_invite,
    registration_invite_url,
)

logger = logging.getLogger(__name__)


def _check_requestable(url: str) -> None:
    """Refuse a URL that the request guard would refuse on every roster and grade.

    Args:
        url: A token URL or a service origin.

    Raises:
        ValidationError: If Engage would never send a request to the URL.
    """
    try:
        parse_target(url, allow_http=True)  # whether http is allowed depends on DJANGO_DEBUG
    except GuardError:
        raise ValidationError(
            "Engage cannot send requests to this URL. Remove any user name, password or fragment "
            "(#), and any dot at the end of the host name."
        ) from None


class LTIRegistrationForm(forms.ModelForm):
    """Registration form that checks only new URLs, so an older row can still be switched off."""

    def clean_auth_token_url(self) -> str:
        """Check a new token URL.

        Returns:
            The URL as entered, because the platform compares it with the token's audience.
        """
        url = str(self.cleaned_data["auth_token_url"])
        if url != self.initial.get("auth_token_url"):
            _check_requestable(url)
        return url

    def clean_allowed_service_origins(self) -> Any:
        """Check new service origins. The model checks their type and normalizes them.

        Returns:
            The value as entered.
        """
        origins = self.cleaned_data["allowed_service_origins"]
        saved = self.initial.get("allowed_service_origins") or []
        for origin in origins if isinstance(origins, list) else []:
            if isinstance(origin, str) and origin not in saved:
                _check_requestable(origin)
        return origins


class RegistrationInviteForm(forms.Form):
    """Details of a new Dynamic Registration invite."""

    note = forms.CharField(
        max_length=200,
        required=False,
        help_text='A label for staff, for example "Moodle production".',
    )
    login_provider = forms.ModelChoiceField(
        queryset=LoginProvider.objects.none(),
        required=False,
        help_text="Optional. Paired with the registration so users can log in with this LMS.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Limit the provider choices to enabled providers."""
        super().__init__(*args, **kwargs)
        provider_field: forms.ModelChoiceField[LoginProvider] = self.fields[  # type: ignore[assignment]
            "login_provider"
        ]
        provider_field.queryset = LoginProvider.objects.filter(enabled=True)


def _invite_created_response(
    modeladmin: admin.ModelAdmin[Any], request: HttpRequest, url: str
) -> TemplateResponse:
    """Render the one-time page that shows a new invite URL.

    The URL holds the plaintext token. It is rendered into this response only: it is not written
    to the messages framework (cookie or session storage), the database or a log, and the page is
    marked as uncacheable and as sending no Referer.

    Args:
        modeladmin: The admin the request came through.
        request: The current request.
        url: The full registration URL, including the token.

    Returns:
        The response to return from the view or action.
    """
    response = TemplateResponse(
        request,
        "admin/lti/registrationinvite/invite_created.html",
        {
            **modeladmin.admin_site.each_context(request),
            "title": "Registration invite created",
            "opts": RegistrationInvite._meta,
            "invite_url": url,
            "invite_ttl_hours": int(INVITE_TTL.total_seconds() // 3600),
        },
    )
    response["Referrer-Policy"] = "no-referrer"
    add_never_cache_headers(response)
    return response


def _foreign_endpoints(registration: LTIRegistration) -> list[str]:
    """List the registration's endpoint URLs that are not on the issuer's origin.

    Some platforms legitimately serve keys from another host, but staff should look at each one
    before approving, because the key set URL is fetched on every launch.

    Args:
        registration: The registration awaiting approval.

    Returns:
        The URLs whose scheme, host or port differ from the issuer's (all of them if the issuer
        cannot be parsed).
    """
    urls = [
        registration.auth_login_url,
        registration.auth_token_url,
        registration.platform_jwks_url,
    ]
    try:
        issuer_origin = origin_of(registration.issuer)
    except ValueError:
        return [url for url in urls if url]
    foreign = []
    for url in urls:
        try:
            if url and origin_of(url) != issuer_origin:
                foreign.append(url)
        except ValueError:
            foreign.append(url)
    return foreign


def _provider_site_mismatch(registration: LTIRegistration) -> bool:
    """Return whether an LMS-native paired login provider points to a different site URL.

    Institutional OIDC and SAML providers reside on their own IdP host and are excluded from
    LMS-host mismatch warnings.

    Args:
        registration: The registration awaiting approval.

    Returns:
        True when ``login_provider`` is an LMS-native provider whose normalized ``base_url``
        differs from the normalized ``issuer`` (or either URL is invalid).
    """
    provider = registration.login_provider
    if provider is None or provider.kind not in LoginProvider.LMS_KINDS:
        return False
    return not provider_matches_issuer_site(provider, registration.issuer)


@admin.register(LTIRegistration)
class LTIRegistrationAdmin(admin.ModelAdmin):
    """Admin configuration for LTIRegistration."""

    form = LTIRegistrationForm
    list_display = (
        "issuer",
        "client_id",
        "platform_family",
        "source",
        "login_provider",
        "enabled",
        "nrps_auto_mirror",
        "updated_at",
    )
    list_filter = ("enabled", "nrps_auto_mirror", "source", "platform_family", "login_provider")
    list_select_related = ("login_provider",)
    search_fields = ("issuer", "client_id", "platform_family")
    readonly_fields = (
        "source",
        "platform_family",
        "platform_version",
        "registration_client_uri",
        "created_at",
        "updated_at",
    )
    actions = ("approve_and_enable", "create_registration_invite")

    @admin.action(description="Approve and enable", permissions=["change"])
    def approve_and_enable(
        self, request: HttpRequest, queryset: QuerySet[LTIRegistration]
    ) -> HttpResponse | None:
        """Enable the selected registrations after staff have seen what they are approving.

        The first request shows each registration's platform family, issuer and endpoints, and
        whether a deployment id exists. Only the confirming request changes anything.

        Args:
            request: The current request.
            queryset: The selected registrations.

        Returns:
            The confirmation page, or None once the registrations are approved.
        """
        pending = list(queryset.filter(enabled=False).select_related("login_provider"))
        if request.POST.get("post"):
            approver: User = request.user  # type: ignore[assignment]
            supersede = bool(request.POST.get("supersede_same_issuer"))
            if supersede:
                seen_keys: set[tuple[str, str]] = set()
                for registration in pending:
                    key = registration_supersede_key(registration)
                    if key is None:
                        continue
                    if key in seen_keys:
                        self.message_user(
                            request,
                            "Select only one pending registration per issuer when superseding "
                            "previous registrations.",
                            messages.WARNING,
                        )
                        return None
                    seen_keys.add(key)
            nrps_auto_mirror: bool | None = None
            if "nrps_auto_mirror_present" in request.POST:
                nrps_auto_mirror = bool(request.POST.get("nrps_auto_mirror"))
            approved = 0
            for registration in pending:
                if approve_registration(
                    registration,
                    approved_by=approver,
                    supersede_same_issuer=supersede,
                    nrps_auto_mirror=nrps_auto_mirror,
                ):
                    approved += 1
            skipped = queryset.count() - approved
            self.message_user(
                request,
                f"Approved and enabled {approved} registration(s)."
                + (f" {skipped} were already enabled." if skipped else ""),
                messages.SUCCESS,
            )
            return None
        if not pending:
            self.message_user(
                request, "The selected registrations are already enabled.", messages.WARNING
            )
            return None
        pending_ids = [registration.pk for registration in pending]
        deployment_counts = dict(
            LTIDeployment.objects.filter(registration_id__in=pending_ids)
            .values_list("registration_id")
            .annotate(total=Count("id"))
        )
        all_regs = list(LTIRegistration.objects.select_related("login_provider").order_by("pk"))
        regs_by_key: dict[tuple[str, str], list[LTIRegistration]] = {}
        for reg in all_regs:
            key = registration_supersede_key(reg)
            if key is not None:
                regs_by_key.setdefault(key, []).append(reg)
        same_issuer_ids = {
            other.pk
            for registration in pending
            if (key := registration_supersede_key(registration)) is not None
            for other in regs_by_key.get(key, [])
            if other.pk != registration.pk
        }
        connector_counts: dict[Any, int] = {}
        identity_counts: dict[Any, int] = {}
        if same_issuer_ids:
            connector_counts = dict(
                Connector.objects.filter(registration_id__in=same_issuer_ids)
                .values_list("registration_id")
                .annotate(total=Count("id"))
            )
            identity_counts = dict(
                LTIIdentity.objects.filter(registration_id__in=same_issuer_ids)
                .values_list("registration_id")
                .annotate(total=Count("id"))
            )
        rows = []
        for registration in pending:
            key = registration_supersede_key(registration)
            same_issuer = (
                [
                    {
                        "registration": other,
                        "connector_count": connector_counts.get(other.pk, 0),
                        "identity_count": identity_counts.get(other.pk, 0),
                    }
                    for other in regs_by_key.get(key, [])
                    if other.pk != registration.pk
                ]
                if key is not None
                else []
            )
            rows.append(
                {
                    "registration": registration,
                    "deployments": deployment_counts.get(registration.pk, 0),
                    "foreign_endpoints": _foreign_endpoints(registration),
                    "provider_site_mismatch": _provider_site_mismatch(registration),
                    "same_issuer": same_issuer,
                }
            )
        has_same_issuer = any(row["same_issuer"] for row in rows)
        return TemplateResponse(
            request,
            "admin/lti/ltiregistration/approve_confirmation.html",
            {
                **self.admin_site.each_context(request),
                "title": "Approve and enable registrations",
                "opts": self.model._meta,
                "rows": rows,
                "has_same_issuer": has_same_issuer,
                "queryset": queryset,
                "action_checkbox_name": ACTION_CHECKBOX_NAME,
                "already_enabled": queryset.count() - len(rows),
            },
        )

    @admin.action(description="Create registration invite", permissions=["add_invite"])
    def create_registration_invite(
        self, request: HttpRequest, queryset: QuerySet[LTIRegistration]
    ) -> HttpResponse | None:
        """Mint an invite to re-register one platform, with the same login provider.

        Use the Registration invites page to mint one for a platform that is not registered yet.

        Args:
            request: The current request.
            queryset: The selected registrations. Exactly one must be selected.

        Returns:
            The one-time page that shows the URL, or None with a message when the selection is
            not exactly one registration or the public URL is not usable.
        """
        if queryset.count() != 1:
            self.message_user(
                request, "Select exactly one registration to re-register.", messages.WARNING
            )
            return None
        registration = queryset.select_related("login_provider").get()
        try:
            registration_invite_url("probe")  # fail before minting if URLs cannot be built
        except PublicUrlNotConfiguredError:
            self.message_user(
                request,
                "ENGAGE_PUBLIC_BASE_URL is not usable, so a registration URL cannot be built.",
                messages.ERROR,
            )
            return None
        _, token = create_registration_invite(
            cast(User, request.user),
            note=f"Re-register {registration.issuer}"[:200],
            login_provider=registration.login_provider,
        )
        return _invite_created_response(self, request, registration_invite_url(token))

    def save_model(
        self, request: HttpRequest, obj: LTIRegistration, form: Any, change: bool
    ) -> None:
        """Back-fill queued AGS score jobs when enabling a disabled LTI registration.

        Args:
            request: The current admin request.
            obj: The registration being saved.
            form: The admin model form.
            change: Whether an existing registration is being updated.
        """
        old_enabled: bool | None = None
        if change:
            old_enabled = (
                LTIRegistration.objects.filter(pk=obj.pk).values_list("enabled", flat=True).first()
            )
        super().save_model(request, obj, form, change)
        if old_enabled is False and obj.enabled is True:
            from .ags import backfill_ags_scores_for_registration

            backfill_ags_scores_for_registration(obj)
        changed_fields = [str(field) for field in getattr(form, "changed_data", ())]
        record(
            "registration.changed",
            obj,
            actor=cast(User, request.user),
            changes={
                "created": not change,
                "enabled": obj.enabled,
                "nrps_auto_mirror": obj.nrps_auto_mirror,
                "changed_fields": changed_fields,
            },
        )

    def delete_model(self, request: HttpRequest, obj: LTIRegistration) -> None:
        """Record an audit event and delete the LTI registration."""
        with transaction.atomic():
            record(
                "registration.deleted",
                obj,
                actor=cast(User, request.user),
                changes={"issuer": obj.issuer, "enabled": obj.enabled},
            )
            super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[LTIRegistration]) -> None:
        """Record audit events for bulk-deleted LTI registrations."""
        actor = cast(User, request.user)
        with transaction.atomic():
            for obj in queryset:
                record(
                    "registration.deleted",
                    obj,
                    actor=actor,
                    changes={"issuer": obj.issuer, "enabled": obj.enabled},
                )
            super().delete_queryset(request, queryset)

    def has_add_invite_permission(self, request: HttpRequest) -> bool:
        """Check that the user may mint registration invites.

        Args:
            request: The current request.

        Returns:
            True if the user is staff and has the add permission on invites.
        """
        return bool(request.user.is_staff and request.user.has_perm("lti.add_registrationinvite"))


@admin.register(RegistrationInvite)
class RegistrationInviteAdmin(admin.ModelAdmin):
    """Single-use Dynamic Registration invites. The token is shown once, at creation."""

    list_display = (
        "note",
        "created_by",
        "login_provider",
        "created_at",
        "expires_at",
        "consumed_at",
        "registration",
    )
    list_select_related = ("created_by", "login_provider", "registration")
    search_fields = ("note",)
    exclude = ("token_hash",)

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> tuple[str, ...]:
        """Make every field read-only: an invite is created through the add form and never edited.

        Args:
            request: The current request.
            obj: The invite being viewed, if any.

        Returns:
            The names of all displayed fields.
        """
        return (
            "note",
            "created_by",
            "login_provider",
            "created_at",
            "expires_at",
            "consumed_at",
            "registration",
        )

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Forbid editing: the token digest and expiry are fixed when the invite is minted.

        Args:
            request: The current request.
            obj: The invite, if any.

        Returns:
            False, always. Users with the view permission can still look at invites.
        """
        return False

    def get_urls(self) -> list[Any]:
        """Route the add page to the invite-minting view.

        Returns:
            The admin URLs with the standard add page replaced.
        """
        custom = [
            path(
                "add/",
                self.admin_site.admin_view(self.create_invite_view),
                name="lti_registrationinvite_add",
            )
        ]
        return custom + super().get_urls()

    def create_invite_view(self, request: HttpRequest) -> HttpResponse:
        """Show the invite form, and on a valid POST mint the invite and show its URL once.

        Args:
            request: The current request.

        Returns:
            The form, the one-time URL page, or a redirect-free error page.

        Raises:
            PermissionDenied: If the user may not add invites.
        """
        if not self.has_add_permission(request):
            raise PermissionDenied
        try:
            registration_invite_url("probe")
        except PublicUrlNotConfiguredError:
            self.message_user(
                request,
                "ENGAGE_PUBLIC_BASE_URL is not usable, so a registration URL cannot be built. "
                "Set it to the public HTTPS address of Engage.",
                messages.ERROR,
            )
            form = None
        else:
            form = RegistrationInviteForm(request.POST or None)
            if request.method == "POST" and form.is_valid():
                _, token = create_registration_invite(
                    cast(User, request.user),
                    note=form.cleaned_data["note"],
                    login_provider=form.cleaned_data["login_provider"],
                )
                return _invite_created_response(self, request, registration_invite_url(token))
        return TemplateResponse(
            request,
            "admin/lti/registrationinvite/create_invite.html",
            {
                **self.admin_site.each_context(request),
                "title": "Create registration invite",
                "opts": self.model._meta,
                "form": form,
            },
        )


@admin.register(LTIDeployment)
class LTIDeploymentAdmin(admin.ModelAdmin):
    """Admin configuration for LTIDeployment."""

    list_display = ("deployment_id", "registration", "created_at")
    list_select_related = ("registration",)
    search_fields = ("deployment_id", "registration__issuer", "registration__client_id")


@admin.register(LTIIdentity)
class LTIIdentityAdmin(admin.ModelAdmin):
    """Admin configuration for LTIIdentity."""

    list_display = ("registration", "user", "created_at", "last_seen_at")
    list_select_related = ("registration", "user")
    search_fields = ("registration__issuer", "registration__client_id", "user__display_name")
    readonly_fields = ("registration", "user", "subject", "created_at", "last_seen_at")
    actions = ("unlink_lti_identities",)

    @admin.action(description="Unlink selected LTI identities", permissions=["delete"])
    def unlink_lti_identities(self, request: HttpRequest, queryset: QuerySet[LTIIdentity]) -> None:
        """Revoke active session launch grants and delete the selected LTI identities.

        Args:
            request: The current admin request.
            queryset: Selected ``LTIIdentity`` rows to unlink.
        """
        with transaction.atomic():
            identity_rows = list(queryset.select_for_update(of=("self",)))
            if not identity_rows:
                return
            identities = [(row.id, row.user_id, row.registration_id) for row in identity_rows]
            now = timezone.now()
            grant_filter = Q()
            for user_id, reg_id in {(uid, rid) for _, uid, rid in identities}:
                grant_filter |= Q(user_id=user_id, registration_id=reg_id)
            LaunchGrant.objects.filter(grant_filter, revoked_at__isnull=True).update(revoked_at=now)
            actor = cast(User, request.user)
            for identity in identity_rows:
                record(
                    "identity.unlinked",
                    identity,
                    actor=actor,
                    changes={
                        "user_id": identity.user_id,
                        "registration_id": identity.registration_id,
                    },
                )
            identity_ids = [identity_id for identity_id, _, _ in identities]
            unlinked_count, _ = LTIIdentity.objects.filter(pk__in=identity_ids).delete()

        registration_ids = sorted({str(reg_id) for _, _, reg_id in identities})
        user_ids = sorted({str(user_id) for _, user_id, _ in identities})
        logger.info(
            "Staff unlinked %s LTI identities (actor=%s)",
            unlinked_count,
            request.user.pk,
            extra={
                "actor_id": str(request.user.pk),
                "registration_ids": registration_ids,
                "user_ids": user_ids,
                "unlinked_count": unlinked_count,
            },
        )
        self.message_user(
            request,
            f"Unlinked {unlinked_count} LTI identity(ies) and revoked active launch grants.",
            messages.SUCCESS,
        )


@admin.register(LTIContext)
class LTIContextAdmin(admin.ModelAdmin):
    """Admin configuration for LTIContext."""

    list_display = ("title", "label", "context_id", "deployment", "updated_at")
    list_select_related = ("deployment",)
    search_fields = ("context_id", "title", "label")
    readonly_fields = (
        "nrps_memberships_url",
        "nrps_versions",
        "ags_lineitems_url",
        "ags_scopes",
        "created_at",
        "updated_at",
    )


@admin.register(LaunchGrant)
class LaunchGrantAdmin(admin.ModelAdmin):
    """Admin configuration for LaunchGrant."""

    list_display = (
        "user",
        "registration",
        "deployment",
        "resource_link_id",
        "expires_at",
        "revoked_at",
    )
    list_filter = ("revoked_at", "registration")
    list_select_related = ("user", "registration", "deployment")
    search_fields = ("user__display_name", "resource_link_id")
    readonly_fields = ("user", "registration", "deployment", "context")
    exclude = ("session_key",)


@admin.register(PendingLaunch)
class PendingLaunchAdmin(NamelessLogAdminMixin):
    """Admin configuration for PendingLaunch."""

    list_display = (
        "token_hash",
        "registration",
        "deployment",
        "subject",
        "expires_at",
        "consumed_at",
        "created_at",
    )
    list_filter = ("registration",)
    list_select_related = ("registration", "deployment")
    search_fields = ("token_hash", "subject", "resource_link_id", "display_name", "email")
    readonly_fields = (
        "token_hash",
        "correlation_hash",
        "registration",
        "deployment",
        "subject",
        "context",
        "resource_link_id",
        "recognized_roles",
        "display_name",
        "email",
        "document_target",
        "ags_lineitem_url",
        "expires_at",
        "consumed_at",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of ephemeral pending launches in admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Prevent tampering with ephemeral pending launches in admin."""
        return False


@admin.register(ToolKey)
class ToolKeyAdmin(admin.ModelAdmin):
    """Admin configuration for ToolKey."""

    list_display = ("kid", "is_active", "created_at", "activated_at", "retired_at")
    list_filter = ("is_active",)
    readonly_fields = ("kid", "is_active", "public_jwk", "created_at", "activated_at", "retired_at")
    exclude = ("private_key_encrypted",)
    search_fields = ("kid",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Keys are created only by rotation (engage_rotate_tool_key), never by hand."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keys are view-only here, so the active key cannot be edited or deactivated."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keys are retired by rotation, never deleted, so JWKS history stays intact."""
        return False


@admin.register(DeepLinkSession)
class DeepLinkSessionAdmin(admin.ModelAdmin):
    """Admin configuration for DeepLinkSession."""

    list_display = ("id", "user", "registration", "created_at", "expires_at", "consumed_at")
    list_select_related = ("user", "registration", "deployment", "context")
    search_fields = ("id", "user__email", "user__display_name", "registration__client_id")
    readonly_fields = (
        "id",
        "user",
        "registration",
        "deployment",
        "context",
        "return_url",
        "data",
        "signed_jwt",
        "accept_multiple",
        "accept_lineitem",
        "expires_at",
        "consumed_at",
        "created_at",
    )


@admin.register(EventLineItem)
class EventLineItemAdmin(admin.ModelAdmin):
    """Read-only admin configuration for EventLineItem."""

    list_display = (
        "label",
        "event",
        "context",
        "status",
        "score_maximum",
        "resource_link_id",
        "updated_at",
    )
    list_filter = ("status",)
    list_select_related = ("event", "context", "created_by")
    search_fields = ("label", "resource_id", "resource_link_id", "event__title", "context__title")
    readonly_fields = (
        "id",
        "event",
        "context",
        "resource_link_id",
        "lineitem_url",
        "label",
        "score_maximum",
        "resource_id",
        "tag",
        "status",
        "created_by",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of EventLineItem rows in admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep EventLineItem view-only in admin."""
        return False


@admin.register(AgsScoreJob)
class AgsScoreJobAdmin(admin.ModelAdmin):
    """Read-only admin configuration for AgsScoreJob."""

    list_display = (
        "id",
        "line_item",
        "user",
        "target_state",
        "status",
        "revision",
        "attempts",
        "not_before",
        "finished_at",
    )
    list_filter = ("status", "target_state")
    list_select_related = ("line_item", "line_item__event", "line_item__context", "user")
    search_fields = ("id", "error_code", "line_item__label", "user__display_name")
    readonly_fields = (
        "id",
        "line_item",
        "user",
        "revision",
        "target_state",
        "event_timestamp",
        "last_sent_timestamp",
        "status",
        "not_before",
        "attempts",
        "claimed_at",
        "finished_at",
        "error_code",
        "error_detail",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of AgsScoreJob rows in admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep AgsScoreJob view-only in admin."""
        return False
