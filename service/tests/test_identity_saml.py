"""Comprehensive security, protocol, and operational tests for Milestone 10.2 SAML 2.0 SP."""

from __future__ import annotations

import base64
import hashlib
import io
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509.oid import NameOID
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from lxml import etree
from signxml import XMLSigner, methods

from engage import secret_store
from engage.identity.flows import SAML_FLOW_COOKIE_INSECURE, SAML_FLOW_COOKIE_SECURE
from engage.identity.models import (
    EMAIL_ADDRESS_NAMEID_FORMAT,
    PERSISTENT_NAMEID_FORMAT,
    TRANSIENT_NAMEID_FORMAT,
    LoginProvider,
    ProviderAccount,
    SAMLAttempt,
    SAMLProviderConfig,
    SAMLReplay,
)
from engage.identity.saml import (
    BINDING_HTTP_POST,
    DS_NS,
    MAX_SAML_RESPONSE_BYTES,
    SAML_NS_ASSERTION,
    SAML_NS_METADATA,
    SAML_NS_PROTOCOL,
    SAMLVerificationError,
    build_sp_urls,
    verify_saml_response,
)
from engage.identity.views import MATCHED_ATTEMPT_RATE
from engage.lti.models import (
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import CORRELATION_COOKIE, _digest, issue_launch_grant
from engage.project.ratelimit import parse_rate

User = get_user_model()


@pytest.fixture(autouse=True)
def _saml_public_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default ENGAGE_PUBLIC_BASE_URL to a valid HTTPS origin for SAML tests."""
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "https://engage.example.edu")


def _generate_rsa_cert(
    cn: str = "idp.example.edu",
    *,
    not_before_delta: timedelta = timedelta(days=-1),
    not_after_delta: timedelta = timedelta(days=30),
) -> tuple[rsa.RSAPrivateKey, str, str]:
    """Generate an ephemeral RSA private key and self-signed X.509 certificate PEM."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(tz=UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + not_before_delta)
        .not_valid_after(now + not_after_delta)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return key, key_pem, cert_pem


def _generate_ec_cert(cn: str = "sp.example.edu") -> tuple[ec.EllipticCurvePrivateKey, str, str]:
    """Generate an ephemeral ECDSA P-256 key and self-signed X.509 certificate PEM."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(tz=UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return key, key_pem, cert_pem


def _create_saml_provider(
    *,
    idp_cert_pem: str,
    rollover_cert_pem: str = "",
    sp_cert_pem: str = "",
    sp_private_key_env: str = "",
    sp_private_key_encrypted: str = "",
    authn_requests_signed: bool = False,
    want_assertions_signed: bool = True,
    want_response_signed: bool = False,
    nameid_format: str = PERSISTENT_NAMEID_FORMAT,
    subject_attribute: str = "",
    username_attribute: str = "",
    email_attribute: str = "",
    display_name_attribute: str = "",
    clock_skew_seconds: int = 120,
    idp_entity_id: str = "https://idp.example.edu/saml2",
    idp_sso_url: str = "https://idp.example.edu/sso",
    sp_entity_id: str = "",
) -> tuple[LoginProvider, SAMLProviderConfig]:
    provider = LoginProvider.objects.create(
        kind="saml",
        name="Campus SAML",
        enabled=True,
    )
    config = SAMLProviderConfig.objects.create(
        provider=provider,
        idp_entity_id=idp_entity_id,
        idp_sso_url=idp_sso_url,
        idp_x509_cert_pem=idp_cert_pem,
        idp_x509_cert_rollover_pem=rollover_cert_pem,
        sp_entity_id=sp_entity_id,
        sp_x509_cert_pem=sp_cert_pem,
        sp_private_key_env=sp_private_key_env,
        sp_private_key_encrypted=sp_private_key_encrypted,
        authn_requests_signed=authn_requests_signed,
        want_assertions_signed=want_assertions_signed,
        want_response_signed=want_response_signed,
        nameid_format=nameid_format,
        subject_attribute=subject_attribute,
        username_attribute=username_attribute,
        email_attribute=email_attribute,
        display_name_attribute=display_name_attribute,
        clock_skew_seconds=clock_skew_seconds,
    )
    return provider, config


def _iso_utc(dt: datetime) -> str:
    utc = dt.astimezone(UTC)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
    )


class _PermissiveXMLSigner(XMLSigner):
    """Test-only XMLSigner subclass allowing deprecated SHA-1 algorithms to test rejection."""

    def check_deprecated_methods(self) -> None:
        """Skip SHA-1 deprecation guard when constructing negative test vectors."""


def _build_saml_response_element(
    config: SAMLProviderConfig,
    *,
    in_response_to: str,
    response_id: str | None = None,
    assertion_id: str | None = None,
    idp_entity_id: str | None = None,
    assertion_issuer: str | None = None,
    destination: str | None = None,
    recipient: str | None = None,
    audience: str | None = None,
    status_value: str = "urn:oasis:names:tc:SAML:2.0:status:Success",
    nameid: str | None = "saml-user-001",
    nameid_format: str | None = PERSISTENT_NAMEID_FORMAT,
    attributes: dict[str, str | list[str]] | None = None,
    now: datetime | None = None,
    issue_instant: datetime | None = None,
    conditions_not_before: datetime | None = None,
    conditions_not_on_or_after: datetime | None = None,
    subject_not_before: datetime | None = None,
    subject_not_on_or_after: datetime | None = None,
    subject_in_response_to: str | None = None,
    sign_assertion: bool = True,
    sign_response: bool = False,
    idp_key_pem: str | None = None,
    idp_cert_pem: str | None = None,
    response_key_pem: str | None = None,
    response_cert_pem: str | None = None,
    signature_algorithm: str = "rsa-sha256",
    digest_algorithm: str = "sha256",
) -> etree._Element:
    """Build and optionally sign a SAML 2.0 Response XML element."""
    sp_entity_id, acs_url = build_sp_urls(config)
    cur = (now or datetime.now(tz=UTC)).astimezone(UTC)
    resp_id = response_id or f"_resp_{uuid.uuid4().hex}"
    assert_id = assertion_id or f"_assert_{uuid.uuid4().hex}"
    iss_dt = issue_instant or cur
    cond_nb = conditions_not_before or (cur - timedelta(minutes=1))
    cond_noa = conditions_not_on_or_after or (cur + timedelta(minutes=5))
    subj_noa = subject_not_on_or_after or (cur + timedelta(minutes=5))

    resp = etree.Element(
        f"{{{SAML_NS_PROTOCOL}}}Response",
        ID=resp_id,
        Version="2.0",
        IssueInstant=_iso_utc(iss_dt),
        Destination=destination if destination is not None else acs_url,
        InResponseTo=in_response_to,
        nsmap={"samlp": SAML_NS_PROTOCOL, "saml": SAML_NS_ASSERTION},
    )
    resp_iss = etree.SubElement(resp, f"{{{SAML_NS_ASSERTION}}}Issuer")
    resp_iss.text = idp_entity_id if idp_entity_id is not None else config.idp_entity_id

    status_el = etree.SubElement(resp, f"{{{SAML_NS_PROTOCOL}}}Status")
    etree.SubElement(status_el, f"{{{SAML_NS_PROTOCOL}}}StatusCode", Value=status_value)

    assertion = etree.SubElement(
        resp,
        f"{{{SAML_NS_ASSERTION}}}Assertion",
        ID=assert_id,
        Version="2.0",
        IssueInstant=_iso_utc(iss_dt),
    )
    assert_iss = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}Issuer")
    assert_iss.text = assertion_issuer if assertion_issuer is not None else config.idp_entity_id

    subject = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}Subject")
    if nameid is not None:
        nameid_attrs = {"Format": nameid_format} if nameid_format is not None else {}
        nameid_el = etree.SubElement(subject, f"{{{SAML_NS_ASSERTION}}}NameID", **nameid_attrs)
        nameid_el.text = nameid

    sc = etree.SubElement(
        subject,
        f"{{{SAML_NS_ASSERTION}}}SubjectConfirmation",
        Method="urn:oasis:names:tc:SAML:2.0:cm:bearer",
    )
    scd_attribs: dict[str, str] = {
        "NotOnOrAfter": _iso_utc(subj_noa),
        "Recipient": recipient if recipient is not None else acs_url,
        "InResponseTo": subject_in_response_to
        if subject_in_response_to is not None
        else in_response_to,
    }
    if subject_not_before is not None:
        scd_attribs["NotBefore"] = _iso_utc(subject_not_before)
    etree.SubElement(sc, f"{{{SAML_NS_ASSERTION}}}SubjectConfirmationData", **scd_attribs)

    conditions = etree.SubElement(
        assertion,
        f"{{{SAML_NS_ASSERTION}}}Conditions",
        NotBefore=_iso_utc(cond_nb),
        NotOnOrAfter=_iso_utc(cond_noa),
    )
    ar = etree.SubElement(conditions, f"{{{SAML_NS_ASSERTION}}}AudienceRestriction")
    aud_el = etree.SubElement(ar, f"{{{SAML_NS_ASSERTION}}}Audience")
    aud_el.text = audience if audience is not None else sp_entity_id

    etree.SubElement(
        assertion,
        f"{{{SAML_NS_ASSERTION}}}AuthnStatement",
        AuthnInstant=_iso_utc(iss_dt),
    )

    if attributes:
        attr_stmt = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}AttributeStatement")
        for attr_name, raw_val in attributes.items():
            attr_el = etree.SubElement(
                attr_stmt, f"{{{SAML_NS_ASSERTION}}}Attribute", Name=attr_name
            )
            vals = raw_val if isinstance(raw_val, list) else [raw_val]
            for v in vals:
                val_el = etree.SubElement(attr_el, f"{{{SAML_NS_ASSERTION}}}AttributeValue")
                val_el.text = v

    if sign_assertion:
        assert idp_key_pem is not None and idp_cert_pem is not None
        signer_cls = (
            _PermissiveXMLSigner
            if "sha1" in signature_algorithm or "sha1" in digest_algorithm
            else XMLSigner
        )
        signer = signer_cls(
            method=methods.enveloped,
            signature_algorithm=signature_algorithm,
            digest_algorithm=digest_algorithm,
        )
        signed_assertion = signer.sign(
            assertion,
            key=idp_key_pem,
            cert=idp_cert_pem,
            reference_uri=f"#{assert_id}",
        )
        resp.remove(assertion)
        resp.append(signed_assertion)

    if sign_response:
        r_key = response_key_pem or idp_key_pem
        r_cert = response_cert_pem or idp_cert_pem
        assert r_key is not None and r_cert is not None
        signer = XMLSigner(
            method=methods.enveloped,
            signature_algorithm=signature_algorithm,
            digest_algorithm=digest_algorithm,
        )
        resp = signer.sign(
            resp,
            key=r_key,
            cert=r_cert,
            reference_uri=f"#{resp_id}",
        )

    return resp


def _encode_xml(elem: etree._Element) -> str:
    return base64.b64encode(etree.tostring(elem, encoding="UTF-8")).decode("ascii")


def _extract_authn_request_from_location(
    location: str,
) -> tuple[etree._Element, str, dict[str, list[str]]]:
    parsed = urlsplit(location)
    qs = parse_qs(parsed.query)
    raw_deflated = base64.b64decode(qs["SAMLRequest"][0])
    xml_bytes = zlib.decompress(raw_deflated, -15)
    doc = etree.fromstring(xml_bytes)
    return doc, qs["RelayState"][0], qs


# -----------------------------------------------------------------------------
# 1. Models, Constraints, and Clean Validation
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_saml_provider_config_db_constraints_and_clean_rules() -> None:
    """Verify SAMLProviderConfig DB CheckConstraints, validation rules, and site_summary."""
    _, sp_key_pem, sp_cert_pem = _generate_rsa_cert("sp.example.edu")
    _, other_key_pem, other_cert_pem = _generate_rsa_cert("other.example.edu")
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")

    saml_provider = LoginProvider.objects.create(kind="saml", name="Campus SAML")
    assert saml_provider.site_summary == ""

    # DB CheckConstraint: cannot disable both want_assertions_signed and want_response_signed
    with transaction.atomic(), pytest.raises(IntegrityError):
        SAMLProviderConfig.objects.create(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="https://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
            want_assertions_signed=False,
            want_response_signed=False,
        )

    # DB CheckConstraint: clock_skew_seconds <= 300
    with transaction.atomic(), pytest.raises(IntegrityError):
        SAMLProviderConfig.objects.create(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="https://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
            clock_skew_seconds=301,
        )

    # clean() rejects non-saml provider
    oidc_provider = LoginProvider.objects.create(
        kind="oidc", name="OIDC", issuer="https://oidc.example.edu", client_id="c1"
    )
    bad_kind = SAMLProviderConfig(
        provider=oidc_provider,
        idp_entity_id="https://idp.example.edu",
        idp_sso_url="https://idp.example.edu/sso",
        idp_x509_cert_pem=idp_cert_pem,
    )
    with pytest.raises(ValidationError) as exc_info:
        bad_kind.clean()
    assert "provider" in exc_info.value.message_dict

    # clean() enforces HTTPS in production, allows loopback HTTP
    with override_settings(DEBUG=False):
        http_cfg = SAMLProviderConfig(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="http://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
        )
        with pytest.raises(ValidationError) as exc_info:
            http_cfg.clean()
        assert "idp_sso_url" in exc_info.value.message_dict

        loopback_cfg = SAMLProviderConfig(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="http://127.0.0.1:8080/sso",
            idp_x509_cert_pem=idp_cert_pem,
        )
        loopback_cfg.clean()

    # Transient NameID rejected without subject_attribute, accepted with subject_attribute
    transient_cfg = SAMLProviderConfig(
        provider=saml_provider,
        idp_entity_id="https://idp.example.edu",
        idp_sso_url="https://idp.example.edu/sso",
        idp_x509_cert_pem=idp_cert_pem,
        nameid_format=TRANSIENT_NAMEID_FORMAT,
        subject_attribute="",
    )
    with pytest.raises(ValidationError) as exc_info:
        transient_cfg.clean()
    assert "nameid_format" in exc_info.value.message_dict

    transient_cfg.subject_attribute = "eduPersonUniqueId"
    transient_cfg.clean()

    # Invalid PEM certs rejected
    bad_cert_cfg = SAMLProviderConfig(
        provider=saml_provider,
        idp_entity_id="https://idp.example.edu",
        idp_sso_url="https://idp.example.edu/sso",
        idp_x509_cert_pem="not-a-cert",
    )
    with pytest.raises(ValidationError) as exc_info:
        bad_cert_cfg.clean()
    assert "idp_x509_cert_pem" in exc_info.value.message_dict

    # authn_requests_signed pairing & mismatched key/cert detection
    key_storage = secret_store.generate_key()
    with override_settings(ENGAGE_SECRETS_KEYS=(key_storage,)):
        missing_sp = SAMLProviderConfig(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="https://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
            authn_requests_signed=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            missing_sp.clean()
        assert "sp_x509_cert_pem" in exc_info.value.message_dict

        mismatched_sp = SAMLProviderConfig(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="https://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
            authn_requests_signed=True,
            sp_x509_cert_pem=sp_cert_pem,
            sp_private_key_encrypted=secret_store.encrypt(other_key_pem),
        )
        with pytest.raises(ValidationError) as exc_info:
            mismatched_sp.clean()
        assert "sp_x509_cert_pem" in exc_info.value.message_dict

        valid_sp = SAMLProviderConfig.objects.create(
            provider=saml_provider,
            idp_entity_id="https://idp.example.edu",
            idp_sso_url="https://idp.example.edu/sso",
            idp_x509_cert_pem=idp_cert_pem,
            authn_requests_signed=True,
            sp_x509_cert_pem=sp_cert_pem,
            sp_private_key_encrypted=secret_store.encrypt(sp_key_pem),
        )
        valid_sp.clean()
        assert valid_sp.resolve_sp_private_key() == sp_key_pem
        assert "sp_private_key_encrypted" not in repr(valid_sp)
        assert sp_key_pem not in repr(valid_sp)

    saml_provider.refresh_from_db()
    assert saml_provider.site_summary == "https://idp.example.edu"


# -----------------------------------------------------------------------------
# 2. Metadata, SP-Signed AuthnRequest, Happy Paths & Key Rotation
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_saml_metadata_and_public_url_handling(client: Client) -> None:
    """Verify SP metadata XML emission, cert embedding, 404s, and PublicUrlNotConfiguredError."""
    _, _, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    _, _, sp_cert_pem = _generate_rsa_cert("sp.example.edu")
    provider, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        sp_cert_pem=sp_cert_pem,
        authn_requests_signed=True,
        want_assertions_signed=True,
    )

    with override_settings(DEBUG=False, ENGAGE_PUBLIC_BASE_URL="https://engage.example.edu"):
        res = client.get(reverse("identity:saml_metadata", kwargs={"provider_id": provider.id}))
        assert res.status_code == 200
        assert res["Content-Type"] == "application/samlmetadata+xml; charset=utf-8"
        doc = etree.fromstring(res.content)
        expected_entity_id = f"https://engage.example.edu/auth/saml/metadata/{provider.id}/"
        expected_acs = f"https://engage.example.edu/auth/saml/acs/{provider.id}/"
        assert doc.get("entityID") == expected_entity_id
        sp_sso = doc.find(f"{{{SAML_NS_METADATA}}}SPSSODescriptor")
        assert sp_sso is not None
        assert sp_sso.get("AuthnRequestsSigned") == "true"
        assert sp_sso.get("WantAssertionsSigned") == "true"
        assert sp_sso.find(f"{{{SAML_NS_METADATA}}}KeyDescriptor") is not None
        acs = sp_sso.find(f"{{{SAML_NS_METADATA}}}AssertionConsumerService")
        assert acs is not None
        assert acs.get("Binding") == BINDING_HTTP_POST
        assert acs.get("Location") == expected_acs

    # PublicUrlNotConfiguredError returns clean 503
    with override_settings(DEBUG=False, ENGAGE_PUBLIC_BASE_URL=""):
        err_res = client.get(
            reverse("identity:saml_metadata", kwargs={"provider_id": provider.id}),
            HTTP_ACCEPT="application/json",
        )
        assert err_res.status_code == 503
        assert err_res.json()["error"] == "public_url_not_configured"

    # Disabled provider returns 404
    provider.enabled = False
    provider.save(update_fields=["enabled"])
    res_disabled = client.get(
        reverse("identity:saml_metadata", kwargs={"provider_id": provider.id})
    )
    assert res_disabled.status_code == 404


@pytest.mark.django_db
def test_saml_sp_signed_authn_request_and_happy_paths(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SP-signed AuthnRequest, Assertion/Response/Dual-signed flows, and key rollover."""
    idp_key, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    rollover_key, rollover_key_pem, rollover_cert_pem = _generate_rsa_cert(
        "idp-rollover.example.edu"
    )
    sp_key, sp_key_pem, sp_cert_pem = _generate_rsa_cert("sp.example.edu")
    monkeypatch.setenv("TEST_SAML_SP_KEY", sp_key_pem)

    provider, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        rollover_cert_pem=rollover_cert_pem,
        sp_cert_pem=sp_cert_pem,
        sp_private_key_env="TEST_SAML_SP_KEY",
        authn_requests_signed=True,
        want_assertions_signed=True,
        want_response_signed=True,
        email_attribute="mail",
        display_name_attribute="displayName",
        username_attribute="uid",
    )

    # Initiate login -> SP-signed HTTP-Redirect AuthnRequest (over HTTPS with __Host- cookie)
    init_res = client.get(
        f"{reverse('identity:login', kwargs={'provider_id': provider.id})}?next=/events/",
        secure=True,
    )
    assert init_res.status_code == 302
    assert init_res["X-Frame-Options"] == "DENY"
    assert SAML_FLOW_COOKIE_SECURE in init_res.cookies

    authn_doc, relay_state, qs = _extract_authn_request_from_location(init_res["Location"])
    req_id = authn_doc.get("ID")
    assert req_id and req_id.startswith("_")
    assert authn_doc.get("ProtocolBinding") == BINDING_HTTP_POST
    assert "SigAlg" in qs and "Signature" in qs

    # Verify exact HTTP-Redirect query signature over SAMLRequest=...&RelayState=...&SigAlg=...
    raw_query = urlsplit(init_res["Location"]).query
    signed_portion, sig_param = raw_query.rsplit("&Signature=", maxsplit=1)
    assert signed_portion.startswith("SAMLRequest=")
    assert "&RelayState=" in signed_portion
    assert "&SigAlg=" in signed_portion
    from urllib.parse import unquote

    sp_key.public_key().verify(
        base64.b64decode(unquote(sig_param)),
        signed_portion.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    # Dual-signed SAMLResponse using rollover cert on Assertion and primary cert on Response
    resp_xml = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="campus-user-1",
        attributes={"uid": "alice", "mail": "alice@example.edu", "displayName": "Alice Rollover"},
        sign_assertion=True,
        sign_response=True,
        idp_key_pem=rollover_key_pem,
        idp_cert_pem=rollover_cert_pem,
        response_key_pem=idp_key_pem,
        response_cert_pem=idp_cert_pem,
    )
    acs_res = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(resp_xml), "RelayState": relay_state},
        secure=True,
    )
    assert acs_res.status_code == 303
    assert acs_res["Referrer-Policy"] == "no-referrer"
    assert acs_res["X-Frame-Options"] == "DENY"
    complete_url = acs_res["Location"]
    assert "/auth/saml/complete/" in complete_url

    # Hop 2: GET /auth/saml/complete/<token>/
    comp_res = client.get(complete_url, secure=True)
    assert comp_res.status_code == 302
    assert comp_res["Location"] == "/events/"

    account = ProviderAccount.objects.get(provider=provider, external_user_id="campus-user-1")
    assert account.username == "alice"
    assert account.user.email == "alice@example.edu"
    assert account.user.display_name == "Alice Rollover"

    # Single-use completion token replay must fail
    replay_comp = client.get(complete_url, HTTP_ACCEPT="application/json", secure=True)
    assert replay_comp.status_code == 400
    assert replay_comp.json()["error"] == "state_invalid"

    # Also verify Response-signed-only mode & Assertion-signed-only mode directly
    config.want_assertions_signed = False
    config.want_response_signed = True
    config.save()
    resp_only = _build_saml_response_element(
        config,
        in_response_to="_req_resp_only",
        nameid="resp-only-user",
        sign_assertion=False,
        sign_response=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    verified_resp_only = verify_saml_response(
        config, saml_response_b64=_encode_xml(resp_only), expected_request_id="_req_resp_only"
    )
    assert verified_resp_only.profile.external_user_id == "resp-only-user"

    config.want_assertions_signed = True
    config.want_response_signed = False
    config.save()
    assert_only = _build_saml_response_element(
        config,
        in_response_to="_req_assert_only",
        nameid="assert-only-user",
        sign_assertion=True,
        sign_response=False,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    verified_assert_only = verify_saml_response(
        config, saml_response_b64=_encode_xml(assert_only), expected_request_id="_req_assert_only"
    )
    assert verified_assert_only.profile.external_user_id == "assert-only-user"


# -----------------------------------------------------------------------------
# 3. Hardened XML / Cryptographic / Protocol Attack Vectors
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_saml_rejects_xsw_wrapping_and_signature_placement_attacks() -> None:
    """Reject XSW cloned assertions, nested assertions, and misplaced signatures."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    _, config = _create_saml_provider(idp_cert_pem=idp_cert_pem, want_assertions_signed=True)
    req_id = "_req_xsw"

    # 1. Two Assertions (signed legitimate + unsigned evil clone)
    base_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="legit-user",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    evil_assertion = etree.SubElement(
        base_resp,
        f"{{{SAML_NS_ASSERTION}}}Assertion",
        ID="_evil_clone",
        Version="2.0",
        IssueInstant=_iso_utc(datetime.now(tz=UTC)),
    )
    evil_iss = etree.SubElement(evil_assertion, f"{{{SAML_NS_ASSERTION}}}Issuer")
    evil_iss.text = config.idp_entity_id
    with pytest.raises(SAMLVerificationError, match="exactly one Assertion"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(base_resp), expected_request_id=req_id
        )

    # 2. Signed Assertion wrapped inside samlp:Extensions (not direct child of Response)
    wrapped_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="legit-user",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    assertion = wrapped_resp.find(f"{{{SAML_NS_ASSERTION}}}Assertion")
    assert assertion is not None
    wrapped_resp.remove(assertion)
    ext = etree.SubElement(wrapped_resp, f"{{{SAML_NS_PROTOCOL}}}Extensions")
    ext.append(assertion)
    with pytest.raises(SAMLVerificationError, match="direct child of Response"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(wrapped_resp), expected_request_id=req_id
        )

    # 3. Signature located outside Response or Assertion (e.g. inside Extensions)
    sig_outside = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="legit-user",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    assertion2 = sig_outside.find(f"{{{SAML_NS_ASSERTION}}}Assertion")
    assert assertion2 is not None
    sig = assertion2.find(f"{{{DS_NS}}}Signature")
    assert sig is not None
    assertion2.remove(sig)
    ext2 = etree.SubElement(sig_outside, f"{{{SAML_NS_PROTOCOL}}}Extensions")
    ext2.append(sig)
    with pytest.raises(SAMLVerificationError, match="Unexpected XML signature placement"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(sig_outside), expected_request_id=req_id
        )


@pytest.mark.django_db
def test_saml_rejects_comments_pis_doctype_xxe_duplicate_ids_and_encrypted_elements() -> None:
    """Reject XML comments (CVE-2017-11427), PIs, DOCTYPE/XXE, dup IDs, and Encrypted* nodes."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    _, config = _create_saml_provider(idp_cert_pem=idp_cert_pem)
    req_id = "_req_xml_hardening"

    valid_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        response_id="_r1",
        assertion_id="_a1",
        nameid="alice",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    valid_xml_str = etree.tostring(valid_resp, encoding="unicode")

    # 1. XML comment inside NameID (CVE-2017-11427)
    comment_xml = valid_xml_str.replace("alice</", "alice<!--@evil.com--></")
    with pytest.raises(SAMLVerificationError, match="comments and processing instructions"):
        verify_saml_response(
            config,
            saml_response_b64=base64.b64encode(comment_xml.encode("utf-8")).decode("ascii"),
            expected_request_id=req_id,
        )

    # 2. ProcessingInstruction inside document or before root
    pi_xml = "<?xml-stylesheet type='text/xsl' href='evil.xsl'?>" + valid_xml_str
    with pytest.raises(SAMLVerificationError, match="comments and processing instructions"):
        verify_saml_response(
            config,
            saml_response_b64=base64.b64encode(pi_xml.encode("utf-8")).decode("ascii"),
            expected_request_id=req_id,
        )

    # 3. DOCTYPE / XXE declaration
    xxe_xml = '<!DOCTYPE Response [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>' + valid_xml_str
    with pytest.raises(SAMLVerificationError, match="DOCTYPE"):
        verify_saml_response(
            config,
            saml_response_b64=base64.b64encode(xxe_xml.encode("utf-8")).decode("ascii"),
            expected_request_id=req_id,
        )

    # 4. Duplicate ID / Id / id / xml:id collision across elements
    dup_id_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        response_id="_same_id",
        assertion_id="_a2",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    status_el = dup_id_resp.find(f"{{{SAML_NS_PROTOCOL}}}Status")
    assert status_el is not None
    status_el.set("{http://www.w3.org/XML/1998/namespace}id", "_same_id")
    with pytest.raises(SAMLVerificationError, match="Duplicate XML ID"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(dup_id_resp), expected_request_id=req_id
        )

    # 5. EncryptedAssertion and EncryptedID rejected
    enc_assert_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    etree.SubElement(enc_assert_resp, f"{{{SAML_NS_ASSERTION}}}EncryptedAssertion")
    with pytest.raises(SAMLVerificationError, match="Encrypted SAML"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(enc_assert_resp), expected_request_id=req_id
        )

    enc_id_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    subj = enc_id_resp.find(f".//{{{SAML_NS_ASSERTION}}}Subject")
    assert subj is not None
    etree.SubElement(subj, f"{{{SAML_NS_ASSERTION}}}EncryptedID")
    with pytest.raises(SAMLVerificationError, match="Encrypted SAML"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(enc_id_resp), expected_request_id=req_id
        )


@pytest.mark.django_db
def test_saml_rejects_bad_signatures_algos_tampered_dual_sig_and_untrusted_keyinfo() -> None:
    """Reject untrusted KeyInfo cert, tampered dual-sig, SHA-1, and HMAC signatures."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    _, attacker_key_pem, attacker_cert_pem = _generate_rsa_cert("attacker.evil.example")
    _, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        want_assertions_signed=True,
        want_response_signed=False,
    )
    req_id = "_req_crypto"

    # 1. Attacker signs with attacker key & embeds attacker cert in <KeyInfo>
    attacker_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        idp_key_pem=attacker_key_pem,
        idp_cert_pem=attacker_cert_pem,
    )
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(attacker_resp), expected_request_id=req_id
        )

    # 2. Dual-signed where Response signature is valid but Assertion signature is tampered
    dual_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        sign_response=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    # Tamper Assertion SignatureValue without breaking XML structure
    assertion_sig_val = dual_resp.find(
        f".//{{{SAML_NS_ASSERTION}}}Assertion/{{{DS_NS}}}Signature/{{{DS_NS}}}SignatureValue"
    )
    assert assertion_sig_val is not None and assertion_sig_val.text
    assertion_sig_val.text = "A" * len(assertion_sig_val.text)
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(dual_resp), expected_request_id=req_id
        )

    # 3. SHA-1 digest and RSA-SHA1 signature rejected
    sha1_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
        signature_algorithm="rsa-sha1",
        digest_algorithm="sha1",
    )
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(sha1_resp), expected_request_id=req_id
        )

    # 4. HMAC-SHA256 signature rejected
    hmac_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=False,
        sign_response=False,
    )
    assertion = hmac_resp.find(f"{{{SAML_NS_ASSERTION}}}Assertion")
    assert assertion is not None
    hmac_signer = XMLSigner(
        method=methods.enveloped,
        signature_algorithm="hmac-sha256",
        digest_algorithm="sha256",
    )
    signed_hmac = hmac_signer.sign(
        assertion,
        key=b"shared-hmac-secret-at-least-32-bytes!",
        reference_uri=f"#{assertion.get('ID')}",
    )
    hmac_resp.remove(assertion)
    hmac_resp.append(signed_hmac)
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config, saml_response_b64=_encode_xml(hmac_resp), expected_request_id=req_id
        )


@pytest.mark.django_db
def test_saml_rejects_semantic_and_window_violations_and_oversized_payload(client: Client) -> None:
    """Reject wrong Audience/Recipient/Destination/InResponseTo/Issuer/Status and expiry."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        clock_skew_seconds=60,
    )
    req_id = "_req_sem"
    now = datetime.now(tz=UTC)

    bad_cases: list[tuple[dict[str, Any], str]] = [
        ({"audience": "https://other-sp.example.edu"}, "AudienceRestriction"),
        ({"recipient": "https://evil.example.edu/acs"}, "Recipient"),
        ({"destination": "https://evil.example.edu/acs"}, "Destination"),
        ({"in_response_to": "_wrong_req_id"}, "InResponseTo"),
        ({"subject_in_response_to": "_wrong_req_id"}, "SubjectConfirmationData InResponseTo"),
        ({"idp_entity_id": "https://wrong-idp.example.edu"}, "Response Issuer"),
        ({"assertion_issuer": "https://wrong-idp.example.edu"}, "Assertion Issuer"),
        ({"status_value": "urn:oasis:names:tc:SAML:2.0:status:Requester"}, "Success status"),
        ({"conditions_not_on_or_after": now - timedelta(seconds=61)}, "Conditions have expired"),
        (
            {"subject_not_on_or_after": now - timedelta(seconds=61)},
            "SubjectConfirmationData has expired",
        ),
        ({"conditions_not_before": now + timedelta(seconds=61)}, "Conditions are not yet valid"),
        (
            {"nameid": "transient-id-1", "nameid_format": TRANSIENT_NAMEID_FORMAT},
            "Transient SAML NameID",
        ),
    ]

    for overrides, expected_msg in bad_cases:
        resp_el = _build_saml_response_element(
            config,
            in_response_to=overrides.pop("in_response_to", req_id),
            now=now,
            sign_assertion=True,
            idp_key_pem=idp_key_pem,
            idp_cert_pem=idp_cert_pem,
            **overrides,
        )
        with pytest.raises(SAMLVerificationError, match=expected_msg):
            verify_saml_response(
                config,
                saml_response_b64=_encode_xml(resp_el),
                expected_request_id=req_id,
                now=now,
            )

    # Within clock skew (e.g., expired 30s ago when skew=60s) is accepted!
    within_skew_el = _build_saml_response_element(
        config,
        in_response_to=req_id,
        now=now,
        conditions_not_on_or_after=now - timedelta(seconds=30),
        subject_not_on_or_after=now - timedelta(seconds=30),
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    ok_res = verify_saml_response(
        config, saml_response_b64=_encode_xml(within_skew_el), expected_request_id=req_id, now=now
    )
    assert ok_res.profile.external_user_id == "saml-user-001"

    # Oversized > 512 KiB rejected before decode and in ACS view
    oversized_b64 = "A" * (MAX_SAML_RESPONSE_BYTES + 1)
    with pytest.raises(SAMLVerificationError, match="512 KiB"):
        verify_saml_response(config, saml_response_b64=oversized_b64, expected_request_id=req_id)

    acs_oversized = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": oversized_b64, "RelayState": "rs"},
        HTTP_ACCEPT="application/json",
    )
    assert acs_oversized.status_code == 400
    assert acs_oversized.json()["error"] == "saml_invalid"


@pytest.mark.django_db
def test_saml_replay_and_cookie_binding_enforcement(client: Client) -> None:
    """Verify SAMLReplay blocks re-use across fresh SAMLAttempts and cookie mismatch is rejected."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(idp_cert_pem=idp_cert_pem)

    # Flow 1: initiate and capture request_id & relay_state
    init1 = client.get(reverse("identity:login", kwargs={"provider_id": provider.id}), secure=True)
    doc1, relay1, _ = _extract_authn_request_from_location(init1["Location"])
    req_id1 = doc1.get("ID")
    assert req_id1

    resp1 = _build_saml_response_element(
        config,
        in_response_to=req_id1,
        response_id="_fixed_resp_id",
        assertion_id="_fixed_assert_id",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    b64_resp1 = _encode_xml(resp1)

    # Missing / wrong flow cookie on ACS is rejected
    client_no_cookie = Client()
    bad_cookie_res = client_no_cookie.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": b64_resp1, "RelayState": relay1},
        HTTP_ACCEPT="application/json",
        secure=True,
    )
    assert bad_cookie_res.status_code == 400
    assert bad_cookie_res.json()["error"] == "state_invalid"

    # Valid ACS succeeds and records SAMLReplay rows
    acs1 = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": b64_resp1, "RelayState": relay1},
        secure=True,
    )
    assert acs1.status_code == 303
    complete_url1 = acs1["Location"]

    # Missing / wrong flow cookie on /auth/saml/complete/<token>/ is rejected
    bad_comp = client_no_cookie.get(complete_url1, HTTP_ACCEPT="application/json", secure=True)
    assert bad_comp.status_code == 400
    assert bad_comp.json()["error"] == "state_invalid"

    # Complete with valid cookie
    ok_comp = client.get(complete_url1, secure=True)
    assert ok_comp.status_code == 302
    assert SAMLReplay.objects.filter(provider=provider).count() == 2

    # Replay attempt even with a brand-new SAMLAttempt (same Assertion ID) is blocked by SAMLReplay!
    init2 = client.get(reverse("identity:login", kwargs={"provider_id": provider.id}), secure=True)
    doc2, relay2, _ = _extract_authn_request_from_location(init2["Location"])
    req_id2 = doc2.get("ID")
    assert req_id2

    replayed_assert_resp = _build_saml_response_element(
        config,
        in_response_to=req_id2,
        response_id="_new_resp_id",
        assertion_id="_fixed_assert_id",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    replay_res = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(replayed_assert_resp), "RelayState": relay2},
        HTTP_ACCEPT="application/json",
        secure=True,
    )
    assert replay_res.status_code == 400
    assert replay_res.json()["error"] == "saml_replay"


@pytest.mark.django_db
def test_saml_secure_cookie_uses_host_prefix_in_production() -> None:
    """Verify __Host-engage_saml_flow is enforced with Secure; SameSite=None when DEBUG=False."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(idp_cert_pem=idp_cert_pem)

    with override_settings(
        DEBUG=False,
        ENGAGE_INSECURE_LOCAL=False,
        ENGAGE_PUBLIC_BASE_URL="https://engage.example.edu",
    ):
        secure_client = Client()
        init_res = secure_client.get(
            reverse("identity:login", kwargs={"provider_id": provider.id}),
            secure=True,
        )
        assert init_res.status_code == 302
        assert SAML_FLOW_COOKIE_SECURE in init_res.cookies
        cookie = init_res.cookies[SAML_FLOW_COOKIE_SECURE]
        assert cookie["secure"] is True
        assert cookie["samesite"] == "None"
        assert cookie["httponly"] is True
        assert cookie["path"] == "/"

    with override_settings(
        DEBUG=True,
        ENGAGE_INSECURE_LOCAL=True,
        ENGAGE_PUBLIC_BASE_URL="http://engage.example.edu",
    ):
        insecure_client = Client()
        init_http = insecure_client.get(
            reverse("identity:login", kwargs={"provider_id": provider.id})
        )
        assert init_http.status_code == 302
        assert SAML_FLOW_COOKIE_INSECURE in init_http.cookies
        lax_cookie = init_http.cookies[SAML_FLOW_COOKIE_INSECURE]
        assert not lax_cookie["secure"]
        assert lax_cookie["samesite"] == "Lax"
        assert lax_cookie["httponly"] is True
        assert lax_cookie["path"] == "/"


# -----------------------------------------------------------------------------
# 4. 2-Hop SameSite=Lax Multi-Context Preservation Test
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_saml_two_hop_preserves_existing_session_and_launch_grant_across_cross_site_post() -> None:
    """Simulate cross-site POST (no session cookie) followed by same-site 303 GET hop."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        email_attribute="mail",
        display_name_attribute="displayName",
    )

    # Pre-existing user + session + prior LaunchGrant (Course 1)
    user = User.objects.create_user(email="multi@example.edu", display_name="Multi User")
    ProviderAccount.objects.create(
        provider=provider,
        external_user_id="saml-multi-1",
        user=user,
        username="multi",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-saml-1",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx1 = LTIContext.objects.create(deployment=dep, context_id="course-1", title="Course 1")
    ctx2 = LTIContext.objects.create(deployment=dep, context_id="course-2", title="Course 2")

    browser = Client()
    browser.force_login(user)
    # Create an active LaunchGrant in this session for ctx1 and persist cycled session key
    session = browser.session
    prior_launch = PendingLaunch.objects.create(
        token_hash=_digest("prior-tok"),
        correlation_hash=_digest("prior-corr"),
        registration=reg,
        deployment=dep,
        context=ctx1,
        subject="lti-multi-sub",
        resource_link_id="rl-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    req_for_grant = type("Req", (), {"session": session, "user": user})()
    prior_grant = issue_launch_grant(req_for_grant, prior_launch, user)
    session.save()
    browser.cookies[settings.SESSION_COOKIE_NAME] = session.session_key or ""

    # Now user launches Course 2 from LMS -> PendingLaunch + lti:continue
    raw_token2 = "pending-tok-course2"
    raw_corr2 = "corr-course2"
    PendingLaunch.objects.create(
        token_hash=_digest(raw_token2),
        correlation_hash=_digest(raw_corr2),
        registration=reg,
        deployment=dep,
        context=ctx2,
        subject="lti-multi-sub",
        resource_link_id="rl-2",
        recognized_roles=["Learner"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    browser.cookies[CORRELATION_COOKIE] = raw_corr2

    cont_res = browser.get(reverse("lti:continue", kwargs={"token": raw_token2}), secure=True)
    assert cont_res.status_code == 302
    authn_doc, relay_state, _ = _extract_authn_request_from_location(cont_res["Location"])
    req_id = authn_doc.get("ID")
    assert req_id

    flow_cookie_val = browser.cookies[SAML_FLOW_COOKIE_SECURE].value
    session_cookie_val = browser.cookies[settings.SESSION_COOKIE_NAME].value

    # Cross-site POST to /auth/saml/acs/: simulate SameSite=Lax dropping session cookie!
    cross_site_client = Client()
    cross_site_client.cookies[SAML_FLOW_COOKIE_SECURE] = flow_cookie_val
    resp_xml = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="saml-multi-1",
        attributes={"mail": "multi@example.edu", "displayName": "Multi User"},
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    acs_res = cross_site_client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(resp_xml), "RelayState": relay_state},
        secure=True,
    )
    assert acs_res.status_code == 303
    complete_url = acs_res["Location"]

    # Same-site top-level GET /auth/saml/complete/<token>/: sends session & flow cookie!
    browser.cookies[settings.SESSION_COOKIE_NAME] = session_cookie_val
    comp_res = browser.get(complete_url, secure=True)
    assert comp_res.status_code == 302
    assert comp_res["Location"] == reverse("identity:confirm_link")
    prompt_res = browser.get(comp_res["Location"], secure=True)
    assert prompt_res.status_code == 200
    assert b"Continue and link account" in prompt_res.content

    comp_doc = etree.HTML(prompt_res.content)
    confirm_token = comp_doc.xpath("//input[@name='token']")[0].get("value")
    assert confirm_token
    confirm_res = browser.post(
        reverse("identity:confirm_link"),
        {"token": confirm_token, "decision": "confirm"},
        secure=True,
    )
    assert confirm_res.status_code == 302
    assert confirm_res["Location"] == f"/c/{ctx2.id}/"

    # Both LaunchGrants (Course 1 prior + Course 2 new) are active under the cycled session!
    final_session_digest = hashlib.sha256(
        browser.cookies[settings.SESSION_COOKIE_NAME].value.encode()
    ).hexdigest()
    prior_grant.refresh_from_db()
    assert prior_grant.revoked_at is None
    assert LaunchGrant.objects.filter(
        user=user,
        context=ctx1,
        session_key=final_session_digest,
        revoked_at__isnull=True,
    ).exists()
    assert LaunchGrant.objects.filter(
        user=user,
        context=ctx2,
        session_key=final_session_digest,
        revoked_at__isnull=True,
    ).exists()
    assert LTIIdentity.objects.filter(registration=reg, subject="lti-multi-sub", user=user).exists()


# -----------------------------------------------------------------------------
# 5. Operational Commands & Admin Integration Tests
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_saml_reencrypt_secrets_and_admin_inline(admin_client: Client) -> None:
    """Verify admin encrypted SP key input and engage_reencrypt_secrets rotation."""
    key_a = secret_store.generate_key()
    key_b = secret_store.generate_key()
    _, idp_cert_pem = _generate_rsa_cert("idp.example.edu")[1:]
    _, sp_key_pem, sp_cert_pem = _generate_rsa_cert("sp.example.edu")

    provider = LoginProvider.objects.create(kind="saml", name="Admin SAML", enabled=True)

    with override_settings(ENGAGE_SECRETS_KEYS=(key_a,)):
        change_url = reverse("admin:identity_loginprovider_change", args=[provider.pk])
        assert admin_client.get(change_url).status_code == 200

        post_res = admin_client.post(
            change_url,
            {
                "name": "Admin SAML",
                "kind": "saml",
                "enabled": "on",
                "base_url": "",
                "internal_base_url": "",
                "issuer": "",
                "discovery_url": "",
                "scopes": "",
                "client_id": "",
                "client_secret_env": "",
                "saml_config-TOTAL_FORMS": "1",
                "saml_config-INITIAL_FORMS": "0",
                "saml_config-MIN_NUM_FORMS": "0",
                "saml_config-MAX_NUM_FORMS": "1",
                "saml_config-0-idp_entity_id": "https://idp.example.edu",
                "saml_config-0-idp_sso_url": "https://idp.example.edu/sso",
                "saml_config-0-idp_x509_cert_pem": idp_cert_pem,
                "saml_config-0-idp_x509_cert_rollover_pem": "",
                "saml_config-0-sp_entity_id": "",
                "saml_config-0-sp_x509_cert_pem": sp_cert_pem,
                "saml_config-0-sp_private_key_env": "",
                "saml_config-0-sp_private_key": sp_key_pem,
                "saml_config-0-authn_requests_signed": "on",
                "saml_config-0-want_assertions_signed": "on",
                "saml_config-0-nameid_format": PERSISTENT_NAMEID_FORMAT,
                "saml_config-0-subject_attribute": "",
                "saml_config-0-username_attribute": "",
                "saml_config-0-email_attribute": "",
                "saml_config-0-display_name_attribute": "",
                "saml_config-0-clock_skew_seconds": "120",
            },
        )
        assert post_res.status_code == 302
        config = SAMLProviderConfig.objects.get(provider=provider)
        assert config.sp_private_key_encrypted
        assert sp_key_pem.strip() not in config.sp_private_key_encrypted
        assert config.resolve_sp_private_key() == sp_key_pem.strip()

    before_cipher = config.sp_private_key_encrypted
    out = io.StringIO()
    with override_settings(ENGAGE_SECRETS_KEYS=(key_b, key_a)):
        call_command("engage_reencrypt_secrets", "--dry-run", stdout=out)
        config.refresh_from_db()
        assert config.sp_private_key_encrypted == before_cipher
        call_command("engage_reencrypt_secrets", stdout=out)

    config.refresh_from_db()
    assert config.sp_private_key_encrypted != before_cipher
    with override_settings(ENGAGE_SECRETS_KEYS=(key_b,)):
        assert config.resolve_sp_private_key() == sp_key_pem.strip()


@pytest.mark.django_db
def test_purge_expired_handles_saml_attempts_replays_and_pending_launches() -> None:
    """Verify engage_purge_expired deletes expired SAML rows without purging active replays/hops."""
    _, _, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, _ = _create_saml_provider(idp_cert_pem=idp_cert_pem)
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-purge-saml",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-purge")
    now = timezone.now()

    # PendingLaunch kept because SAMLAttempt has active 2-hop completion window
    pl_active_hop = PendingLaunch.objects.create(
        token_hash=_digest("pl-active-hop"),
        correlation_hash=_digest("corr-active-hop"),
        registration=reg,
        deployment=dep,
        subject="sub-hop",
        resource_link_id="rl-hop",
        expires_at=now - timedelta(minutes=1),
    )
    attempt_active_hop = SAMLAttempt.objects.create(
        provider=provider,
        request_id="_req_active_hop",
        relay_state_hash="1" * 64,
        browser_binding_hash="b" * 64,
        pending_launch=pl_active_hop,
        expires_at=now - timedelta(minutes=1),
        consumed_at=now - timedelta(seconds=30),
        completion_token_hash="c" * 64,
        completion_expires_at=now + timedelta(seconds=30),
    )

    # Expired SAMLAttempt (both expires_at and completion_expires_at in past) -> purged
    attempt_expired = SAMLAttempt.objects.create(
        provider=provider,
        request_id="_req_expired",
        relay_state_hash="2" * 64,
        browser_binding_hash="d" * 64,
        expires_at=now - timedelta(minutes=10),
        consumed_at=now - timedelta(minutes=9),
        completion_token_hash="e" * 64,
        completion_expires_at=now - timedelta(minutes=8),
    )

    # Unexpired SAMLReplay -> NEVER deleted early; expired SAMLReplay -> purged
    replay_active = SAMLReplay.objects.create(
        provider=provider,
        token_id_hash="a" * 64,
        expires_at=now + timedelta(minutes=10),
    )
    replay_expired = SAMLReplay.objects.create(
        provider=provider,
        token_id_hash="f" * 64,
        expires_at=now - timedelta(seconds=1),
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    text = out.getvalue()

    assert "SAMLAttempt: 1 row(s) purged." in text
    assert "SAMLReplay: 1 row(s) purged." in text
    assert PendingLaunch.objects.filter(pk=pl_active_hop.pk).exists()
    assert SAMLAttempt.objects.filter(pk=attempt_active_hop.pk).exists()
    assert not SAMLAttempt.objects.filter(pk=attempt_expired.pk).exists()
    assert SAMLReplay.objects.filter(pk=replay_active.pk).exists()
    assert not SAMLReplay.objects.filter(pk=replay_expired.pk).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_engage_doctor_saml_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify engage_doctor validates healthy, expired-cert, and HTTP-prod SAML configs."""
    monkeypatch.setattr("django.conf.settings.DEBUG", False)
    monkeypatch.setattr(
        "django.conf.settings.SECRET_KEY", "a-secure-secret-key-for-doctor-testing-12345"
    )
    monkeypatch.setattr(
        "django.conf.settings.SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https")
    )
    monkeypatch.setattr("django.conf.settings.ENGAGE_PUBLIC_BASE_URL", "https://engage.example.edu")

    _, _, good_cert_pem = _generate_rsa_cert("idp-good.example.edu")
    provider, config = _create_saml_provider(idp_cert_pem=good_cert_pem)

    out_ok = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_ok)
    assert "primary IdP X.509 certificate is valid." in out_ok.getvalue()
    assert "SAML SP configured" in out_ok.getvalue()

    # Expired IdP cert & HTTP SSO URL in prod fail
    _, _, expired_cert_pem = _generate_rsa_cert(
        "idp-expired.example.edu",
        not_before_delta=timedelta(days=-10),
        not_after_delta=timedelta(days=-1),
    )
    config.idp_x509_cert_pem = expired_cert_pem
    config.idp_sso_url = "http://idp.example.edu/sso"
    config.save()

    out_fail = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_fail)
    text = out_fail.getvalue()
    assert "primary IdP X.509 certificate has expired." in text
    assert "SAML idp_sso_url must use https:// outside local development." in text

    # Unsupported Ed25519 SP key & not-yet-valid SP cert fail both clean() and doctor
    ed_key = ed25519.Ed25519PrivateKey.generate()
    ed_key_pem = ed_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    _, _, future_sp_cert_pem = _generate_rsa_cert(
        "sp-future.example.edu",
        not_before_delta=timedelta(days=2),
        not_after_delta=timedelta(days=10),
    )
    monkeypatch.setenv("BAD_ED_SP_KEY", ed_key_pem)
    config.idp_x509_cert_pem = good_cert_pem
    config.idp_sso_url = "https://idp.example.edu/sso"
    config.authn_requests_signed = True
    config.sp_x509_cert_pem = future_sp_cert_pem
    config.sp_private_key_env = "BAD_ED_SP_KEY"
    config.save()

    with pytest.raises(ValidationError) as exc_info:
        config.clean()
    assert "sp_private_key_env" in exc_info.value.message_dict

    out_sp_fail = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_sp_fail)
    sp_text = out_sp_fail.getvalue()
    assert "SAML SP X.509 certificate is not yet valid." in sp_text
    assert "SAML SP private key must use RSA or ECDSA." in sp_text


