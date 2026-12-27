"""SAML 2.0 for Janus as the service provider (SP): reading an IdP's metadata, the AuthnRequest
(HTTP-Redirect binding) and checking the IdP's response at the ACS (HTTP-POST binding).

Signatures are checked with signxml against the certificates from the IdP's metadata. Only what
the signature covers is read afterwards (signxml hands back the signed element), so an attacker
cannot wrap a forged assertion around a genuinely signed one. Only SP-initiated sign-in is
accepted: the assertion must answer a request Janus made (InResponseTo), once.
"""

import base64
import secrets
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from xml.sax.saxutils import escape

from cryptography import x509
from lxml import etree
from signxml.algorithms import SignatureMethod
from signxml.exceptions import InvalidInput, InvalidSignature
from signxml.verifier import SignatureConfiguration, XMLVerifier

from janus_api.core.errors import ApiError

NS = {
    "md": "urn:oasis:names:tc:SAML:2.0:metadata",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "samlp": "urn:oasis:names:tc:SAML:2.0:protocol",
    "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
}
REDIRECT = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
# Clocks drift: a little either side is allowed.
SKEW = timedelta(minutes=3)
MAX_XML_BYTES = 512 * 1024
EMAIL_ATTRIBUTES = (
    "email",
    "mail",
    "emailaddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "urn:oid:0.9.2342.19200300.100.1.3",
    "user.email",
)
# RSA and ECDSA with SHA-2 only: no SHA-1, no shared-secret HMAC.
SIGNATURE_METHODS = frozenset(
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


def _parser() -> etree.XMLParser:
    # No DTDs, entities or network: metadata and responses come from outside.
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _parse(data: bytes, what: str) -> Any:
    if len(data) > MAX_XML_BYTES:
        raise ApiError("saml_invalid", f"The {what} is too large.", 422)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ApiError("saml_invalid", f"The {what} contains a DOCTYPE, which is not allowed.", 422)
    try:
        return etree.fromstring(data, parser=_parser())
    except etree.XMLSyntaxError as error:
        raise ApiError("saml_invalid", f"The {what} is not valid XML.", 422) from error


def normal_pem(text: str) -> str:
    """A certificate as PEM, from PEM or the bare base64 found in metadata; raises if unreadable."""
    body = "".join(
        line.strip()
        for line in text.strip().splitlines()
        if line.strip() and not line.strip().startswith("-----")
    )
    pem = "-----BEGIN CERTIFICATE-----\n"
    pem += "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    pem += "\n-----END CERTIFICATE-----\n"
    try:
        x509.load_pem_x509_certificate(pem.encode())
    except ValueError as error:
        raise ApiError(
            "saml_invalid", "A signing certificate in the IdP metadata could not be read.", 422
        ) from error
    return pem


def cert_expiry(pem: str) -> datetime:
    return x509.load_pem_x509_certificate(pem.encode()).not_valid_after_utc


@dataclass
class IdpMetadata:
    entity_id: str
    sso_url: str
    certs: list[str]


def parse_metadata(data: bytes) -> IdpMetadata:
    root = _parse(data, "IdP metadata")
    descriptor = root if root.tag == f"{{{NS['md']}}}EntityDescriptor" else None
    if descriptor is None:
        found = root.findall(".//md:EntityDescriptor", NS)
        descriptor = found[0] if len(found) == 1 else None
    if descriptor is None:
        raise ApiError("saml_invalid", "Paste the metadata of one IdP (one EntityDescriptor).", 422)
    idp = descriptor.find("md:IDPSSODescriptor", NS)
    if idp is None:
        raise ApiError("saml_invalid", "This metadata has no identity provider section.", 422)
    entity_id = (descriptor.get("entityID") or "").strip()
    sso_url = ""
    for service in idp.findall("md:SingleSignOnService", NS):
        if service.get("Binding") == REDIRECT:
            sso_url = (service.get("Location") or "").strip()
            break
    if not sso_url:
        raise ApiError(
            "saml_invalid",
            "This IdP does not offer the HTTP-Redirect sign-in binding, which Janus uses.",
            422,
        )
    certs: list[str] = []
    for key in idp.findall("md:KeyDescriptor", NS):
        if key.get("use") not in (None, "signing"):
            continue
        for cert in key.findall(".//ds:X509Certificate", NS):
            if cert.text and cert.text.strip():
                pem = normal_pem(cert.text)
                if pem not in certs:
                    certs.append(pem)
    if not entity_id or not certs:
        raise ApiError(
            "saml_invalid",
            "The metadata must name the IdP and include its signing certificate.",
            422,
        )
    if not sso_url.startswith("https://") and not sso_url.startswith("http://localhost"):
        raise ApiError("saml_invalid", "The IdP's sign-in address must use https.", 422)
    return IdpMetadata(entity_id=entity_id, sso_url=sso_url, certs=certs[:4])


def new_request_id() -> str:
    # An XML ID must not start with a digit.
    return "_janus" + secrets.token_hex(16)


def _instant(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def authn_request_url(
    *,
    idp_sso_url: str,
    sp_entity_id: str,
    acs_url: str,
    request_id: str,
    relay_state: str,
    login_hint: str = "",
) -> str:
    xml = (
        '<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol"'
        ' xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion"'
        f' ID="{request_id}" Version="2.0" IssueInstant="{_instant(datetime.now(UTC))}"'
        f' Destination="{escape(idp_sso_url, {chr(34): "&quot;"})}"'
        f' AssertionConsumerServiceURL="{escape(acs_url, {chr(34): "&quot;"})}"'
        f' ProtocolBinding="{POST}">'
        f"<saml:Issuer>{escape(sp_entity_id)}</saml:Issuer>"
        '<samlp:NameIDPolicy Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified"'
        ' AllowCreate="true"/>'
        "</samlp:AuthnRequest>"
    )
    compressor = zlib.compressobj(wbits=-15)
    deflated = compressor.compress(xml.encode()) + compressor.flush()
    query = {"SAMLRequest": base64.b64encode(deflated).decode(), "RelayState": relay_state}
    if login_hint:
        # Okta and Entra pre-fill the sign-in with this; others ignore it.
        query["login_hint"] = login_hint
    separator = "&" if "?" in idp_sso_url else "?"
    return f"{idp_sso_url}{separator}{urlencode(query)}"


def sp_metadata(*, entity_id: str, acs_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata"'
        f' entityID="{escape(entity_id, {chr(34): "&quot;"})}">\n'
        '  <md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true"'
        ' protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">\n'
        "    <md:NameIDFormat>urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
        "</md:NameIDFormat>\n"
        f'    <md:AssertionConsumerService Binding="{POST}"'
        f' Location="{escape(acs_url, {chr(34): "&quot;"})}" index="0" isDefault="true"/>\n'
        "  </md:SPSSODescriptor>\n"
        "</md:EntityDescriptor>\n"
    )


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ApiError(
            "saml_invalid", "The IdP's response has a time Janus cannot read.", 422
        ) from error
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _fail(message: str) -> ApiError:
    return ApiError("saml_rejected", message, 401)


def _signed_assertion(data: bytes, certs: list[str]) -> Any:
    """The assertion as covered by a valid signature from one of the IdP's certificates."""
    config = SignatureConfiguration(signature_methods=SIGNATURE_METHODS, expect_references=1)
    last: Exception | None = None
    for pem in certs:
        try:
            result = XMLVerifier().verify(
                data, x509_cert=pem, expect_config=config, parser=_parser()
            )
        except (InvalidSignature, InvalidInput) as error:
            last = error
            continue
        signed = result.signed_xml if not isinstance(result, list) else None
        if signed is None:
            break
        if signed.tag == f"{{{NS['saml']}}}Assertion":
            return signed
        if signed.tag == f"{{{NS['samlp']}}}Response":
            assertions = signed.findall("saml:Assertion", NS)
            if len(assertions) == 1:
                return assertions[0]
        raise _fail("The IdP's response is signed, but not around one assertion.")
    raise _fail(
        "The IdP's signature did not match its certificate. If the IdP's certificate changed,"
        " paste its new metadata in Sign-in & security."
    ) from last


def validate_response(
    saml_response_b64: str,
    *,
    certs: list[str],
    idp_entity_id: str,
    sp_entity_id: str,
    acs_url: str,
    request_id: str,
    at: datetime | None = None,
) -> str:
    """Checks a base64 SAMLResponse posted to the ACS; returns the person's email (lower case)."""
    moment = at or datetime.now(UTC)
    try:
        data = base64.b64decode(saml_response_b64, validate=False)
    except ValueError as error:
        raise _fail("The IdP's response could not be read.") from error
    root = _parse(data, "IdP's response")
    if root.tag != f"{{{NS['samlp']}}}Response":
        raise _fail("This is not a SAML response.")
    status = root.find("samlp:Status/samlp:StatusCode", NS)
    if status is None or status.get("Value") != SUCCESS:
        raise _fail("The IdP did not sign this person in.")
    if root.find("saml:EncryptedAssertion", NS) is not None:
        raise _fail(
            "The IdP encrypted the assertion. Turn assertion encryption off for Janus in your IdP;"
            " the response still travels over https and is signed."
        )
    if not certs:
        raise _fail("No IdP signing certificate is saved for this company.")
    destination = root.get("Destination")
    if destination and destination != acs_url:
        raise _fail("The IdP's response was sent for another address.")
    assertion = _signed_assertion(data, certs)

    issuer = assertion.findtext("saml:Issuer", namespaces=NS)
    if (issuer or "").strip() != idp_entity_id:
        raise _fail("The response comes from a different IdP than the one set up.")
    conditions = assertion.find("saml:Conditions", NS)
    if conditions is None:
        raise _fail("The IdP's assertion has no validity window.")
    not_before = _time(conditions.get("NotBefore"))
    not_after = _time(conditions.get("NotOnOrAfter"))
    if not_before and moment + SKEW < not_before:
        raise _fail("The IdP's assertion is not valid yet. Check the IdP server's clock.")
    if not_after is None or moment - SKEW >= not_after:
        raise _fail("The IdP's assertion has expired. Sign in again.")
    audiences = [
        (item.text or "").strip()
        for item in conditions.findall("saml:AudienceRestriction/saml:Audience", NS)
    ]
    if sp_entity_id not in audiences:
        raise _fail("The IdP's assertion is meant for a different service (audience).")

    subject = assertion.find("saml:Subject", NS)
    if subject is None:
        raise _fail("The IdP's assertion names nobody.")
    confirmed = False
    for confirmation in subject.findall("saml:SubjectConfirmation", NS):
        if confirmation.get("Method") != BEARER:
            continue
        info = confirmation.find("saml:SubjectConfirmationData", NS)
        if info is None:
            continue
        expires = _time(info.get("NotOnOrAfter"))
        if (
            info.get("Recipient") == acs_url
            and info.get("InResponseTo") == request_id
            and expires is not None
            and moment - SKEW < expires
        ):
            confirmed = True
            break
    if not confirmed:
        raise _fail(
            "The IdP's assertion does not answer this sign-in. Start again from the Janus sign-in"
            " page (signing in from the IdP's own app list is not supported)."
        )

    email = ""
    name_id = subject.find("saml:NameID", NS)
    if name_id is not None and name_id.text and "@" in name_id.text:
        email = name_id.text.strip()
    if not email:
        for attribute in assertion.findall("saml:AttributeStatement/saml:Attribute", NS):
            name = (attribute.get("Name") or "").strip().lower()
            if name in EMAIL_ATTRIBUTES:
                value = attribute.findtext("saml:AttributeValue", namespaces=NS)
                if value and "@" in value:
                    email = value.strip()
                    break
    if not email:
        raise _fail(
            "The IdP did not send an email address. Set the NameID format to email address in"
            " your IdP."
        )
    return email.casefold()
