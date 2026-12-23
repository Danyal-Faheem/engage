"""Hardened SAML 2.0 Service Provider core: metadata, AuthnRequest, and ACS verification."""

from __future__ import annotations

import base64
import re
import secrets
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from django.urls import reverse
from lxml import etree
from signxml import SignatureConfiguration, XMLVerifier
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from signxml.exceptions import SignXMLException

from engage.identity.adapters.base import Profile
from engage.identity.models import TRANSIENT_NAMEID_FORMAT, SAMLProviderConfig
from engage.lti.services import public_base_url

MAX_SAML_RESPONSE_BYTES = 512 * 1024  # 512 KiB

SAML_NS_PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML_NS_ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"
SAML_NS_METADATA = "urn:oasis:names:tc:SAML:2.0:metadata"
DS_NS = "http://www.w3.org/2000/09/xmldsig#"
XENC_NS = "http://www.w3.org/2001/04/xmlenc#"
XML_ID_ATTR = "{http://www.w3.org/XML/1998/namespace}id"

BINDING_HTTP_POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
STATUS_SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER_CONFIRMATION_METHOD = "urn:oasis:names:tc:SAML:2.0:cm:bearer"

RSA_SHA256_SIGALG = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
ECDSA_SHA256_SIGALG = "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha256"
ECDSA_SHA384_SIGALG = "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha384"
ECDSA_SHA512_SIGALG = "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha512"

ALLOWED_SIGNATURE_METHODS: frozenset[SignatureMethod] = frozenset(
    {
        SignatureMethod.RSA_SHA256,
        SignatureMethod.RSA_SHA384,
        SignatureMethod.RSA_SHA512,
        SignatureMethod.ECDSA_SHA256,
        SignatureMethod.ECDSA_SHA384,
        SignatureMethod.ECDSA_SHA512,
        SignatureMethod.SHA256_RSA_MGF1,
        SignatureMethod.SHA384_RSA_MGF1,
        SignatureMethod.SHA512_RSA_MGF1,
    }
)

ALLOWED_DIGEST_ALGORITHMS: frozenset[DigestAlgorithm] = frozenset(
    {
        DigestAlgorithm.SHA256,
        DigestAlgorithm.SHA384,
        DigestAlgorithm.SHA512,
    }
)

ALLOWED_TRANSFORMS: frozenset[str] = frozenset(
    {
        "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
        "http://www.w3.org/2001/10/xml-exc-c14n#",
        "http://www.w3.org/2001/10/xml-exc-c14n#WithComments",
        "http://www.w3.org/2006/12/xml-c14n11",
        "http://www.w3.org/2006/12/xml-c14n11#WithComments",
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315",
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315#WithComments",
    }
)

_FALLBACK_USERNAME_ATTRS: tuple[str, ...] = (
    "uid",
    "urn:oid:0.9.2342.19200300.100.1.1",
    "eduPersonPrincipalName",
    "urn:oid:1.3.6.1.4.1.5923.1.1.1.6",
    "username",
)
_FALLBACK_EMAIL_ATTRS: tuple[str, ...] = (
    "email",
    "mail",
    "urn:oid:0.9.2342.19200300.100.1.3",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
)
_FALLBACK_DISPLAY_NAME_ATTRS: tuple[str, ...] = (
    "displayName",
    "urn:oid:2.16.840.1.113730.3.1.241",
    "cn",
    "urn:oid:2.5.4.3",
    "name",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
)
_SAML_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_RESPONSE_ISSUE_MAX_AGE = timedelta(minutes=15)
_REPLAY_MIN_TTL = timedelta(minutes=5)


class SAMLError(Exception):
    """Base error for SAML SP operations."""


class SAMLConfigurationError(SAMLError):
    """Raised when SAML provider configuration or SP signing material is invalid."""


class SAMLVerificationError(SAMLError):
    """Raised when an incoming SAMLResponse fails security or semantic validation."""


@dataclass(frozen=True)
class SAMLVerifiedResult:
    """Verified user profile and replay protection metadata extracted from a SAMLResponse."""

    profile: Profile
    response_id: str
    assertion_id: str
    replay_expires_at: datetime