@pytest.mark.django_db
def test_saml_malformed_xmldsig_rsa_pss_keyvalue_extreme_timestamps_and_unsigned_multi_issuer(
    client: Client,
) -> None:
    """Verify SignXML/lxml edge cases return 400 SAMLVerificationError, never 500 or Overflow."""
    idp_key, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(idp_cert_pem=idp_cert_pem)

    # 1. Malformed <ds:Signature> (schema-invalid <ds:Bogus/> -> DocumentInvalid)
    bad_schema_resp = _build_saml_response_element(
        config,
        in_response_to="_req_malformed",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    sig_el = bad_schema_resp.find(f".//{{{DS_NS}}}Signature")
    assert sig_el is not None
    etree.SubElement(sig_el, f"{{{DS_NS}}}Bogus")
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config,
            saml_response_b64=_encode_xml(bad_schema_resp),
            expected_request_id="_req_malformed",
        )

    # Also prove ACS POST returns 400 (never 500) on malformed Signature
    init_res = client.get(
        reverse("identity:login", kwargs={"provider_id": provider.id}), secure=True
    )
    doc, relay_state, _ = _extract_authn_request_from_location(init_res["Location"])
    req_id = doc.get("ID") or ""
    bad_schema_for_acs = _build_saml_response_element(
        config,
        in_response_to=req_id,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    sig_el_acs = bad_schema_for_acs.find(f".//{{{DS_NS}}}Signature")
    assert sig_el_acs is not None
    etree.SubElement(sig_el_acs, f"{{{DS_NS}}}Bogus")
    acs_bad_res = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(bad_schema_for_acs), "RelayState": relay_state},
        HTTP_ACCEPT="application/json",
        secure=True,
    )
    assert acs_bad_res.status_code == 400
    assert acs_bad_res.json()["error"] == "saml_invalid"

    # 2. Empty <ds:SignatureValue/> (passes XSD with .text=None -> TypeError in b64decode)
    empty_sig_resp = _build_saml_response_element(
        config,
        in_response_to="_req_empty_sig",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    sig_val = empty_sig_resp.find(f".//{{{DS_NS}}}Signature/{{{DS_NS}}}SignatureValue")
    assert sig_val is not None
    sig_val.text = None
    with pytest.raises(SAMLVerificationError, match="signature verification failed"):
        verify_saml_response(
            config,
            saml_response_b64=_encode_xml(empty_sig_resp),
            expected_request_id="_req_empty_sig",
        )

    # 3. RSA-PSS (SHA256_RSA_MGF1) + <ds:RSAKeyValue> passes with ignore_ambiguous_key_info=True
    pss_resp = _build_saml_response_element(
        config,
        in_response_to="_req_pss",
        nameid="pss-user-1",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
        signature_algorithm="sha256-rsa-MGF1",
    )
    key_info = pss_resp.find(f".//{{{DS_NS}}}Signature/{{{DS_NS}}}KeyInfo")
    assert key_info is not None
    pub_nums = idp_key.public_key().public_numbers()
    kv = etree.SubElement(key_info, f"{{{DS_NS}}}KeyValue")
    rkv = etree.SubElement(kv, f"{{{DS_NS}}}RSAKeyValue")
    mod = etree.SubElement(rkv, f"{{{DS_NS}}}Modulus")
    mod.text = base64.b64encode(
        pub_nums.n.to_bytes((pub_nums.n.bit_length() + 7) // 8, "big")
    ).decode("ascii")
    exp = etree.SubElement(rkv, f"{{{DS_NS}}}Exponent")
    exp.text = base64.b64encode(
        pub_nums.e.to_bytes((pub_nums.e.bit_length() + 7) // 8, "big")
    ).decode("ascii")
    verified_pss = verify_saml_response(
        config, saml_response_b64=_encode_xml(pss_resp), expected_request_id="_req_pss"
    )
    assert verified_pss.profile.external_user_id == "pss-user-1"

    # 4. Extreme timestamps 9999-12-31T23:59:59Z / 0001-01-01T00:00:00Z do not OverflowError
    max_dt = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
    min_dt = datetime(1, 1, 1, 0, 0, 0, tzinfo=UTC)
    extreme_resp = _build_saml_response_element(
        config,
        in_response_to="_req_extreme_dt",
        nameid="extreme-dt-user",
        conditions_not_before=min_dt,
        conditions_not_on_or_after=max_dt,
        subject_not_before=min_dt,
        subject_not_on_or_after=max_dt,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    verified_extreme = verify_saml_response(
        config, saml_response_b64=_encode_xml(extreme_resp), expected_request_id="_req_extreme_dt"
    )
    assert verified_extreme.profile.external_user_id == "extreme-dt-user"

    # 5. Multiple <saml:Issuer> elements on unsigned Response rejected
    multi_iss_resp = _build_saml_response_element(
        config,
        in_response_to="_req_multi_iss",
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    extra_iss = etree.Element(f"{{{SAML_NS_ASSERTION}}}Issuer")
    extra_iss.text = config.idp_entity_id
    multi_iss_resp.insert(1, extra_iss)
    with pytest.raises(SAMLVerificationError, match="Multiple Issuer elements"):
        verify_saml_response(
            config,
            saml_response_b64=_encode_xml(multi_iss_resp),
            expected_request_id="_req_multi_iss",
        )

    # 6. saml_complete_view errors include Referrer-Policy: no-referrer & Cache-Control: no-store
    comp_err = client.get(
        reverse("identity:saml_complete", kwargs={"token": "nonexistent-token"}),
        HTTP_ACCEPT="application/json",
        secure=True,
    )
    assert comp_err.status_code == 400
    assert comp_err["Referrer-Policy"] == "no-referrer"
    assert "no-store" in comp_err["Cache-Control"]


@pytest.mark.django_db
def test_saml_ecdsa_sp_authn_request_and_ecdsa_idp_assertion(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ECDSA P-256 SP AuthnRequest signing and ECDSA P-256 IdP assertion verification."""
    idp_ec_key, idp_ec_key_pem, idp_ec_cert_pem = _generate_ec_cert("idp-ec.example.edu")
    sp_ec_key, sp_ec_key_pem, sp_ec_cert_pem = _generate_ec_cert("sp-ec.example.edu")
    monkeypatch.setenv("TEST_EC_SP_KEY", sp_ec_key_pem)

    provider, config = _create_saml_provider(
        idp_cert_pem=idp_ec_cert_pem,
        sp_cert_pem=sp_ec_cert_pem,
        sp_private_key_env="TEST_EC_SP_KEY",
        authn_requests_signed=True,
        want_assertions_signed=True,
    )

    init_res = client.get(
        f"{reverse('identity:login', kwargs={'provider_id': provider.id})}?next=/events/",
        secure=True,
    )
    assert init_res.status_code == 302
    authn_doc, relay_state, qs = _extract_authn_request_from_location(init_res["Location"])
    req_id = authn_doc.get("ID") or ""
    assert qs["SigAlg"] == ["http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha256"]

    from urllib.parse import unquote

    raw_query = urlsplit(init_res["Location"]).query
    signed_portion, sig_param = raw_query.rsplit("&Signature=", maxsplit=1)
    raw_sig = base64.b64decode(unquote(sig_param))
    assert len(raw_sig) == 64
    r_val = int.from_bytes(raw_sig[:32], "big")
    s_val = int.from_bytes(raw_sig[32:], "big")
    sp_ec_key.public_key().verify(
        encode_dss_signature(r_val, s_val),
        signed_portion.encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )

    ec_resp = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="ec-user-42",
        attributes={"mail": "ec@example.edu", "displayName": "EC User"},
        sign_assertion=True,
        idp_key_pem=idp_ec_key_pem,
        idp_cert_pem=idp_ec_cert_pem,
        signature_algorithm="ecdsa-sha256",
    )
    acs_res = client.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(ec_resp), "RelayState": relay_state},
        secure=True,
    )
    assert acs_res.status_code == 303
    comp_res = client.get(acs_res["Location"], secure=True)
    assert comp_res.status_code == 302
    assert comp_res["Location"] == "/events/"
    assert ProviderAccount.objects.filter(provider=provider, external_user_id="ec-user-42").exists()


@pytest.mark.django_db
def test_saml_first_binding_confirmation_cancel_preserves_unlinked_and_anonymous() -> None:
    """Canceling /auth/confirm-link/ after SAML auth creates no LTIIdentity and stays anonymous."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        email_attribute="mail",
        display_name_attribute="displayName",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-saml-cancel",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-cancel")
    ctx = LTIContext.objects.create(deployment=dep, context_id="course-cancel", title="Cancel 101")

    raw_token = "pending-tok-saml-cancel"
    raw_corr = "corr-saml-cancel"
    PendingLaunch.objects.create(
        token_hash=_digest(raw_token),
        correlation_hash=_digest(raw_corr),
        registration=reg,
        deployment=dep,
        context=ctx,
        subject="lti-saml-cancel-sub",
        resource_link_id="rl-cancel",
        recognized_roles=["Learner"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    browser = Client()
    browser.cookies[CORRELATION_COOKIE] = raw_corr

    cont_res = browser.get(reverse("lti:continue", kwargs={"token": raw_token}), secure=True)
    assert cont_res.status_code == 302
    authn_doc, relay_state, _ = _extract_authn_request_from_location(cont_res["Location"])
    req_id = authn_doc.get("ID")
    assert req_id

    resp_xml = _build_saml_response_element(
        config,
        in_response_to=req_id,
        nameid="saml-cancel-user",
        attributes={"mail": "cancel@example.edu", "displayName": "Cancel User"},
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    acs_res = browser.post(
        reverse("identity:saml_acs", kwargs={"provider_id": provider.id}),
        {"SAMLResponse": _encode_xml(resp_xml), "RelayState": relay_state},
        secure=True,
    )
    assert acs_res.status_code == 303

    comp_res = browser.get(acs_res["Location"], secure=True)
    assert comp_res.status_code == 302
    assert comp_res["Location"] == reverse("identity:confirm_link")
    prompt_res = browser.get(comp_res["Location"], secure=True)
    assert prompt_res.status_code == 200
    assert "_auth_user_id" not in browser.session

    comp_doc = etree.HTML(prompt_res.content)
    confirm_token = comp_doc.xpath("//input[@name='token']")[0].get("value")
    assert confirm_token
    cancel_res = browser.post(
        reverse("identity:confirm_link"),
        {"token": confirm_token, "decision": "cancel"},
        secure=True,
    )
    assert cancel_res.status_code == 302
    assert cancel_res["Location"] == "/login"
    assert "_auth_user_id" not in browser.session
    assert not LTIIdentity.objects.filter(registration=reg, subject="lti-saml-cancel-sub").exists()


@pytest.mark.django_db
def test_saml_nameid_format_enforced_unless_subject_attribute_configured() -> None:
    """Reject missing or mismatched NameID Format when subject_attribute is empty."""
    _, idp_key_pem, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    _, config = _create_saml_provider(
        idp_cert_pem=idp_cert_pem,
        nameid_format=PERSISTENT_NAMEID_FORMAT,
        subject_attribute="",
    )
    now = datetime.now(tz=UTC)

    # Matching NameID Format passes
    matching_el = _build_saml_response_element(
        config,
        in_response_to="_req_match",
        nameid="user-match",
        nameid_format=PERSISTENT_NAMEID_FORMAT,
        now=now,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    matched = verify_saml_response(
        config,
        saml_response_b64=_encode_xml(matching_el),
        expected_request_id="_req_match",
        now=now,
    )
    assert matched.profile.external_user_id == "user-match"

    # Mismatched NameID Format fails
    mismatched_el = _build_saml_response_element(
        config,
        in_response_to="_req_mismatch",
        nameid="user@example.edu",
        nameid_format=EMAIL_ADDRESS_NAMEID_FORMAT,
        now=now,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    with pytest.raises(SAMLVerificationError, match="NameID Format does not match"):
        verify_saml_response(
            config,
            saml_response_b64=_encode_xml(mismatched_el),
            expected_request_id="_req_mismatch",
            now=now,
        )

    # Missing NameID Format attribute fails
    missing_fmt_el = _build_saml_response_element(
        config,
        in_response_to="_req_missing_fmt",
        nameid="user-no-fmt",
        nameid_format=None,
        now=now,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    with pytest.raises(SAMLVerificationError, match="NameID Format does not match"):
        verify_saml_response(
            config,
            saml_response_b64=_encode_xml(missing_fmt_el),
            expected_request_id="_req_missing_fmt",
            now=now,
        )

    # With subject_attribute configured, mismatched NameID Format is allowed
    config.subject_attribute = "uid"
    config.save(update_fields=["subject_attribute"])
    attr_el = _build_saml_response_element(
        config,
        in_response_to="_req_attr",
        nameid="user@example.edu",
        nameid_format=EMAIL_ADDRESS_NAMEID_FORMAT,
        attributes={"uid": "stable-uid-123"},
        now=now,
        sign_assertion=True,
        idp_key_pem=idp_key_pem,
        idp_cert_pem=idp_cert_pem,
    )
    attr_res = verify_saml_response(
        config,
        saml_response_b64=_encode_xml(attr_el),
        expected_request_id="_req_attr",
        now=now,
    )
    assert attr_res.profile.external_user_id == "stable-uid-123"


# -----------------------------------------------------------------------------
# SSO failure budget: live attempts bound to the browser pass a spent budget
# -----------------------------------------------------------------------------


def _start_saml_flow(learner: Client, provider: LoginProvider) -> str:
    """Start a SAML login in ``learner`` and return the RelayState it was issued.

    Args:
        learner: Test client that holds the flow cookie set by the login redirect.
        provider: The enabled SAML provider.

    Returns:
        The RelayState value of the live SAMLAttempt.
    """
    init = learner.get(reverse("identity:login", kwargs={"provider_id": provider.id}), secure=True)
    _doc, relay_state, _ = _extract_authn_request_from_location(init["Location"])
    return relay_state


@pytest.mark.django_db
def test_saml_budget_admits_only_the_relay_state_bound_to_this_browser(client: Client) -> None:
    """A spent ACS budget refuses strangers but admits the RelayState bound to the learner."""
    _, _, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, _config = _create_saml_provider(idp_cert_pem=idp_cert_pem)
    acs = reverse("identity:saml_acs", kwargs={"provider_id": provider.id})
    learner = Client()
    relay_state = _start_saml_flow(learner, provider)
    json_accept = {"HTTP_ACCEPT": "application/json"}

    with override_settings(ENGAGE_THROTTLE_SAML_ACS="1/min"):
        unknown = Client().post(
            acs, {"SAMLResponse": "not-a-response", "RelayState": "unknown"}, secure=True
        )
        assert unknown.status_code == 400
        # A stranger holding the same RelayState has no flow cookie, so the ACS is refused.
        stranger = Client().post(
            acs, {"SAMLResponse": "not-a-response", "RelayState": relay_state}, secure=True
        )
        assert stranger.status_code == 429
        # The learner's own browser is admitted past the spent budget. The garbage assertion then
        # fails verification, and that failure is counted.
        admitted = learner.post(
            acs,
            {"SAMLResponse": "not-a-response", "RelayState": relay_state},
            secure=True,
            **json_accept,
        )

    assert admitted.status_code == 400
    assert admitted.json()["error"] == "saml_invalid"


@pytest.mark.django_db
def test_saml_matched_attempt_is_capped_while_the_budget_is_spent(client: Client) -> None:
    """A live RelayState admitted past a spent budget gets MATCHED_ATTEMPT_RATE tries, then 429."""
    _, _, idp_cert_pem = _generate_rsa_cert("idp.example.edu")
    provider, _config = _create_saml_provider(idp_cert_pem=idp_cert_pem)
    acs = reverse("identity:saml_acs", kwargs={"provider_id": provider.id})
    learner = Client()
    relay_state = _start_saml_flow(learner, provider)
    payload = {"SAMLResponse": "not-a-response", "RelayState": relay_state}
    allowance, _period = parse_rate(MATCHED_ATTEMPT_RATE)

    with override_settings(ENGAGE_THROTTLE_SAML_ACS="1/min"):
        assert (
            Client()
            .post(acs, {"SAMLResponse": "x", "RelayState": "unknown"}, secure=True)
            .status_code
            == 400
        )
        for _ in range(allowance):
            assert learner.post(acs, payload, secure=True).status_code == 400
        capped = learner.post(acs, payload, secure=True)

    assert capped.status_code == 429
    assert int(capped["Retry-After"]) >= 1
