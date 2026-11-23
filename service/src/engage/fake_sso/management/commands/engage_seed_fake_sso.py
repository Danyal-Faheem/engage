"""Management command to seed institutional OIDC and SAML 2.0 providers against fake_sso."""

from __future__ import annotations

import os
from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from engage.fake_sso.keys import (
    OIDC_CLIENT_ID,
    OIDC_CLIENT_SECRET,
    ensure_oidc_key,
    ensure_saml_key_and_cert,
)
from engage.identity.models import PERSISTENT_NAMEID_FORMAT, LoginProvider, SAMLProviderConfig
from engage.lti.models import LTIRegistration


class Command(BaseCommand):
    """Configure Campus OIDC and Campus SAML LoginProviders pointing at ``engage.fake_sso``.

    Test only. Available only when ``ENGAGE_TEST_FAKE_SSO=1`` and ``DJANGO_DEBUG=1``.
    """

    help = "Seed institutional OIDC and SAML 2.0 LoginProviders pointing at fake_sso (test only)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Define command arguments.

        Args:
            parser: Argument parser for this command.
        """
        parser.add_argument(
            "--base-url",
            type=str,
            default="http://localhost:5173",
            help="Browser-facing base URL (default: http://localhost:5173).",
        )
        parser.add_argument(
            "--backend-url",
            type=str,
            default="http://127.0.0.1:8002",
            help="Backend base URL for server-to-server OIDC calls (default: http://127.0.0.1:8002).",
        )
        parser.add_argument(
            "--link-lti-provider",
            choices=["none", "oidc", "saml", "unlink"],
            default="none",
            help=(
                "Optionally link the demo LTIRegistration to Campus OIDC/SAML or unlink it "
                "(default: none)."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Create or update fake_sso OIDC and SAML providers and optional LTI linkage.

        Args:
            *args: Unused positional arguments.
            **options: Parsed CLI options.

        Raises:
            CommandError: If DEBUG or ENABLE_FAKE_SSO is disabled, or LTI linking finds no target.
        """
        if not settings.DEBUG or not getattr(settings, "ENABLE_FAKE_SSO", False):
            raise CommandError(
                "engage_seed_fake_sso requires DJANGO_DEBUG=1 and ENGAGE_TEST_FAKE_SSO=1"
            )

        os.environ.setdefault("FAKE_SSO_OIDC_SECRET", OIDC_CLIENT_SECRET)
        ensure_oidc_key()
        _, idp_cert_pem = ensure_saml_key_and_cert()

        base_url: str = options["base_url"].rstrip("/")
        backend_url: str = options["backend_url"].rstrip("/")
        link_choice: str = options["link_lti_provider"]

        with transaction.atomic():
            oidc_provider, _ = LoginProvider.objects.update_or_create(
                kind="oidc",
                name="Campus OIDC",
                defaults={
                    "issuer": f"{backend_url}/fake_sso/oidc",
                    "discovery_url": (
                        f"{backend_url}/fake_sso/oidc/.well-known/openid-configuration"
                    ),
                    "scopes": "openid profile email",
                    "client_id": OIDC_CLIENT_ID,
                    "client_secret_env": "FAKE_SSO_OIDC_SECRET",
                    "enabled": True,
                },
            )
            saml_provider, _ = LoginProvider.objects.update_or_create(
                kind="saml",
                name="Campus SAML",
                defaults={
                    "enabled": True,
                },
            )
            SAMLProviderConfig.objects.update_or_create(
                provider=saml_provider,
                defaults={
                    "idp_entity_id": f"{base_url}/fake_sso/saml",
                    "idp_sso_url": f"{base_url}/fake_sso/saml/sso",
                    "idp_x509_cert_pem": idp_cert_pem,
                    "want_assertions_signed": True,
                    "want_response_signed": False,
                    "authn_requests_signed": False,
                    "nameid_format": PERSISTENT_NAMEID_FORMAT,
                    "username_attribute": "uid",
                    "email_attribute": "mail",
                    "display_name_attribute": "displayName",
                },
            )

            if link_choice != "none":
                regs = LTIRegistration.objects.filter(client_id="engage-demo-lti")
                if not regs.exists():
                    raise CommandError(
                        "No demo LTIRegistration (client_id='engage-demo-lti') found to update."
                    )
                target_provider: LoginProvider | None = None
                if link_choice == "oidc":
                    target_provider = oidc_provider
                elif link_choice == "saml":
                    target_provider = saml_provider
                regs.update(login_provider=target_provider)

        self.stdout.write(
            self.style.SUCCESS(
                f"Configured Fake SSO (OIDC + SAML; link_lti_provider={link_choice})."
            )
        )
