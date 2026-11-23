"""Fake SAML 2.0 Identity Provider views for testing and Playwright E2E automation."""

from __future__ import annotations

import base64
import re
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from html import escape

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from lxml import etree
from signxml import XMLSigner, methods

from engage.identity.models import PERSISTENT_NAMEID_FORMAT
from engage.identity.saml import (
    BEARER_CONFIRMATION_METHOD,
    SAML_NS_ASSERTION,
    SAML_NS_PROTOCOL,
    STATUS_SUCCESS,
)

from .keys import PERSONAS, ensure_saml_key_and_cert, is_allowed_acs_url

_MAX_AUTHN_REQUEST_BYTES = 256 * 1024
_AUTHN_CONTEXT_PASSWORD = "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport"

_SSO_PICKER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Campus SAML Sign-In</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f8fafc;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      margin: 0;
    }}
    .card {{
      background: white;
      border-radius: 12px;
      padding: 32px;
      border: 1px solid #e2e8f0;
      max-width: 400px;
      width: 100%;
      text-align: center;
    }}
    h1 {{ font-size: 20px; font-weight: 700; margin: 0 0 8px; color: #0f172a; }}
    p {{ font-size: 14px; color: #475569; margin: 0 0 24px; }}
    .btn {{
      display: block;
      width: 100%;
      padding: 12px;
      margin-bottom: 12px;
      border: none;
      border-radius: 6px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-student {{ background: #1d4ed8; color: white; }}
    .btn-faculty {{ background: #0f766e; color: white; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>Sign In with Campus SAML</h1>
    <p>Choose an institutional SAML persona to continue.</p>
    <form method="POST" action="">
      <input type="hidden" name="SAMLRequest" value="{saml_request}">
      <input type="hidden" name="RelayState" value="{relay_state}">
      <button type="submit" name="user" value="student" class="btn btn-student">
        {student_label}
      </button>
      <button type="submit" name="user" value="faculty" class="btn btn-faculty">
        {faculty_label}
      </button>
    </form>
  </main>
</body>
</html>"""

_AUTO_POST_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Returning to Engage</title>
</head>
<body>
  <main>
    <form id="saml-response-form" method="post" action="{acs_url}">
      <input type="hidden" name="SAMLResponse" value="{saml_response}">
      <input type="hidden" name="RelayState" value="{relay_state}">
      <noscript><button type="submit">Continue to Engage</button></noscript>
    </form>
  </main>
  <script>document.getElementById("saml-response-form").submit();</script>
</body>
</html>"""


def _strict_parser() -> etree.XMLParser:
    """Return a hardened XML parser disabling external entities, DTDs, and network access."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        load_dtd=False,
        huge_tree=False,
    )


def _decompress_raw_deflate(raw_deflate: bytes) -> bytes:
    """Decompress raw DEFLATE bytes with an explicit output size ceiling."""
    decompressor = zlib.decompressobj(wbits=-15)
    output = decompressor.decompress(raw_deflate, _MAX_AUTHN_REQUEST_BYTES + 1)
    if len(output) > _MAX_AUTHN_REQUEST_BYTES or decompressor.unconsumed_tail:
        raise ValueError("Decompressed AuthnRequest exceeds maximum size.")
    trailing = decompressor.flush()
    if len(output) + len(trailing) > _MAX_AUTHN_REQUEST_BYTES:
        raise ValueError("Decompressed AuthnRequest exceeds maximum size.")
    return output + trailing


def _parse_authn_request(saml_request_b64: str) -> tuple[str, str, str]:
    """Decode, decompress, and safely parse a SAML 2.0 HTTP-Redirect AuthnRequest.

    Args:
        saml_request_b64: Base64-encoded raw-DEFLATE AuthnRequest XML string.

    Returns:
        Tuple of ``(request_id, sp_entity_id, acs_url)``.

    Raises:
        ValueError: If decoding, decompression, XML parsing, or required attributes fail.
    """
    if not saml_request_b64 or len(saml_request_b64.encode("utf-8")) > _MAX_AUTHN_REQUEST_BYTES:
        raise ValueError("Missing or oversized SAMLRequest.")
    compact = re.sub(r"\s+", "", saml_request_b64)
    try:
        compressed = base64.b64decode(compact, validate=True)
    except Exception as exc:
        raise ValueError("Invalid Base64 in SAMLRequest.") from exc

    xml_bytes = _decompress_raw_deflate(compressed)
    try:
        root = etree.fromstring(xml_bytes, parser=_strict_parser())
    except etree.XMLSyntaxError as exc:
        raise ValueError("Malformed AuthnRequest XML.") from exc

    if getattr(root.getroottree().docinfo, "doctype", ""):
        raise ValueError("DOCTYPE is forbidden in AuthnRequest.")
    if root.tag != f"{{{SAML_NS_PROTOCOL}}}AuthnRequest":
        raise ValueError("Unexpected SAMLRequest root element.")

    request_id = (root.get("ID") or "").strip()
    acs_url = (root.get("AssertionConsumerServiceURL") or "").strip()
    issuer_el = root.find(f"{{{SAML_NS_ASSERTION}}}Issuer")
    sp_entity_id = (
        "".join(
            chunk if isinstance(chunk, str) else chunk.decode("utf-8")
            for chunk in issuer_el.itertext()
        ).strip()
        if issuer_el is not None
        else ""
    )
    if not request_id or not acs_url or not sp_entity_id:
        raise ValueError("AuthnRequest missing ID, Issuer, or AssertionConsumerServiceURL.")
    return request_id, sp_entity_id, acs_url


def _iso_utc(dt: datetime) -> str:
    """Format a UTC datetime in zero-padded SAML 2.0 ``YYYY-MM-DDTHH:MM:SSZ`` format."""
    utc = dt.astimezone(UTC)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
    )


def _build_signed_saml_response(
    *,
    idp_entity_id: str,
    sp_entity_id: str,
    acs_url: str,
    in_response_to: str,
    persona: dict[str, str],
) -> str:
    """Build and XML-sign a SAML 2.0 Response for Engage's SP verifier.

    Args:
        idp_entity_id: Fake IdP EntityID matching ``SAMLProviderConfig.idp_entity_id``.
        sp_entity_id: Target SP EntityID from the AuthnRequest Issuer.
        acs_url: Validated AssertionConsumerServiceURL destination.
        in_response_to: AuthnRequest ID.
        persona: Selected persona dictionary from ``PERSONAS``.

    Returns:
        Base64-encoded UTF-8 XML SAMLResponse payload.
    """
    key_pem, cert_pem = ensure_saml_key_and_cert()
    now = datetime.now(tz=UTC)
    response_id = f"_resp_{uuid.uuid4().hex}"
    assertion_id = f"_assert_{uuid.uuid4().hex}"
    issue_instant = _iso_utc(now)
    not_before = _iso_utc(now - timedelta(minutes=1))
    not_on_or_after = _iso_utc(now + timedelta(minutes=5))

    resp = etree.Element(
        f"{{{SAML_NS_PROTOCOL}}}Response",
        ID=response_id,
        Version="2.0",
        IssueInstant=issue_instant,
        Destination=acs_url,
        InResponseTo=in_response_to,
        nsmap={"samlp": SAML_NS_PROTOCOL, "saml": SAML_NS_ASSERTION},
    )
    resp_issuer = etree.SubElement(resp, f"{{{SAML_NS_ASSERTION}}}Issuer")
    resp_issuer.text = idp_entity_id

    status_el = etree.SubElement(resp, f"{{{SAML_NS_PROTOCOL}}}Status")
    etree.SubElement(status_el, f"{{{SAML_NS_PROTOCOL}}}StatusCode", Value=STATUS_SUCCESS)

    assertion = etree.SubElement(
        resp,
        f"{{{SAML_NS_ASSERTION}}}Assertion",
        ID=assertion_id,
        Version="2.0",
        IssueInstant=issue_instant,
    )
    assert_issuer = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}Issuer")
    assert_issuer.text = idp_entity_id

    subject = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}Subject")
    nameid = etree.SubElement(
        subject,
        f"{{{SAML_NS_ASSERTION}}}NameID",
        Format=PERSISTENT_NAMEID_FORMAT,
    )
    nameid.text = persona["sub"]

    sc = etree.SubElement(
        subject,
        f"{{{SAML_NS_ASSERTION}}}SubjectConfirmation",
        Method=BEARER_CONFIRMATION_METHOD,
    )
    etree.SubElement(
        sc,
        f"{{{SAML_NS_ASSERTION}}}SubjectConfirmationData",
        NotOnOrAfter=not_on_or_after,
        Recipient=acs_url,
        InResponseTo=in_response_to,
    )

    conditions = etree.SubElement(
        assertion,
        f"{{{SAML_NS_ASSERTION}}}Conditions",
        NotBefore=not_before,
        NotOnOrAfter=not_on_or_after,
    )
    ar = etree.SubElement(conditions, f"{{{SAML_NS_ASSERTION}}}AudienceRestriction")
    aud = etree.SubElement(ar, f"{{{SAML_NS_ASSERTION}}}Audience")
    aud.text = sp_entity_id

    authn_stmt = etree.SubElement(
        assertion,
        f"{{{SAML_NS_ASSERTION}}}AuthnStatement",
        AuthnInstant=issue_instant,
    )
    authn_ctx = etree.SubElement(authn_stmt, f"{{{SAML_NS_ASSERTION}}}AuthnContext")
    ctx_ref = etree.SubElement(authn_ctx, f"{{{SAML_NS_ASSERTION}}}AuthnContextClassRef")
    ctx_ref.text = _AUTHN_CONTEXT_PASSWORD

    attr_stmt = etree.SubElement(assertion, f"{{{SAML_NS_ASSERTION}}}AttributeStatement")
    for attr_name, attr_val in (
        ("uid", persona["username"]),
        ("mail", persona["email"]),
        ("displayName", persona["name"]),
    ):
        attr_el = etree.SubElement(attr_stmt, f"{{{SAML_NS_ASSERTION}}}Attribute", Name=attr_name)
        val_el = etree.SubElement(attr_el, f"{{{SAML_NS_ASSERTION}}}AttributeValue")
        val_el.text = attr_val

    signer = XMLSigner(
        method=methods.enveloped,
        signature_algorithm="rsa-sha256",
        digest_algorithm="sha256",
    )
    signed_assertion = signer.sign(
        assertion,
        key=key_pem,
        cert=cert_pem,
        reference_uri=f"#{assertion_id}",
    )
    resp.remove(assertion)
    resp.append(signed_assertion)

    xml_bytes = etree.tostring(resp, encoding="UTF-8", xml_declaration=False)
    return base64.b64encode(xml_bytes).decode("ascii")


@csrf_exempt
@require_http_methods(["GET", "POST"])
@never_cache
def saml_sso_view(request: HttpRequest) -> HttpResponse:
    """Serve SAML 2.0 HTTP-Redirect SSO persona selector and auto-POST signed Response.

    Args:
        request: Incoming HTTP GET (AuthnRequest) or POST (persona selection).

    Returns:
        Persona selection page or auto-submitting SAMLResponse POST form.
    """
    data = request.POST if request.method == "POST" else request.GET
    saml_request = data.get("SAMLRequest", "").strip()
    relay_state = data.get("RelayState", "").strip()
    user = data.get("user", "").strip()

    if not saml_request or not relay_state or len(relay_state) > 1024:
        return HttpResponseBadRequest("Missing or invalid SAMLRequest or RelayState.")

    try:
        request_id, sp_entity_id, acs_url = _parse_authn_request(saml_request)
    except (ValueError, zlib.error) as exc:
        return HttpResponseBadRequest(escape(str(exc), quote=True))

    if not is_allowed_acs_url(request, acs_url):
        return HttpResponseBadRequest("AssertionConsumerServiceURL is not allowed.")

    if user:
        persona = PERSONAS.get(user)
        if persona is None:
            return HttpResponseBadRequest("Unknown SAML persona.")
        idp_entity_id = request.build_absolute_uri(reverse("fake_sso:saml_sso")).removesuffix(
            "/sso"
        )
        saml_response_b64 = _build_signed_saml_response(
            idp_entity_id=idp_entity_id,
            sp_entity_id=sp_entity_id,
            acs_url=acs_url,
            in_response_to=request_id,
            persona=persona,
        )
        html = _AUTO_POST_HTML.format(
            acs_url=escape(acs_url, quote=True),
            saml_response=escape(saml_response_b64, quote=True),
            relay_state=escape(relay_state, quote=True),
        )
        return HttpResponse(html, content_type="text/html; charset=utf-8")

    html = _SSO_PICKER_HTML.format(
        saml_request=escape(saml_request, quote=True),
        relay_state=escape(relay_state, quote=True),
        student_label=escape(PERSONAS["student"]["label"], quote=True),
        faculty_label=escape(PERSONAS["faculty"]["label"], quote=True),
    )
    return HttpResponse(html, content_type="text/html; charset=utf-8")
