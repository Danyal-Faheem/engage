"""Staff who issued API tokens or webhooks: exported as ids, and kept on erasure."""

from __future__ import annotations

import pytest

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.integrations.models import ApiScope, ApiToken, WebhookEndpoint
from engage.integrations.services import create_webhook_endpoint, issue_api_token


@pytest.mark.django_db
def test_export_lists_issued_tokens_and_endpoints_as_ids_only() -> None:
    """The export names what the person created, by id. Hashes and secrets never appear."""
    staff = User.objects.create_user(
        email="issuer@example.edu", display_name="Issuer", is_staff=True
    )
    token, raw = issue_api_token(staff, name="Mine", scopes=[ApiScope.READ_EVENTS])
    endpoint, secret = create_webhook_endpoint(
        staff, name="Mine", url="https://8.8.8.8/hook", events=["event.published"]
    )

    exported = export_user_data(staff)

    references = exported["acted_references"]
    assert references["api_tokens_created"] == [str(token.pk)]
    assert references["webhook_endpoints_created"] == [str(endpoint.pk)]
    serialized = str(exported)
    assert token.token_hash not in serialized
    assert raw not in serialized
    assert secret not in serialized


@pytest.mark.django_db
def test_erasure_keeps_tokens_and_endpoints_with_their_creator_reference() -> None:
    """Erasure tombstones the account. The token and endpoint stay, linked to the tombstone."""
    staff = User.objects.create_user(
        email="leaver@example.edu", display_name="Leaver", is_staff=True
    )
    token, _ = issue_api_token(staff, name="Keep", scopes=[ApiScope.READ_EVENTS])
    endpoint, _ = create_webhook_endpoint(
        staff, name="Keep", url="https://8.8.8.8/hook", events=["event.published"]
    )

    erase_user(staff)

    token.refresh_from_db()
    endpoint.refresh_from_db()
    assert token.created_by_id == staff.pk
    assert endpoint.created_by_id == staff.pk
    assert ApiToken.objects.filter(pk=token.pk).exists()
    assert WebhookEndpoint.objects.filter(pk=endpoint.pk).exists()
