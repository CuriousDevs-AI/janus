"""Enterprise single sign-on (SAML with a self-signed test IdP), verified domains, the SSO-required
rule, and SCIM provisioning with per-company tokens."""

import base64
import datetime as dt
import zlib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import XMLSigner
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.auth.two_step import code_at, current_step
from janus_api.business import webhooks
from janus_api.core.errors import ApiError
from janus_api.sso import saml
from janus_api.sso import service as sso_service
from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, login, signup

IDP = "https://idp.acme-test.in/saml"
BROWSER = "b" * 43
SAML_NS = "urn:oasis:names:tc:SAML:2.0:assertion"
SAMLP_NS = "urn:oasis:names:tc:SAML:2.0:protocol"


class FakeIdp:
    """A self-signed identity provider: its key, certificate, metadata and signed responses."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Janus test IdP")])
        moment = dt.datetime.now(dt.UTC)
        self.cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(moment - dt.timedelta(days=1))
            .not_valid_after(moment + dt.timedelta(days=365))
            .sign(self.key, hashes.SHA256())
        )
        self.pem = self.cert.public_bytes(serialization.Encoding.PEM).decode()
        self.key_pem = self.key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    def metadata(self) -> str:
        body = "".join(line for line in self.pem.splitlines() if "CERTIFICATE" not in line)
        return (
            '<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata"'
            ' xmlns:ds="http://www.w3.org/2000/09/xmldsig#"'
            f' entityID="{IDP}"><md:IDPSSODescriptor'
            ' protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
            '<md:KeyDescriptor use="signing"><ds:KeyInfo><ds:X509Data><ds:X509Certificate>'
            f"{body}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>"
            '<md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"'
            ' Location="https://idp.acme-test.in/sso"/>'
            "</md:IDPSSODescriptor></md:EntityDescriptor>"
        )

    def response(
        self,
        *,
        email: str,
        acs: str,
        audience: str,
        request_id: str,
        issuer: str = IDP,
        lifetime: dt.timedelta = dt.timedelta(minutes=5),
        sign: bool = True,
    ) -> bytes:
        moment = dt.datetime.now(dt.UTC)

        def t(value: dt.datetime) -> str:
            return value.strftime("%Y-%m-%dT%H:%M:%SZ")

        assertion = etree.fromstring(
            f'<saml:Assertion xmlns:saml="{SAML_NS}" ID="_a{request_id[-8:]}" Version="2.0"'
            f' IssueInstant="{t(moment)}"><saml:Issuer>{issuer}</saml:Issuer>'
            f"<saml:Subject><saml:NameID>{email}</saml:NameID>"
            '<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData InResponseTo="{request_id}" Recipient="{acs}"'
            f' NotOnOrAfter="{t(moment + lifetime)}"/></saml:SubjectConfirmation></saml:Subject>'
            f'<saml:Conditions NotBefore="{t(moment - dt.timedelta(minutes=1))}"'
            f' NotOnOrAfter="{t(moment + lifetime)}"><saml:AudienceRestriction>'
            f"<saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>"
            "</saml:Conditions></saml:Assertion>"
        )
        if sign:
            assertion = XMLSigner(c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#").sign(
                assertion,
                key=self.key_pem,
                cert=self.pem,
                reference_uri=assertion.get("ID"),
            )
            signature = assertion.find("{http://www.w3.org/2000/09/xmldsig#}Signature")
            assertion.remove(signature)
            assertion.insert(1, signature)
        response = etree.fromstring(
            f'<samlp:Response xmlns:samlp="{SAMLP_NS}" ID="_r{request_id[-8:]}" Version="2.0"'
            f' Destination="{acs}" InResponseTo="{request_id}"><samlp:Status>'
            '<samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/>'
            "</samlp:Status></samlp:Response>"
        )
        response.append(assertion)
        return etree.tostring(response)


@pytest.fixture(scope="module")
def idp() -> FakeIdp:
    return FakeIdp()


ACS = "https://app.test/api/sso/saml/k/acs"
SP = "https://app.test/api/sso/saml/k/metadata"


def check(idp: FakeIdp, raw: bytes, **overrides: str) -> str:
    args = {
        "certs": [idp.pem],
        "idp_entity_id": IDP,
        "sp_entity_id": SP,
        "acs_url": ACS,
        "request_id": "_janusreq1",
    }
    args.update(overrides)
    return saml.validate_response(base64.b64encode(raw).decode(), **args)  # type: ignore[arg-type]


# --- SAML response validation -----------------------------------------------------------------


def test_saml_accepts_a_signed_answer_to_our_request(idp: FakeIdp) -> None:
    raw = idp.response(email="Asha@Acme-Test.in", acs=ACS, audience=SP, request_id="_janusreq1")
    assert check(idp, raw) == "asha@acme-test.in"


def test_saml_rejects_tampering_and_strangers(idp: FakeIdp) -> None:
    raw = idp.response(email="asha@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1")
    with pytest.raises(ApiError, match="signature"):
        check(idp, raw.replace(b"asha@acme-test.in", b"boss@acme-test.in"))
    other = FakeIdp()
    with pytest.raises(ApiError, match="signature"):
        check(other, raw)
    unsigned = idp.response(
        email="asha@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1", sign=False
    )
    with pytest.raises(ApiError):
        check(idp, unsigned)


def test_saml_rejects_wrong_audience_request_issuer_and_expiry(idp: FakeIdp) -> None:
    raw = idp.response(
        email="a@acme-test.in", acs=ACS, audience="https://other.app/sp", request_id="_janusreq1"
    )
    with pytest.raises(ApiError, match="audience"):
        check(idp, raw)
    raw = idp.response(email="a@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1")
    with pytest.raises(ApiError, match="does not answer"):
        check(idp, raw, request_id="_janusother")
    raw = idp.response(
        email="a@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1", issuer="https://x"
    )
    with pytest.raises(ApiError, match="different IdP"):
        check(idp, raw)
    raw = idp.response(
        email="a@acme-test.in",
        acs=ACS,
        audience=SP,
        request_id="_janusreq1",
        lifetime=dt.timedelta(minutes=-10),
    )
    with pytest.raises(ApiError, match="expired"):
        check(idp, raw)


def test_saml_wrapped_assertion_is_not_read(idp: FakeIdp) -> None:
    """A forged, unsigned assertion placed before a genuinely signed one is never believed."""
    raw = idp.response(email="asha@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1")
    forged = idp.response(
        email="boss@acme-test.in", acs=ACS, audience=SP, request_id="_janusreq1", sign=False
    )
    root = etree.fromstring(raw)
    fake = etree.fromstring(forged).find(f"{{{SAML_NS}}}Assertion")
    fake.set("ID", "_forged")
    root.insert(1, fake)
    try:
        email = check(idp, etree.tostring(root))
    except ApiError:
        return
    assert email == "asha@acme-test.in"


def test_metadata_is_read_and_doctypes_refused(idp: FakeIdp) -> None:
    parsed = saml.parse_metadata(idp.metadata().encode())
    assert parsed.entity_id == IDP
    assert parsed.sso_url == "https://idp.acme-test.in/sso"
    assert len(parsed.certs) == 1
    evil = b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>' + idp.metadata().encode()
    with pytest.raises(ApiError, match="DOCTYPE"):
        saml.parse_metadata(evil)


# --- Verified domains and finding the company ---------------------------------------------------


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    records: dict[str, list[str]] = {}

    async def lookup(domain: str) -> list[str]:
        return records.get(domain, [])

    monkeypatch.setattr(sso_service, "txt_records", lookup)
    return records


async def add_and_verify(
    client: httpx.AsyncClient, owner: Account, dns: dict[str, list[str]], domain: str
) -> dict[str, object]:
    response = await client.post(
        "/v1/security/sso/domains", headers=owner.headers, json={"domain": domain}
    )
    assert response.status_code == 201, response.text
    row = response.json()
    dns[domain] = ["v=spf1 -all", row["txtValue"]]
    response = await client.post(
        f"/v1/security/sso/domains/{row['id']}/check", headers=owner.headers
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_metadata_url_is_fetched_only_from_a_public_address(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    dns: dict[str, list[str]],
    idp: FakeIdp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked_up = {"idp.acme-test.in": ["93.184.216.34"], "inside.acme-test.in": ["10.0.0.5"]}

    async def resolve(host: str, port: int) -> list[str]:
        return looked_up.get(host, ["127.0.0.1"])

    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path == "/gone":
            return httpx.Response(404, text="not here")
        return httpx.Response(200, content=idp.metadata().encode())

    monkeypatch.setattr(webhooks, "RESOLVE", resolve)
    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(answer))
    # Never called, in any environment: plain http, loopback in all its spellings, inside names.
    for url in (
        "http://idp.acme-test.in/metadata",
        "https://localhost:8011/x",
        "https://localhost.:8011/x",
        "https://127.0.0.1:8011/x",
        "https://127.1:8011/x",
        "https://inside.acme-test.in/metadata",
    ):
        with pytest.raises(ApiError) as refused:
            await sso_service._fetch_metadata(url)
        assert refused.value.message.startswith("The metadata URL must be a public"), url
    with pytest.raises(ApiError) as missing:
        await sso_service._fetch_metadata("https://idp.acme-test.in/gone")
    assert missing.value.code == "metadata_unreachable" and "404" not in missing.value.message
    assert [str(request.url.host) for request in sent] == ["93.184.216.34"]

    # A public address loads, asked of the address that was checked, under its own name.
    owner = await signup(client, mailbox, "owner@acme-test.in")
    await add_and_verify(client, owner, dns, "acme-test.in")
    saved = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={
            "provider": "saml",
            "samlMetadataUrl": "https://idp.acme-test.in/metadata",
            "password": PASSWORD,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["saml"]["idpEntityId"] == IDP
    assert sent[-1].url.host == "93.184.216.34"
    assert sent[-1].headers["host"] == "idp.acme-test.in"


async def test_domain_verification_is_honest_and_unique(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]]
) -> None:
    owner = await signup(client, mailbox)
    response = await client.post(
        "/v1/security/sso/domains", headers=owner.headers, json={"domain": "gmail.com"}
    )
    assert response.status_code == 422
    response = await client.post(
        "/v1/security/sso/domains", headers=owner.headers, json={"domain": "Acme-Test.in"}
    )
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["domain"] == "acme-test.in" and row["verified"] is False
    assert row["txtValue"].startswith("janus-verification=")
    # No record yet: it says so and stays unverified.
    response = await client.post(
        f"/v1/security/sso/domains/{row['id']}/check", headers=owner.headers
    )
    assert response.json()["verified"] is False
    assert "No TXT records" in response.json()["lastError"]
    dns["acme-test.in"] = [row["txtValue"]]
    response = await client.post(
        f"/v1/security/sso/domains/{row['id']}/check", headers=owner.headers
    )
    assert response.json()["verified"] is True

    # Another company cannot verify the same domain, even with its own record in place.
    other = await signup(client, mailbox, "owner@other.in")
    response = await client.post(
        "/v1/security/sso/domains", headers=other.headers, json={"domain": "acme-test.in"}
    )
    second = response.json()
    dns["acme-test.in"].append(second["txtValue"])
    response = await client.post(
        f"/v1/security/sso/domains/{second['id']}/check", headers=other.headers
    )
    assert response.json()["verified"] is False
    assert "already verified" in response.json()["lastError"]

    # The domain finds the company only once SSO is on; until then, an honest "not set up".
    response = await client.post(
        "/v1/auth/sso/start", json={"email": "asha@acme-test.in", "browserKey": BROWSER}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "sso_not_found"
    response = await client.post(
        "/v1/auth/sso/start", json={"email": "asha@nowhere.in", "browserKey": BROWSER}
    )
    assert response.status_code == 404


async def test_google_waits_for_janus_client(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]]
) -> None:
    from janus_api.core.config import get_settings

    settings = get_settings()
    if settings.google_client_id:
        pytest.skip("This environment has a Google client configured.")
    owner = await signup(client, mailbox)
    await add_and_verify(client, owner, dns, "acme-test.in")
    response = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={"provider": "google", "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["googleReady"] is False
    assert any("waiting for setup" in item for item in body["missing"])
    response = await client.patch(
        "/v1/security/sso", headers=owner.headers, json={"enabled": True, "password": PASSWORD}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "sso_not_ready"


# --- SAML sign-in end to end -------------------------------------------------------------------


async def setup_saml(
    client: httpx.AsyncClient,
    owner: Account,
    dns: dict[str, list[str]],
    idp: FakeIdp,
    **extra: object,
) -> dict[str, object]:
    await add_and_verify(client, owner, dns, "acme-test.in")
    response = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={
            "provider": "saml",
            "samlMetadataXml": idp.metadata(),
            "enabled": True,
            "password": PASSWORD,
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def saml_sign_in(
    client: httpx.AsyncClient, idp: FakeIdp, config: dict[str, object], email: str
) -> httpx.Response:
    response = await client.post("/v1/auth/sso/start", json={"email": email, "browserKey": BROWSER})
    assert response.status_code == 200, response.text
    query = parse_qs(urlsplit(response.json()["redirectUrl"]).query)
    request = zlib.decompress(base64.b64decode(query["SAMLRequest"][0]), -15)
    request_id = etree.fromstring(request).get("ID")
    state = query["RelayState"][0]
    saml_config = config["saml"]
    assert isinstance(saml_config, dict)
    acs, audience = saml_config["acsUrl"], saml_config["spEntityId"]
    key = acs.rsplit("/", 2)[-2]
    raw = idp.response(email=email, acs=acs, audience=audience, request_id=request_id)
    response = await client.post(
        f"/v1/auth/sso/saml/{key}/acs",
        data={"SAMLResponse": base64.b64encode(raw).decode(), "RelayState": state},
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == state
    return await client.post("/v1/auth/sso/finish", json={"state": state, "browserKey": BROWSER})


async def test_saml_sign_in_member_jit_and_required(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]], idp: FakeIdp
) -> None:
    owner = await signup(client, mailbox, "owner@acme-test.in")
    member_headers = await accept_new(
        client, await invite(client, mailbox, owner, "asha@acme-test.in")
    )
    assert member_headers
    config = await setup_saml(client, owner, dns, idp)

    # A member signs in through the IdP into this company.
    response = await saml_sign_in(client, idp, config, "asha@acme-test.in")
    assert response.status_code == 200, response.text
    me = await client.get(
        "/v1/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    )
    assert me.json()["user"]["email"] == "asha@acme-test.in"
    assert me.json()["tenant"]["id"] == str(owner.tenant_id)

    # Someone not in Janus is refused while just-in-time accounts are off...
    response = await saml_sign_in(client, idp, config, "ravi@acme-test.in")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "sso_not_member"
    # ...and joins with the default role once they are on.
    response = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={"jitEnabled": True, "jitRole": "manager"},
    )
    assert response.status_code == 200, response.text
    response = await saml_sign_in(client, idp, config, "ravi@acme-test.in")
    assert response.status_code == 200, response.text
    me = await client.get(
        "/v1/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    )
    assert me.json()["role"] == "manager"

    # SSO required: the member's password stops working; the Owner keeps theirs.
    response = await client.patch(
        "/v1/security/sso", headers=owner.headers, json={"allowPassword": False}
    )
    assert response.status_code == 200, response.text
    response = await client.post(
        "/v1/auth/login", json={"email": "asha@acme-test.in", "password": PASSWORD}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "sso_required"
    # Her earlier password session was ended when SSO became required.
    response = await client.get("/v1/me", headers=member_headers)
    assert response.status_code == 401
    assert (await login(client, "owner@acme-test.in")).tenant_id == owner.tenant_id


async def test_only_the_owner_with_her_password_chooses_the_identity_provider(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    dns: dict[str, list[str]],
    idp: FakeIdp,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox, "owner@acme-test.in")
    second = await client.post(
        "/v1/portfolio/companies", headers=owner.headers, json={"name": "Acme Foods"}
    )
    assert second.status_code == 201, second.text
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "hr@acme-test.in", "admin")
    )
    member = await accept_new(client, await invite(client, mailbox, owner, "asha@acme-test.in"))
    assert member
    config = await setup_saml(client, owner, dns, idp)

    # An Admin reads the card and keeps the domains, but cannot swap the identity provider.
    seen = await client.get("/v1/security/sso", headers=admin)
    assert seen.status_code == 200 and seen.json()["canRequire"] is False
    other = FakeIdp()
    for change in (
        {"samlMetadataXml": other.metadata()},
        {"samlMetadataUrl": "https://idp.example.com/metadata"},
        {"provider": "google"},
        {"microsoftTenantId": "72f988bf-86f1-41af-91ab-2d7cd011db47"},
    ):
        refused = await client.patch(
            "/v1/security/sso", headers=admin, json={**change, "password": PASSWORD}
        )
        assert refused.status_code == 403, (change, refused.text)
        assert refused.json()["error"]["code"] == "forbidden"
    # The Owner confirms it is her.
    unconfirmed = await client.patch(
        "/v1/security/sso", headers=owner.headers, json={"samlMetadataXml": other.metadata()}
    )
    assert unconfirmed.status_code == 403
    assert unconfirmed.json()["error"]["code"] == "reauth_required"
    wrong = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={"samlMetadataXml": other.metadata(), "password": "not-her-password"},
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "invalid_password"
    after = await client.get("/v1/security/sso", headers=owner.headers)
    assert after.json()["saml"]["certificates"] == config["saml"]["certificates"]  # type: ignore[index]

    # A provider no Owner confirmed (one set up before) does not sign an Owner in; members still go.
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE sso_settings SET idp_approved_by = NULL"))
    refused = await saml_sign_in(client, idp, config, "owner@acme-test.in")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "sso_owner_unconfirmed"
    signed_in = await saml_sign_in(client, idp, config, "asha@acme-test.in")
    assert signed_in.status_code == 200, signed_in.text

    # Once the Owner saves it again, she may use it; the session stays in this company.
    resaved = await client.patch(
        "/v1/security/sso",
        headers=owner.headers,
        json={"samlMetadataXml": idp.metadata(), "password": PASSWORD},
    )
    assert resaved.status_code == 200, resaved.text
    response = await saml_sign_in(client, idp, config, "owner@acme-test.in")
    assert response.status_code == 200, response.text
    sso_session = {"Authorization": f"Bearer {response.json()['access_token']}"}
    switched = await client.post(
        "/v1/me/switch-tenant",
        headers=sso_session,
        json={"tenant_id": int(second.json()["id"])},
    )
    assert switched.status_code == 403
    assert switched.json()["error"]["code"] == "reauth_required"
    # With her password she moves between her companies as before.
    switched = await client.post(
        "/v1/me/switch-tenant",
        headers=owner.headers,
        json={"tenant_id": int(second.json()["id"])},
    )
    assert switched.status_code == 200, switched.text


async def test_newcomers_never_join_with_more_than_the_setter_holds(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]], idp: FakeIdp
) -> None:
    owner = await signup(client, mailbox, "owner@acme-test.in")
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Settings keeper", "permissions": ["settings:manage"]},
    )
    assert role.status_code == 201, role.text
    invited = await client.post(
        "/v1/invitations",
        headers=owner.headers,
        json={"email": "keeper@acme-test.in", "role": role.json()["name"]},
    )
    assert invited.status_code == 201, invited.text
    keeper = await accept_new(client, mailbox.token("keeper@acme-test.in", "invite"))
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "hr@acme-test.in", "admin")
    )
    await setup_saml(client, owner, dns, idp)

    for change in ({"jitRole": "admin"}, {"jitEnabled": True}):
        refused = await client.patch("/v1/security/sso", headers=keeper, json=change)
        assert refused.status_code == 403, (change, refused.text)
        assert (
            refused.json()["error"]["message"] == "That role can do more than yours. Ask an Owner."
        )
    for who, joins_as in ((admin, "manager"), (admin, "agent"), (owner.headers, "admin")):
        saved = await client.patch(
            "/v1/security/sso", headers=who, json={"jitEnabled": True, "jitRole": joins_as}
        )
        assert saved.status_code == 200, saved.text
    # The keeper can still switch newcomers off.
    off = await client.patch("/v1/security/sso", headers=keeper, json={"jitEnabled": False})
    assert off.status_code == 200, off.text


async def test_saml_finish_is_bound_to_the_browser_and_single_use(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]], idp: FakeIdp
) -> None:
    owner = await signup(client, mailbox, "owner@acme-test.in")
    config = await setup_saml(client, owner, dns, idp)
    response = await client.post(
        "/v1/auth/sso/start", json={"email": "owner@acme-test.in", "browserKey": BROWSER}
    )
    query = parse_qs(urlsplit(response.json()["redirectUrl"]).query)
    request_id = etree.fromstring(
        zlib.decompress(base64.b64decode(query["SAMLRequest"][0]), -15)
    ).get("ID")
    state = query["RelayState"][0]
    saml_config = config["saml"]
    assert isinstance(saml_config, dict)
    acs = saml_config["acsUrl"]
    key = acs.rsplit("/", 2)[-2]
    raw = idp.response(
        email="owner@acme-test.in",
        acs=acs,
        audience=saml_config["spEntityId"],
        request_id=request_id,
    )
    form = {"SAMLResponse": base64.b64encode(raw).decode(), "RelayState": state}
    assert (await client.post(f"/v1/auth/sso/saml/{key}/acs", data=form)).status_code == 200
    # The same response posted again is refused.
    assert (await client.post(f"/v1/auth/sso/saml/{key}/acs", data=form)).status_code == 401
    # Another browser cannot finish it.
    response = await client.post(
        "/v1/auth/sso/finish", json={"state": state, "browserKey": "x" * 43}
    )
    assert response.status_code == 401
    response = await client.post(
        "/v1/auth/sso/finish", json={"state": state, "browserKey": BROWSER}
    )
    assert response.status_code == 200, response.text
    # Used once.
    response = await client.post(
        "/v1/auth/sso/finish", json={"state": state, "browserKey": BROWSER}
    )
    assert response.status_code == 401


# --- SCIM ---------------------------------------------------------------------------------------


async def scim_token(client: httpx.AsyncClient, owner: Account) -> str:
    response = await client.post(
        "/v1/security/scim-tokens", headers=owner.headers, json={"label": "Okta"}
    )
    assert response.status_code == 201, response.text
    token = response.json()["token"]
    listed = await client.get("/v1/security/sso", headers=owner.headers)
    assert all("token" not in item for item in listed.json()["scimTokens"])
    return token


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/scim+json"}


async def test_scim_create_filter_and_deactivate_ends_sessions(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]]
) -> None:
    owner = await signup(client, mailbox)
    await add_and_verify(client, owner, dns, "example.com")
    token = await scim_token(client, owner)
    response = await client.post(
        "/scim/v2/Users",
        headers=bearer(token),
        json={
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
            "userName": "Neha@Example.com",
            "externalId": "00u1",
            "name": {"givenName": "Neha", "familyName": "Rao"},
            "active": True,
        },
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["userName"] == "neha@example.com" and created["active"] is True
    assert created["externalId"] == "00u1"
    duplicate = await client.post(
        "/scim/v2/Users", headers=bearer(token), json={"userName": "neha@example.com"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["scimType"] == "uniqueness"

    found = await client.get(
        '/scim/v2/Users?filter=userName eq "neha@example.com"', headers=bearer(token)
    )
    assert found.json()["totalResults"] == 1
    assert found.json()["Resources"][0]["id"] == created["id"]
    none = await client.get(
        '/scim/v2/Users?filter=userName eq "nobody@example.com"', headers=bearer(token)
    )
    assert none.json()["totalResults"] == 0

    # A member who signed in with a password is switched off from the IdP: signed out at once.
    member_headers = await accept_new(
        client, await invite(client, mailbox, owner, "kiran@example.com")
    )
    assert (await client.get("/v1/me", headers=member_headers)).status_code == 200
    kiran = await client.get(
        '/scim/v2/Users?filter=userName eq "kiran@example.com"', headers=bearer(token)
    )
    kiran_id = kiran.json()["Resources"][0]["id"]
    response = await client.patch(
        f"/scim/v2/Users/{kiran_id}",
        headers=bearer(token),
        json={
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "Replace", "path": "active", "value": "False"}],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["active"] is False
    assert (await client.get("/v1/me", headers=member_headers)).status_code == 401
    response = await client.post(
        "/v1/auth/login", json={"email": "kiran@example.com", "password": PASSWORD}
    )
    assert response.status_code == 403

    # DELETE switches the membership off too; the account stays.
    response = await client.delete(f"/scim/v2/Users/{created['id']}", headers=bearer(token))
    assert response.status_code == 204
    again = await client.get(f"/scim/v2/Users/{created['id']}", headers=bearer(token))
    assert again.json()["active"] is False

    # The last Owner cannot be switched off from SCIM.
    response = await client.patch(
        f"/scim/v2/Users/{owner.user_id}",
        headers=bearer(token),
        json={"Operations": [{"op": "replace", "value": {"active": False}}]},
    )
    assert response.status_code == 400

    # Groups are teams.
    response = await client.post(
        "/scim/v2/Groups",
        headers=bearer(token),
        json={"displayName": "Sales North", "members": [{"value": str(owner.user_id)}]},
    )
    assert response.status_code == 201, response.text
    group = response.json()
    assert group["members"][0]["value"] == str(owner.user_id)
    response = await client.patch(
        f"/scim/v2/Groups/{group['id']}",
        headers=bearer(token),
        json={"Operations": [{"op": "remove", "path": f'members[value eq "{owner.user_id}"]'}]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["members"] == []


async def test_scim_follows_the_same_rules_as_people_and_access(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]]
) -> None:
    owner = await signup(client, mailbox, "owner@acme-test.in")
    co_owner = await accept_new(
        client, await invite(client, mailbox, owner, "coowner@acme-test.in", "owner")
    )
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "hr@acme-test.in", "admin")
    )
    await signup(client, mailbox, "someone@other-company.in")
    await signup(client, mailbox, "own@acme-test.in")
    await add_and_verify(client, owner, dns, "acme-test.in")
    made = await client.post(
        "/v1/security/scim-tokens", headers=admin, json={"label": "Admin's Okta"}
    )
    assert made.status_code == 201, made.text
    admins = made.json()["token"]

    # Only addresses on the company's verified domains, and never an existing account.
    for address, status in (
        ("someone@other-company.in", 400),
        ("ceo@bigbank-test.com", 400),
        ("own@acme-test.in", 409),
    ):
        refused = await client.post(
            "/scim/v2/Users", headers=bearer(admins), json={"userName": address}
        )
        assert refused.status_code == status, (address, refused.text)
    mine = await login(client, "someone@other-company.in")
    companies = await client.get("/v1/me", headers=mine.headers)
    assert "acme" not in companies.text.lower()
    joined = await client.post(
        "/scim/v2/Users", headers=bearer(admins), json={"userName": "new@acme-test.in"}
    )
    assert joined.status_code == 201, joined.text

    # A token an Admin made cannot switch an Owner off; an Owner's can.
    off = {"Operations": [{"op": "replace", "value": {"active": False}}]}
    found = await client.get(
        '/scim/v2/Users?filter=userName eq "coowner@acme-test.in"', headers=bearer(admins)
    )
    co_owner_id = found.json()["Resources"][0]["id"]
    refused = await client.patch(f"/scim/v2/Users/{co_owner_id}", headers=bearer(admins), json=off)
    assert refused.status_code == 403, refused.text
    assert (
        await client.delete(f"/scim/v2/Users/{co_owner_id}", headers=bearer(admins))
    ).status_code == 403
    assert (await client.get("/v1/me", headers=co_owner)).status_code == 200
    owners = await scim_token(client, owner)
    switched = await client.patch(f"/scim/v2/Users/{co_owner_id}", headers=bearer(owners), json=off)
    assert switched.status_code == 200, switched.text
    assert (await client.get("/v1/me", headers=co_owner)).status_code == 401


async def test_scim_tokens_are_per_company_and_revocable(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "owner@other.in")
    token_a, token_b = await scim_token(client, first), await scim_token(client, second)

    seen_by_a = await client.get("/scim/v2/Users", headers=bearer(token_a))
    emails = {item["userName"] for item in seen_by_a.json()["Resources"]}
    assert emails == {"owner@example.com"}
    response = await client.get(f"/scim/v2/Users/{second.user_id}", headers=bearer(token_a))
    assert response.status_code == 404
    response = await client.patch(
        f"/scim/v2/Users/{second.user_id}",
        headers=bearer(token_a),
        json={"Operations": [{"op": "replace", "path": "active", "value": False}]},
    )
    assert response.status_code == 404
    assert (await client.get("/v1/me", headers=second.headers)).status_code == 200
    seen_by_b = await client.get("/scim/v2/Users", headers=bearer(token_b))
    assert {item["userName"] for item in seen_by_b.json()["Resources"]} == {"owner@other.in"}

    # Wrong, missing and revoked tokens are refused in SCIM's error shape.
    response = await client.get("/scim/v2/Users", headers=bearer("jscim_not-a-real-token"))
    assert response.status_code == 401
    assert response.json()["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]
    assert (await client.get("/scim/v2/Users")).status_code == 401
    tokens = await client.get("/v1/security/sso", headers=first.headers)
    token_id = tokens.json()["scimTokens"][0]["id"]
    # Another company cannot revoke it.
    response = await client.delete(f"/v1/security/scim-tokens/{token_id}", headers=second.headers)
    assert response.status_code == 404
    response = await client.delete(f"/v1/security/scim-tokens/{token_id}", headers=first.headers)
    assert response.status_code == 200
    assert (await client.get("/scim/v2/Users", headers=bearer(token_a))).status_code == 401


async def test_scim_tokens_need_the_sign_in_settings_as_well_as_people(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "People admin", "permissions": ["members:manage"]},
    )
    assert role.status_code == 201, role.text
    people = await accept_new(
        client, await invite(client, mailbox, owner, "people@example.com", role.json()["name"])
    )
    await scim_token(client, owner)
    listed = (await client.get("/v1/security/sso", headers=owner.headers)).json()["scimTokens"]
    # Without Sign-in & security they cannot see tokens, so they cannot make or revoke one.
    assert (await client.get("/v1/security/sso", headers=people)).status_code == 403
    made = await client.post("/v1/security/scim-tokens", headers=people, json={"label": "HR"})
    assert made.status_code == 403
    revoke = await client.delete(f"/v1/security/scim-tokens/{listed[0]['id']}", headers=people)
    assert revoke.status_code == 403
    # The Owner (and an Admin) still can.
    assert (
        await client.post("/v1/security/scim-tokens", headers=owner.headers, json={"label": "HR"})
    ).status_code == 201


async def test_sso_still_asks_for_the_two_step_code(
    client: httpx.AsyncClient, mailbox: Mailbox, dns: dict[str, list[str]], idp: FakeIdp
) -> None:
    from tests.test_auth_two_step import _switch_on

    owner = await signup(client, mailbox, "owner@acme-test.in")
    secret, recovery = await _switch_on(client, owner)
    # Choosing the identity provider asks for her password and a code, here a recovery code.
    config = await setup_saml(client, owner, dns, idp, code=recovery[0])
    response = await saml_sign_in(client, idp, config, "owner@acme-test.in")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["two_step_required"] is True and "access_token" not in body
    response = await client.post(
        "/v1/auth/two-step",
        json={"challenge": body["challenge"], "code": code_at(secret, current_step() + 1)},
    )
    assert response.status_code == 200, response.text
    me = await client.get(
        "/v1/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    )
    assert me.json()["tenant"]["id"] == str(owner.tenant_id)