def _strict_xml_parser() -> etree.XMLParser:
    """Return a hardened lxml XMLParser that blocks external entities, DTDs, and huge trees."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        load_dtd=False,
        huge_tree=False,
    )


def build_sp_urls(config: SAMLProviderConfig) -> tuple[str, str]:
    """Compute canonical SP EntityID and Assertion Consumer Service URL.

    Args:
        config: SAMLProviderConfig for an enabled SAML LoginProvider.

    Returns:
        Tuple of ``(sp_entity_id, acs_url)``.

    Raises:
        PublicUrlNotConfiguredError: If ``ENGAGE_PUBLIC_BASE_URL`` is unusable.
    """
    base = public_base_url()
    metadata_path = reverse("identity:saml_metadata", kwargs={"provider_id": config.provider_id})
    acs_path = reverse("identity:saml_acs", kwargs={"provider_id": config.provider_id})
    sp_entity_id = config.sp_entity_id.strip() or f"{base}{metadata_path}"
    acs_url = f"{base}{acs_path}"
    return sp_entity_id, acs_url


def render_sp_metadata(config: SAMLProviderConfig) -> bytes:
    """Render SAML 2.0 SP EntityDescriptor XML metadata for an IdP administrator.

    Args:
        config: Configured SAMLProviderConfig.

    Returns:
        UTF-8 encoded XML metadata document bytes.

    Raises:
        PublicUrlNotConfiguredError: If ``ENGAGE_PUBLIC_BASE_URL`` is unusable.
        SAMLConfigurationError: If configured SP certificate PEM cannot be parsed.
    """
    sp_entity_id, acs_url = build_sp_urls(config)

    nsmap: dict[str, str] = {
        "md": SAML_NS_METADATA,
        "ds": DS_NS,
    }
    entity_desc = etree.Element(
        f"{{{SAML_NS_METADATA}}}EntityDescriptor",
        entityID=sp_entity_id,
        nsmap=nsmap,
    )
    sp_sso = etree.SubElement(
        entity_desc,
        f"{{{SAML_NS_METADATA}}}SPSSODescriptor",
        AuthnRequestsSigned="true" if config.authn_requests_signed else "false",
        WantAssertionsSigned="true" if config.want_assertions_signed else "false",
        protocolSupportEnumeration=SAML_NS_PROTOCOL,
    )

    if config.sp_x509_cert_pem.strip():
        try:
            cert = x509.load_pem_x509_certificate(config.sp_x509_cert_pem.encode("utf-8"))
        except Exception as exc:
            raise SAMLConfigurationError("Configured SP X.509 certificate is invalid.") from exc
        cert_b64 = base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")
        key_desc = etree.SubElement(sp_sso, f"{{{SAML_NS_METADATA}}}KeyDescriptor", use="signing")
        key_info = etree.SubElement(key_desc, f"{{{DS_NS}}}KeyInfo")
        x509_data = etree.SubElement(key_info, f"{{{DS_NS}}}X509Data")
        x509_cert = etree.SubElement(x509_data, f"{{{DS_NS}}}X509Certificate")
        x509_cert.text = cert_b64

    if config.nameid_format.strip():
        nameid_el = etree.SubElement(sp_sso, f"{{{SAML_NS_METADATA}}}NameIDFormat")
        nameid_el.text = config.nameid_format.strip()

    etree.SubElement(
        sp_sso,
        f"{{{SAML_NS_METADATA}}}AssertionConsumerService",
        Binding=BINDING_HTTP_POST,
        Location=acs_url,
        index="0",
        isDefault="true",
    )

    return etree.tostring(entity_desc, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _load_sp_signing_key(
    private_key_pem: str,
) -> tuple[rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey, str]:
    """Load an SP signing key once and resolve its XML-DSig SigAlg URI."""
    try:
        private_key = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"), password=None
        )
    except Exception as exc:
        raise SAMLConfigurationError("Failed to load SP signing private key.") from exc

    if isinstance(private_key, rsa.RSAPrivateKey):
        return private_key, RSA_SHA256_SIGALG

    if isinstance(private_key, ec.EllipticCurvePrivateKey):
        key_size = private_key.curve.key_size
        if key_size <= 256:
            return private_key, ECDSA_SHA256_SIGALG
        if key_size <= 384:
            return private_key, ECDSA_SHA384_SIGALG
        return private_key, ECDSA_SHA512_SIGALG

    raise SAMLConfigurationError("Unsupported SP private key algorithm; expected RSA or ECDSA.")


def _sign_http_redirect_query(
    signed_query: str,
    private_key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey,
) -> bytes:
    """Sign an HTTP-Redirect query string using a loaded RSA or ECDSA SP private key.

    Args:
        signed_query: Exact ASCII query string ``SAMLRequest=...&RelayState=...&SigAlg=...``.
        private_key: Loaded RSA or EC private key.

    Returns:
        Raw signature bytes (PKCS#1 v1.5 for RSA, fixed-width ``r || s`` for ECDSA).
    """
    payload = signed_query.encode("ascii")
    if isinstance(private_key, rsa.RSAPrivateKey):
        return private_key.sign(payload, padding.PKCS1v15(), hashes.SHA256())

    key_size = private_key.curve.key_size
    if key_size <= 256:
        hash_alg: hashes.HashAlgorithm = hashes.SHA256()
    elif key_size <= 384:
        hash_alg = hashes.SHA384()
    else:
        hash_alg = hashes.SHA512()
    coord_size = (key_size + 7) // 8
    der_sig = private_key.sign(payload, ec.ECDSA(hash_alg))
    r_val, s_val = decode_dss_signature(der_sig)
    return r_val.to_bytes(coord_size, "big") + s_val.to_bytes(coord_size, "big")


def build_authn_request_redirect(
    config: SAMLProviderConfig,
    *,
    relay_state: str,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Build a SAML 2.0 AuthnRequest HTTP-Redirect URL and request ID.

    Args:
        config: Configured SAMLProviderConfig.
        relay_state: Opaque per-attempt RelayState string.
        now: Optional timestamp override for deterministic tests.

    Returns:
        Tuple of ``(redirect_url, request_id)``.

    Raises:
        PublicUrlNotConfiguredError: If ``ENGAGE_PUBLIC_BASE_URL`` is unusable.
        SAMLConfigurationError: If SP signing is enabled without a usable private key.
    """
    sp_entity_id, acs_url = build_sp_urls(config)
    issued_at = (now or timezone_utc_now()).astimezone(UTC)
    issue_instant = (
        f"{issued_at.year:04d}-{issued_at.month:02d}-{issued_at.day:02d}"
        f"T{issued_at.hour:02d}:{issued_at.minute:02d}:{issued_at.second:02d}Z"
    )
    request_id = f"_{secrets.token_hex(24)}"

    nsmap = {"samlp": SAML_NS_PROTOCOL, "saml": SAML_NS_ASSERTION}
    authn_req = etree.Element(
        f"{{{SAML_NS_PROTOCOL}}}AuthnRequest",
        ID=request_id,
        Version="2.0",
        IssueInstant=issue_instant,
        Destination=config.idp_sso_url,
        ProtocolBinding=BINDING_HTTP_POST,
        AssertionConsumerServiceURL=acs_url,
        nsmap=nsmap,
    )
    issuer_el = etree.SubElement(authn_req, f"{{{SAML_NS_ASSERTION}}}Issuer")
    issuer_el.text = sp_entity_id

    if config.nameid_format.strip():
        etree.SubElement(
            authn_req,
            f"{{{SAML_NS_PROTOCOL}}}NameIDPolicy",
            Format=config.nameid_format.strip(),
            AllowCreate="true",
        )

    xml_bytes = etree.tostring(authn_req, encoding="UTF-8", xml_declaration=False)
    compressor = zlib.compressobj(level=9, wbits=-15)
    deflated = compressor.compress(xml_bytes) + compressor.flush()
    saml_request_b64 = base64.b64encode(deflated).decode("ascii")

    query_parts = [
        f"SAMLRequest={quote(saml_request_b64, safe='')}",
        f"RelayState={quote(relay_state, safe='')}",
    ]

    if config.authn_requests_signed:
        key_pem = config.resolve_sp_private_key().strip()
        if not key_pem:
            raise SAMLConfigurationError(
                "AuthnRequest signing is enabled, but no SP private key could be resolved."
            )
        loaded_key, sig_alg = _load_sp_signing_key(key_pem)
        query_parts.append(f"SigAlg={quote(sig_alg, safe='')}")
        signed_query = "&".join(query_parts)
        raw_sig = _sign_http_redirect_query(signed_query, loaded_key)
        sig_b64 = base64.b64encode(raw_sig).decode("ascii")
        query_string = f"{signed_query}&Signature={quote(sig_b64, safe='')}"
    else:
        query_string = "&".join(query_parts)

    sep = "&" if "?" in config.idp_sso_url else "?"
    return f"{config.idp_sso_url}{sep}{query_string}", request_id


def timezone_utc_now() -> datetime:
    """Return current UTC-aware datetime."""
    return datetime.now(tz=UTC)


def _decode_saml_response(saml_response_b64: str) -> bytes:
    """Validate payload size and decode Base64 SAMLResponse bytes."""
    if not isinstance(saml_response_b64, str) or not saml_response_b64.strip():
        raise SAMLVerificationError("Missing SAMLResponse payload.")
    if len(saml_response_b64.encode("utf-8")) > MAX_SAML_RESPONSE_BYTES:
        raise SAMLVerificationError("SAMLResponse payload exceeds 512 KiB limit.")

    compact_b64 = re.sub(r"\s+", "", saml_response_b64)
    try:
        raw_xml = base64.b64decode(compact_b64, validate=True)
    except Exception as exc:
        raise SAMLVerificationError("SAMLResponse is not valid Base64.") from exc

    if not raw_xml or len(raw_xml) > MAX_SAML_RESPONSE_BYTES:
        raise SAMLVerificationError("Decoded SAMLResponse XML exceeds 512 KiB limit.")
    return raw_xml


def _parse_hardened_xml(raw_xml: bytes) -> etree._Element:
    """Parse XML strictly while rejecting DOCTYPEs, comments, and processing instructions."""
    parser = _strict_xml_parser()
    try:
        root = etree.fromstring(raw_xml, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise SAMLVerificationError("SAMLResponse XML is malformed or unsafe.") from exc

    docinfo = root.getroottree().docinfo
    if getattr(docinfo, "doctype", ""):
        raise SAMLVerificationError("DOCTYPE declarations are forbidden in SAML XML.")

    for sibling in _root_siblings(root):
        if _is_forbidden_xml_node(sibling):
            raise SAMLVerificationError("XML comments and processing instructions are forbidden.")

    for node in root.iter():
        if _is_forbidden_xml_node(node):
            raise SAMLVerificationError("XML comments and processing instructions are forbidden.")

    return root


def _root_siblings(root: etree._Element) -> list[etree._Element]:
    """Collect any top-level sibling nodes before or after the XML root element."""
    siblings: list[etree._Element] = []
    prev = root.getprevious()
    while prev is not None:
        siblings.append(prev)
        prev = prev.getprevious()
    nxt = root.getnext()
    while nxt is not None:
        siblings.append(nxt)
        nxt = nxt.getnext()
    return siblings


def _is_forbidden_xml_node(node: etree._Element) -> bool:
    """Return True if node is an XML comment or processing instruction."""
    return (
        node.tag is etree.Comment
        or node.tag is etree.ProcessingInstruction
        or isinstance(node, (etree._Comment, etree._ProcessingInstruction))
    )


def _enforce_unique_xml_ids(root: etree._Element) -> None:
    """Reject empty or duplicate ID-like attributes across the entire XML document."""
    seen: set[str] = set()
    id_attrs = ("ID", "Id", "id", XML_ID_ATTR)
    for elem in root.iter():
        for attr_name in id_attrs:
            if attr_name in elem.attrib:
                val = elem.get(attr_name) or ""
                if not val or val != val.strip() or any(ch.isspace() for ch in val):
                    raise SAMLVerificationError(f"Invalid XML {attr_name} attribute value.")
                if val in seen:
                    raise SAMLVerificationError("Duplicate XML ID attribute detected.")
                seen.add(val)


def _parse_saml_datetime(raw: str | None, *, field_name: str) -> datetime:
    """Parse a strict SAML 2.0 ISO-8601 timestamp into a UTC-aware datetime."""
    if not raw or not _SAML_DATETIME_RE.match(raw.strip()):
        raise SAMLVerificationError(f"Invalid or missing SAML timestamp: {field_name}.")
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise SAMLVerificationError(f"Unparseable SAML timestamp: {field_name}.") from exc
    if parsed.tzinfo is None:
        raise SAMLVerificationError(f"Timezone required on SAML timestamp: {field_name}.")
    return parsed.astimezone(UTC)


def _strict_leaf_text(elem: etree._Element, *, label: str) -> str:
    """Extract stripped text from a leaf element, rejecting any nested child elements."""
    if len(elem) > 0:
        raise SAMLVerificationError(f"Unexpected nested elements inside SAML {label}.")
    parts = [
        chunk if isinstance(chunk, str) else chunk.decode("utf-8") for chunk in elem.itertext()
    ]
    return "".join(parts).strip()


def _validate_signature_reference(sig_elem: etree._Element, target_id: str) -> None:
    """Ensure SignedInfo has exactly one Reference matching #target_id with safe Transforms."""
    signed_info = sig_elem.find(f"{{{DS_NS}}}SignedInfo")
    if signed_info is None:
        raise SAMLVerificationError("Signature missing SignedInfo element.")
    references = signed_info.findall(f"{{{DS_NS}}}Reference")
    if len(references) != 1:
        raise SAMLVerificationError("Signature must contain exactly one Reference.")
    ref = references[0]
    if ref.get("URI") != f"#{target_id}":
        raise SAMLVerificationError("Signature Reference URI does not match target ID.")

    transforms_el = ref.find(f"{{{DS_NS}}}Transforms")
    if transforms_el is not None:
        for transform in transforms_el.findall(f"{{{DS_NS}}}Transform"):
            alg = transform.get("Algorithm", "")
            if alg not in ALLOWED_TRANSFORMS:
                raise SAMLVerificationError(f"Disallowed XML signature transform: {alg}.")


def _load_idp_certificates(config: SAMLProviderConfig) -> list[x509.Certificate]:
    """Load primary and optional rollover IdP X.509 certificates from PEM."""
    certs: list[x509.Certificate] = []
    for raw_pem in (config.idp_x509_cert_pem, config.idp_x509_cert_rollover_pem):
        pem = (raw_pem or "").strip()
        if not pem:
            continue
        try:
            certs.append(x509.load_pem_x509_certificate(pem.encode("utf-8")))
        except Exception as exc:
            raise SAMLConfigurationError("Configured IdP X.509 certificate is invalid.") from exc
    if not certs:
        raise SAMLConfigurationError("No IdP X.509 certificate is configured.")
    return certs


def _safe_add_timedelta(dt: datetime, delta: timedelta) -> datetime:
    """Add a positive timedelta to a UTC datetime, clamping at datetime.max."""
    try:
        return dt + delta
    except OverflowError:
        return datetime.max.replace(tzinfo=UTC)


def _safe_sub_timedelta(dt: datetime, delta: timedelta) -> datetime:
    """Subtract a positive timedelta from a UTC datetime, clamping at datetime.min."""
    try:
        return dt - delta
    except OverflowError:
        return datetime.min.replace(tzinfo=UTC)


def _verify_element_signature(
    root: etree._Element,
    *,
    certs: list[x509.Certificate],
    location_xpath: str,
    now: datetime,
) -> etree._Element:
    """Verify one XML signature at ``location_xpath`` against pinned IdP certificates."""
    expect_config = SignatureConfiguration(
        require_x509=True,
        location=location_xpath,
        expect_references=1,
        signature_methods=ALLOWED_SIGNATURE_METHODS,
        digest_algorithms=ALLOWED_DIGEST_ALGORITHMS,
        ignore_ambiguous_key_info=True,
        verification_time=now,
    )
    parser = _strict_xml_parser()
    last_error: Exception | None = None
    for cert in certs:
        try:
            result = XMLVerifier().verify(
                root,
                x509_cert=cert,
                expect_config=expect_config,
                id_attribute="ID",
                parser=parser,
            )
            if isinstance(result, list):
                if len(result) != 1:
                    raise SAMLVerificationError("Unexpected signature verification result count.")
                signed_node = result[0].signed_xml
            else:
                signed_node = result.signed_xml
            if signed_node is None:
                raise SAMLVerificationError("Verified signature returned no signed XML.")
            return signed_node
        except (
            SignXMLException,
            etree.LxmlError,
            ValueError,
            TypeError,
            NotImplementedError,
        ) as exc:
            last_error = exc
            continue
    raise SAMLVerificationError(
        "XML signature verification failed against configured IdP certificates."
    ) from last_error


def _extract_attributes(assertion: etree._Element) -> dict[str, list[str]]:
    """Extract SAML AttributeStatement attributes keyed by Name and FriendlyName."""
    attrs: dict[str, list[str]] = {}
    for attr_stmt in assertion.findall(f"{{{SAML_NS_ASSERTION}}}AttributeStatement"):
        for attr in attr_stmt.findall(f"{{{SAML_NS_ASSERTION}}}Attribute"):
            values: list[str] = []
            for val_el in attr.findall(f"{{{SAML_NS_ASSERTION}}}AttributeValue"):
                val_text = _strict_leaf_text(val_el, label="AttributeValue")
                if val_text:
                    values.append(val_text)
            if not values:
                continue
            name = (attr.get("Name") or "").strip()
            friendly = (attr.get("FriendlyName") or "").strip()
            if name:
                attrs.setdefault(name, []).extend(values)
            if friendly and friendly != name:
                attrs.setdefault(friendly, []).extend(values)
    return attrs


def _first_attr(attrs: dict[str, list[str]], names: tuple[str, ...]) -> str:
    """Return the first non-empty attribute value matching any candidate name."""
    for name in names:
        vals = attrs.get(name)
        if vals:
            return vals[0]
    return ""


def identifies_by_mail_attribute(config: SAMLProviderConfig) -> bool:
    """Check whether the attribute that identifies people is the one with their email address.

    Args:
        config: The SAML settings of a login provider.

    Returns:
        True when the subject attribute is the email attribute, or a usual name of one.
    """
    usual = (*_FALLBACK_EMAIL_ATTRS, "emailAddress")
    names = {name.casefold() for name in (config.email_attribute.strip(), *usual)}
    subject = config.subject_attribute.strip().casefold()
    return bool(subject) and subject in names


def verify_saml_response(
    config: SAMLProviderConfig,
    *,
    saml_response_b64: str,
    expected_request_id: str,
    now: datetime | None = None,
) -> SAMLVerifiedResult:
    """Verify an incoming HTTP-POST SAMLResponse and extract a sanitized user Profile.

    Enforces size bounds, strict XML parsing (no DTD/entities/comments/PIs), document-wide
    unique IDs, anti-XSW assertion placement, asymmetric-only pinned-cert signature validation,
    and SAML 2.0 Issuer/Audience/Recipient/InResponseTo/time-window checks.

    Args:
        config: SAMLProviderConfig for the target LoginProvider.
        saml_response_b64: Base64-encoded SAMLResponse POST form parameter.
        expected_request_id: AuthnRequest ID bound to the active SAMLAttempt.
        now: Optional UTC timestamp override for deterministic tests.

    Returns:
        SAMLVerifiedResult containing the Profile and replay cache metadata.

    Raises:
        PublicUrlNotConfiguredError: If ``ENGAGE_PUBLIC_BASE_URL`` is unusable.
        SAMLConfigurationError: If configured IdP certificates are unusable.
        SAMLVerificationError: If any security, signature, or semantic check fails.
    """
    current_time = (now or timezone_utc_now()).astimezone(UTC)
    skew = timedelta(seconds=config.clock_skew_seconds)
    sp_entity_id, expected_acs_url = build_sp_urls(config)
    idp_certs = _load_idp_certificates(config)

    raw_xml = _decode_saml_response(saml_response_b64)
    root = _parse_hardened_xml(raw_xml)

    if root.tag != f"{{{SAML_NS_PROTOCOL}}}Response":
        raise SAMLVerificationError("Root XML element is not a SAML 2.0 Response.")
    if root.get("Version") != "2.0":
        raise SAMLVerificationError("Unsupported SAML Response Version.")

    _enforce_unique_xml_ids(root)

    response_id = (root.get("ID") or "").strip()
    if not response_id:
        raise SAMLVerificationError("SAML Response missing ID attribute.")
    if root.get("InResponseTo") != expected_request_id:
        raise SAMLVerificationError("SAML Response InResponseTo does not match AuthnRequest ID.")
    if root.get("Destination") != expected_acs_url:
        raise SAMLVerificationError("SAML Response Destination does not match ACS URL.")

    resp_issue_instant = _parse_saml_datetime(
        root.get("IssueInstant"), field_name="Response.IssueInstant"
    )
    earliest_valid = _safe_sub_timedelta(current_time, skew)
    latest_valid = _safe_add_timedelta(current_time, skew)
    if resp_issue_instant > latest_valid:
        raise SAMLVerificationError("SAML Response IssueInstant is in the future.")
    if resp_issue_instant < _safe_sub_timedelta(earliest_valid, _RESPONSE_ISSUE_MAX_AGE):
        raise SAMLVerificationError("SAML Response IssueInstant is too old.")

    for elem in root.iter():
        if elem.tag in (
            f"{{{SAML_NS_ASSERTION}}}EncryptedAssertion",
            f"{{{SAML_NS_ASSERTION}}}EncryptedID",
            f"{{{XENC_NS}}}EncryptedData",
        ):
            raise SAMLVerificationError("Encrypted SAML assertions and IDs are not supported.")

    statuses = root.findall(f"{{{SAML_NS_PROTOCOL}}}Status")
    if len(statuses) != 1:
        raise SAMLVerificationError("SAML Response must contain exactly one Status element.")
    status_codes = statuses[0].findall(f"{{{SAML_NS_PROTOCOL}}}StatusCode")
    if len(status_codes) != 1 or status_codes[0].get("Value") != STATUS_SUCCESS:
        raise SAMLVerificationError("SAML Response did not report Success status.")

    # Anti-XSW: require exactly one Assertion in the entire document, as direct child of Response.
    all_assertions = list(root.iter(f"{{{SAML_NS_ASSERTION}}}Assertion"))
    if len(all_assertions) != 1:
        raise SAMLVerificationError("SAML Response must contain exactly one Assertion.")
    assertion = all_assertions[0]
    if assertion.getparent() is not root:
        raise SAMLVerificationError("SAML Assertion must be a direct child of Response.")
    if assertion.get("Version") != "2.0":
        raise SAMLVerificationError("Unsupported SAML Assertion Version.")
    assertion_id = (assertion.get("ID") or "").strip()
    if not assertion_id:
        raise SAMLVerificationError("SAML Assertion missing ID attribute.")

    # Locate every ds:Signature across the entire document and validate placement & counts.
    all_sigs = list(root.iter(f"{{{DS_NS}}}Signature"))
    if not (1 <= len(all_sigs) <= 2):
        raise SAMLVerificationError("SAML Response must contain 1 or 2 XML signatures.")

    response_sigs: list[etree._Element] = []
    assertion_sigs: list[etree._Element] = []
    for sig in all_sigs:
        parent = sig.getparent()
        if parent is root:
            response_sigs.append(sig)
        elif parent is assertion:
            assertion_sigs.append(sig)
        else:
            raise SAMLVerificationError("Unexpected XML signature placement.")

    if len(response_sigs) > 1 or len(assertion_sigs) > 1:
        raise SAMLVerificationError("Duplicate XML signatures on Response or Assertion.")

    response_sig = response_sigs[0] if response_sigs else None
    assertion_sig = assertion_sigs[0] if assertion_sigs else None

    if config.want_response_signed and response_sig is None:
        raise SAMLVerificationError("Response signature is required by provider configuration.")
    if config.want_assertions_signed and assertion_sig is None:
        raise SAMLVerificationError("Assertion signature is required by provider configuration.")
    if response_sig is None and assertion_sig is None:
        raise SAMLVerificationError("SAML Response contains no valid signature.")

    verified_response_node: etree._Element | None = None
    verified_assertion_node: etree._Element | None = None

    if response_sig is not None:
        _validate_signature_reference(response_sig, response_id)
        verified_response_node = _verify_element_signature(
            root,
            certs=idp_certs,
            location_xpath="./",
            now=current_time,
        )
        if (
            verified_response_node.tag != f"{{{SAML_NS_PROTOCOL}}}Response"
            or verified_response_node.get("ID") != response_id
        ):
            raise SAMLVerificationError("Verified Response XML mismatch.")

    if assertion_sig is not None:
        _validate_signature_reference(assertion_sig, assertion_id)
        verified_assertion_node = _verify_element_signature(
            root,
            certs=idp_certs,
            location_xpath=f"./{{{SAML_NS_ASSERTION}}}Assertion/",
            now=current_time,
        )
        if (
            verified_assertion_node.tag != f"{{{SAML_NS_ASSERTION}}}Assertion"
            or verified_assertion_node.get("ID") != assertion_id
        ):
            raise SAMLVerificationError("Verified Assertion XML mismatch.")

    # Use ONLY signed_xml for all trust decisions.
    if verified_response_node is not None:
        resp_issuers = verified_response_node.findall(f"{{{SAML_NS_ASSERTION}}}Issuer")
        if len(resp_issuers) > 1:
            raise SAMLVerificationError("Multiple Issuer elements on SAML Response.")
        if len(resp_issuers) == 1:
            resp_issuer = _strict_leaf_text(resp_issuers[0], label="Response.Issuer")
            if resp_issuer != config.idp_entity_id:
                raise SAMLVerificationError("SAML Response Issuer does not match IdP EntityID.")

        signed_children_assertions = verified_response_node.findall(
            f"{{{SAML_NS_ASSERTION}}}Assertion"
        )
        if (
            len(signed_children_assertions) != 1
            or signed_children_assertions[0].get("ID") != assertion_id
        ):
            raise SAMLVerificationError("Verified Response does not cover the expected Assertion.")
        if verified_assertion_node is None:
            verified_assertion_node = signed_children_assertions[0]
    else:
        resp_issuers = root.findall(f"{{{SAML_NS_ASSERTION}}}Issuer")
        if len(resp_issuers) > 1:
            raise SAMLVerificationError("Multiple Issuer elements on SAML Response.")
        if len(resp_issuers) == 1:
            resp_issuer = _strict_leaf_text(resp_issuers[0], label="Response.Issuer")
            if resp_issuer != config.idp_entity_id:
                raise SAMLVerificationError("SAML Response Issuer does not match IdP EntityID.")

    assert verified_assertion_node is not None

    # Assertion Issuer
    assert_issuers = verified_assertion_node.findall(f"{{{SAML_NS_ASSERTION}}}Issuer")
    if len(assert_issuers) != 1:
        raise SAMLVerificationError("SAML Assertion must contain exactly one Issuer.")
    if _strict_leaf_text(assert_issuers[0], label="Assertion.Issuer") != config.idp_entity_id:
        raise SAMLVerificationError("SAML Assertion Issuer does not match IdP EntityID.")

    # Assertion Subject & Bearer SubjectConfirmationData
    subjects = verified_assertion_node.findall(f"{{{SAML_NS_ASSERTION}}}Subject")
    if len(subjects) != 1:
        raise SAMLVerificationError("SAML Assertion must contain exactly one Subject.")
    subject_el = subjects[0]

    nameids = subject_el.findall(f"{{{SAML_NS_ASSERTION}}}NameID")
    if len(nameids) > 1:
        raise SAMLVerificationError("SAML Subject must contain at most one NameID.")
    nameid_value = ""
    nameid_format = ""
    if len(nameids) == 1:
        nameid_value = _strict_leaf_text(nameids[0], label="NameID")
        nameid_format = (nameids[0].get("Format") or "").strip()

    bearer_confirmations = [
        sc
        for sc in subject_el.findall(f"{{{SAML_NS_ASSERTION}}}SubjectConfirmation")
        if sc.get("Method") == BEARER_CONFIRMATION_METHOD
    ]
    if not bearer_confirmations:
        raise SAMLVerificationError("SAML Subject missing bearer SubjectConfirmation.")

    subject_not_on_or_after: datetime | None = None
    valid_bearer_found = False
    for sc in bearer_confirmations:
        scd = sc.find(f"{{{SAML_NS_ASSERTION}}}SubjectConfirmationData")
        if scd is None:
            continue
        if scd.get("Recipient") != expected_acs_url:
            raise SAMLVerificationError("SubjectConfirmationData Recipient mismatch.")
        if scd.get("InResponseTo") != expected_request_id:
            raise SAMLVerificationError("SubjectConfirmationData InResponseTo mismatch.")
        scd_not_on_or_after = _parse_saml_datetime(
            scd.get("NotOnOrAfter"), field_name="SubjectConfirmationData.NotOnOrAfter"
        )
        if earliest_valid >= scd_not_on_or_after:
            raise SAMLVerificationError("SubjectConfirmationData has expired.")
        if scd.get("NotBefore"):
            scd_not_before = _parse_saml_datetime(
                scd.get("NotBefore"), field_name="SubjectConfirmationData.NotBefore"
            )
            if latest_valid < scd_not_before:
                raise SAMLVerificationError("SubjectConfirmationData is not yet valid.")
        subject_not_on_or_after = scd_not_on_or_after
        valid_bearer_found = True
        break

    if not valid_bearer_found or subject_not_on_or_after is None:
        raise SAMLVerificationError("SAML Subject missing valid SubjectConfirmationData.")

    # Assertion Conditions & AudienceRestriction
    conditions_list = verified_assertion_node.findall(f"{{{SAML_NS_ASSERTION}}}Conditions")
    if len(conditions_list) != 1:
        raise SAMLVerificationError("SAML Assertion must contain exactly one Conditions element.")
    conditions = conditions_list[0]
    cond_not_on_or_after = _parse_saml_datetime(
        conditions.get("NotOnOrAfter"), field_name="Conditions.NotOnOrAfter"
    )
    if earliest_valid >= cond_not_on_or_after:
        raise SAMLVerificationError("SAML Assertion Conditions have expired.")
    if conditions.get("NotBefore"):
        cond_not_before = _parse_saml_datetime(
            conditions.get("NotBefore"), field_name="Conditions.NotBefore"
        )
        if latest_valid < cond_not_before:
            raise SAMLVerificationError("SAML Assertion Conditions are not yet valid.")

    audience_restrictions = conditions.findall(f"{{{SAML_NS_ASSERTION}}}AudienceRestriction")
    if not audience_restrictions:
        raise SAMLVerificationError("SAML Conditions missing AudienceRestriction.")
    for ar in audience_restrictions:
        audiences = [
            _strict_leaf_text(aud, label="Audience")
            for aud in ar.findall(f"{{{SAML_NS_ASSERTION}}}Audience")
        ]
        if sp_entity_id not in audiences:
            raise SAMLVerificationError("SAML AudienceRestriction does not include SP EntityID.")

    # Assertion AuthnStatement
    authn_stmts = verified_assertion_node.findall(f"{{{SAML_NS_ASSERTION}}}AuthnStatement")
    if not authn_stmts:
        raise SAMLVerificationError("SAML Assertion missing AuthnStatement.")
    for stmt in authn_stmts:
        authn_instant = _parse_saml_datetime(
            stmt.get("AuthnInstant"), field_name="AuthnStatement.AuthnInstant"
        )
        if authn_instant > latest_valid:
            raise SAMLVerificationError("SAML AuthnInstant is in the future.")
        if stmt.get("SessionNotOnOrAfter"):
            session_end = _parse_saml_datetime(
                stmt.get("SessionNotOnOrAfter"), field_name="AuthnStatement.SessionNotOnOrAfter"
            )
            if earliest_valid >= session_end:
                raise SAMLVerificationError("SAML session has expired.")

    # Attributes & Subject resolution
    attrs = _extract_attributes(verified_assertion_node)

    if config.subject_attribute.strip():
        external_user_id = _first_attr(attrs, (config.subject_attribute.strip(),))
        if not external_user_id:
            raise SAMLVerificationError(
                f"Configured subject attribute '{config.subject_attribute}' is missing."
            )
    else:
        if not nameid_value:
            raise SAMLVerificationError("SAML Subject NameID is missing or empty.")
        if nameid_format == TRANSIENT_NAMEID_FORMAT:
            raise SAMLVerificationError(
                "Transient SAML NameID cannot be used without a stable subject_attribute."
            )
        expected_format = config.nameid_format.strip()
        if expected_format and nameid_format != expected_format:
            raise SAMLVerificationError(
                f"SAML Subject NameID Format does not match configured format ({expected_format})."
            )
        external_user_id = nameid_value

    if len(external_user_id) > 255:
        raise SAMLVerificationError("SAML user identifier exceeds 255 characters.")

    username = (
        _first_attr(attrs, (config.username_attribute.strip(),))
        if config.username_attribute.strip()
        else _first_attr(attrs, _FALLBACK_USERNAME_ATTRS)
    )
    email = (
        _first_attr(attrs, (config.email_attribute.strip(),))
        if config.email_attribute.strip()
        else _first_attr(attrs, _FALLBACK_EMAIL_ATTRS)
    )
    display_name = (
        _first_attr(attrs, (config.display_name_attribute.strip(),))
        if config.display_name_attribute.strip()
        else _first_attr(attrs, _FALLBACK_DISPLAY_NAME_ATTRS)
    )
    if not display_name and not config.display_name_attribute.strip():
        given = _first_attr(attrs, ("givenName", "urn:oid:2.5.4.42"))
        surname = _first_attr(attrs, ("sn", "urn:oid:2.5.4.4"))
        display_name = f"{given} {surname}".strip()

    replay_expires_at = max(
        _safe_add_timedelta(max(cond_not_on_or_after, subject_not_on_or_after), skew),
        _safe_add_timedelta(current_time, _REPLAY_MIN_TTL),
    )

    return SAMLVerifiedResult(
        profile=Profile(
            external_user_id=external_user_id,
            username=username,
            email=email or None,
            name=display_name,
        ),
        response_id=response_id,
        assertion_id=assertion_id,
        replay_expires_at=replay_expires_at,
    )
