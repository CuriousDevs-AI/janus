"""Electronic signature on a quote, with an audit trail.

What it is: on the customer's link they type their name, draw a signature and confirm a six-digit
code sent to their email. Janus records the IP, the browser, the time and the SHA-256 of the exact
PDF they signed, accepts the quote, and makes a signed copy: the quotation PDF followed by a
signature page and an audit certificate. Someone at the company with quotes:approve may then
countersign, which makes a new signed copy with both signatures.

What it is not: an Aadhaar eSign or a Digital Signature Certificate (DSC). Aadhaar eSign needs an
agreement with a licensed eSign service provider; none is connected, and the screens say so.

Tampering: the stored PDF and the signed copy are hashed again whenever the quote's signature
panel is read, and compared with the hashes recorded at signing.
"""

import base64
import hashlib
import hmac
import io
import secrets
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fpdf import FPDF
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import blobstore, email
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import price_book_schemas as ps
from janus_api.crm import quote_schemas as qs
from janus_api.crm import quotes, quotes_doc
from janus_api.crm.price_book_models import CrmQuoteEsign, CrmQuoteSignature, CrmQuoteSignOtp
from janus_api.crm.quote_models import CrmQuote, CrmQuoteEvent

IST = ZoneInfo("Asia/Kolkata")
CODE_MINUTES = 10
MAX_TRIES = 5
KIND = (
    "Electronic signature with an audit trail (typed name, drawn signature and a code sent to the"
    " signer's email). It is not an Aadhaar eSign or a Digital Signature Certificate (DSC)."
)
AADHAAR = ps.Check(
    ok=False,
    message="Aadhaar eSign needs an agreement with a licensed eSign service provider. None is"
    " connected, so quotes are signed electronically with an audit trail only.",
)
CONSENT = (
    "I have read this quotation and I accept it and its terms. I agree to sign it electronically"
    " and that my typed name, drawn signature and email confirmation are my signature."
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _code_hash(quote: CrmQuote, version: int, address: str, code: str) -> str:
    key = get_settings().jwt_secret.get_secret_value().encode()
    message = f"quote-sign:{quote.tenant_id}:{quote.id}:{version}:{address}:{code}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _mask(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}{'*' * max(1, len(local) - 1)}@{domain}"


def _ist(ts: datetime | None) -> str:
    return ts.astimezone(IST).strftime("%d %b %Y, %H:%M:%S IST") if ts else "-"


def signature_png(data_url: str) -> bytes:
    """The drawn signature as a clean PNG: a real image, a sensible size, and not blank."""
    prefix = "data:image/png;base64,"
    if not data_url.startswith(prefix):
        raise ApiError("signature_invalid", "Draw your signature in the box.", 422)
    try:
        raw = base64.b64decode(data_url[len(prefix) :], validate=True)
        opened = Image.open(io.BytesIO(raw))
        if opened.format != "PNG":
            raise ValueError("not a PNG")
        width, height = opened.size
        if not (50 <= width <= 3000 and 20 <= height <= 1500):
            raise ValueError("size")
        image: Image.Image = opened.convert("RGBA")
    except (ValueError, UnidentifiedImageError, OSError) as error:
        raise ApiError("signature_invalid", "Draw your signature in the box.", 422) from error
    # Ink: pixels that are visible and darker than the paper.
    background = Image.new("RGBA", image.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(background, image).convert("L")
    ink = sum(flat.histogram()[:200])
    if ink < 30:
        raise ApiError("signature_blank", "Draw your signature in the box.", 422)
    out = io.BytesIO()
    Image.alpha_composite(background, image).convert("RGB").save(out, format="PNG")
    return out.getvalue()


# ---------------------------------------------------------------------------------------------
# The signed copy
# ---------------------------------------------------------------------------------------------


def _t(value: Any) -> str:
    return quotes_doc._t(value)


async def _events(db: AsyncSession, quote: CrmQuote) -> list[CrmQuoteEvent]:
    return list(
        (
            await db.scalars(
                select(CrmQuoteEvent)
                .where(
                    CrmQuoteEvent.tenant_id == quote.tenant_id, CrmQuoteEvent.quote_id == quote.id
                )
                .order_by(CrmQuoteEvent.at, CrmQuoteEvent.id)
                .limit(60)
            )
        ).all()
    )


EVENT_LABELS = {
    "created": "Quote made",
    "edited": "Quote edited",
    "sent": "Sent",
    "viewed": "Opened by the customer",
    "sign_code_sent": "Signing code emailed",
    "sign_code_failed": "Wrong signing code",
    "accepted": "Accepted",
    "signed": "Signed by the customer",
    "countersigned": "Countersigned by the company",
    "approved": "Discount approved",
    "approval_requested": "Discount approval asked",
    "revised": "Revised",
}


def certificate_pdf(
    *,
    quote: CrmQuote,
    document: dict[str, Any],
    esign: CrmQuoteEsign,
    signatures: list[tuple[CrmQuoteSignature, bytes]],
    events: list[CrmQuoteEvent],
) -> bytes:
    pdf = FPDF(format="A4", unit="mm")
    pdf.set_margins(14, 14, 14)
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 7, "Signature page and audit certificate", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.5)
    seller = (document.get("seller") or {}).get("name") or ""
    pdf.multi_cell(
        0,
        4.5,
        _t(
            f"Quotation {quote.number}, revision {esign.version}, from {seller}."
            f" Total {quotes_doc._money((document.get('totals') or {}).get('total', '0'))}."
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(1)
    pdf.set_fill_color(245, 245, 245)
    pdf.multi_cell(0, 4.5, _t(KIND), fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    for sig, png in signatures:
        pdf.set_font("Helvetica", "B", 10)
        title = "Signed by the customer" if sig.party == "customer" else "Countersigned for "
        if sig.party == "company":
            title += seller or "the company"
        pdf.cell(0, 6, _t(title), new_x="LMARGIN", new_y="NEXT")
        top = pdf.get_y()
        pdf.image(io.BytesIO(png), x=pdf.l_margin, y=top, w=55, h=22, keep_aspect_ratio=True)
        pdf.set_draw_color(180)
        pdf.line(pdf.l_margin, top + 23, pdf.l_margin + 55, top + 23)
        pdf.set_xy(pdf.l_margin + 60, top)
        pdf.set_font("Helvetica", "", 8.5)
        rows = [
            ("Name", sig.signer_name + (f", {sig.signer_title}" if sig.signer_title else "")),
            ("Email", sig.signer_email or "-"),
            (
                "Email confirmed",
                _ist(sig.otp_verified_at)
                if sig.otp_verified_at
                else "Signed in to Janus as this person",
            ),
            ("Signed at", _ist(sig.signed_at)),
            ("IP address", sig.ip or "-"),
            ("Browser", (sig.user_agent or "-")[:110]),
            ("Signature image SHA-256", sig.signature_sha256),
        ]
        for label, value in rows:
            pdf.set_x(pdf.l_margin + 60)
            pdf.set_font("Helvetica", "B", 7.5)
            pdf.cell(32, 4, _t(label))
            pdf.set_font("Helvetica", "", 7.5)
            pdf.multi_cell(0, 4, _t(value), new_x="LMARGIN", new_y="NEXT")
        pdf.set_y(max(pdf.get_y(), top + 26))
        if sig.party == "customer" and sig.consent:
            pdf.set_font("Helvetica", "I", 7.5)
            pdf.multi_cell(0, 4, _t(f'They agreed: "{sig.consent}"'), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Document fingerprints", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Courier", "", 7.5)
    pdf.multi_cell(
        0,
        4,
        _t(
            f"SHA-256 of the quotation PDF signed (the pages before this one):\n"
            f"{esign.original_pdf_sha256}\n"
            f"SHA-256 of the quotation's recorded content:\n{esign.document_sha256 or '-'}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_font("Helvetica", "", 7.5)
    pdf.multi_cell(
        0,
        4,
        "To check the quotation, compute the SHA-256 of the PDF the customer was sent and"
        " compare it with the value above. The seller keeps the hash of this signed copy too.",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Audit trail", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 7.5)
    for ev in events:
        label = EVENT_LABELS.get(ev.kind, ev.kind.replace("_", " ").capitalize())
        who = f" - {ev.actor_label}" if ev.actor_label else ""
        where = f" - IP {ev.ip}" if ev.ip else ""
        pdf.multi_cell(
            0,
            4,
            _t(f"{_ist(ev.at)}  v{ev.version}  {label}{who}{where}"),
            new_x="LMARGIN",
            new_y="NEXT",
        )
    return bytes(pdf.output())


def combine(original: bytes, certificate: bytes, title: str) -> bytes:
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(original)))
    writer.append(PdfReader(io.BytesIO(certificate)))
    writer.add_metadata({"/Title": title, "/Producer": "Janus", "/Subject": "Signed quotation"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def _signatures(db: AsyncSession, quote: CrmQuote, version: int) -> list[CrmQuoteSignature]:
    return list(
        (
            await db.scalars(
                select(CrmQuoteSignature)
                .where(
                    CrmQuoteSignature.tenant_id == quote.tenant_id,
                    CrmQuoteSignature.quote_id == quote.id,
                    CrmQuoteSignature.version == version,
                )
                .order_by(CrmQuoteSignature.signed_at, CrmQuoteSignature.id)
            )
        ).all()
    )


async def _rebuild(db: AsyncSession, quote: CrmQuote, esign: CrmQuoteEsign) -> None:
    """Makes the signed copy again from the stored PDF and every signature so far."""
    original = await blobstore.get(esign.original_pdf_key)
    if sha256(original) != esign.original_pdf_sha256:
        raise ApiError(
            "pdf_tampered",
            "The stored quotation PDF no longer matches what was signed. Nothing was changed.",
            409,
        )
    sigs = await _signatures(db, quote, esign.version)
    images = [(s, await blobstore.get(s.signature_key)) for s in sigs]
    version_row = await quotes_doc.frozen(db, quote, esign.version)
    document = (version_row.document if version_row else None) or {}
    certificate = certificate_pdf(
        quote=quote,
        document=document,
        esign=esign,
        signatures=images,
        events=await _events(db, quote),
    )
    signed = combine(original, certificate, f"Quotation {quote.number} (signed)")
    digest = sha256(signed)
    key = f"quotes/{quote.tenant_id}/{quote.id}/v{esign.version}-signed-{digest[:12]}.pdf"
    try:
        await blobstore.put(key, signed)
    except OSError as error:
        raise ApiError(
            "pdf_failed", "The signed PDF could not be saved. Try again.", 503
        ) from error
    esign.signed_pdf_key, esign.signed_pdf_sha256, esign.updated_at = key, digest, now()
    await db.flush()


async def _store_signature(
    quote: CrmQuote, version: int, party: str, png: bytes
) -> tuple[str, str]:
    digest = sha256(png)
    key = f"quotes/{quote.tenant_id}/{quote.id}/v{version}-sign-{party}-{digest[:12]}.png"
    try:
        await blobstore.put(key, png)
    except OSError as error:
        raise ApiError(
            "sign_failed", "The signature could not be saved. Try again.", 503
        ) from error
    return key, digest


# ---------------------------------------------------------------------------------------------
# The customer's side
# ---------------------------------------------------------------------------------------------


async def start(
    db: AsyncSession, token: str, data: ps.SignStartIn, ip: str | None, user_agent: str
) -> ps.SignStartOut:
    from janus_api.crm import quotes_public as pub

    quote = await pub._quote(db, token)
    pub._count(quote, "post")
    row = await pub._version(db, quote)
    pub._refuse_closed(quote, row, data.version)
    address = str(data.email).strip().lower()
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires = now() + timedelta(minutes=CODE_MINUTES)
    db.add(
        CrmQuoteSignOtp(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            version=row.version,
            email=address,
            code_hash=_code_hash(quote, row.version, address, code),
            expires_at=expires,
            ip=ip,
        )
    )
    company = ((row.document or {}).get("seller") or {}).get("name") or "the seller"
    await email.get_sender().send(
        address,
        f"Your code to sign quotation {quote.number}",
        f"Hello {' '.join(data.name.split())},\n\n"
        f"Your code to sign quotation {quote.number} from {company} is {code}.\n"
        f"It works for {CODE_MINUTES} minutes. If you did not ask for it, ignore this email.\n",
    )
    quotes.event(
        db,
        quote,
        "sign_code_sent",
        label=f"Customer: {' '.join(data.name.split())}"[:160],
        ip=ip,
        user_agent=user_agent,
        details={"email": _mask(address)},
    )
    await db.flush()
    dev = get_settings().email_backend != "smtp"
    return ps.SignStartOut(
        sentTo=_mask(address),
        expiresAt=expires,
        devNote="Email is not set up on this server, so the code was written to the server log."
        if dev
        else None,
    )


async def _check_code(
    db: AsyncSession, quote: CrmQuote, version: int, address: str, code: str
) -> CrmQuoteSignOtp:
    otp = await db.scalar(
        select(CrmQuoteSignOtp)
        .where(
            CrmQuoteSignOtp.tenant_id == quote.tenant_id,
            CrmQuoteSignOtp.quote_id == quote.id,
            CrmQuoteSignOtp.version == version,
            CrmQuoteSignOtp.email == address,
            CrmQuoteSignOtp.used_at.is_(None),
        )
        .order_by(CrmQuoteSignOtp.id.desc())
        .limit(1)
        .with_for_update()
    )
    if otp is None or otp.expires_at < now():
        raise ApiError(
            "code_expired", "That code has expired. Ask for a new one.", 409, commit=True
        )
    if otp.attempts >= MAX_TRIES:
        raise ApiError("code_locked", "Too many wrong codes. Ask for a new one.", 429, commit=True)
    otp.attempts += 1
    if not hmac.compare_digest(otp.code_hash, _code_hash(quote, version, address, code)):
        quotes.event(db, quote, "sign_code_failed", label="Customer")
        await db.flush()
        raise ApiError(
            "code_wrong", "That code is not right. Check the email and try again.", 422, commit=True
        )
    otp.verified_at = otp.used_at = now()
    return otp


async def sign(
    db: AsyncSession, token: str, data: ps.SignIn, ip: str | None, user_agent: str
) -> qs.PublicQuoteOut:
    from janus_api.crm import quotes_public as pub

    quote = await pub._quote(db, token)
    pub._count(quote, "post")
    row = await pub._version(db, quote)
    pub._refuse_closed(quote, row, data.version)
    png = signature_png(data.signature)
    address = str(data.email).strip().lower()
    otp = await _check_code(db, quote, row.version, address, data.code)
    owner = await db.get(User, quote.owner_id or quote.created_by or 0)
    if owner is None:
        raise ApiError(
            "quote_unavailable", "This quotation cannot be signed online. Contact the seller.", 409
        )
    # The exact bytes the customer downloads from the link are what they sign.
    original, _name = await quotes_doc.pdf_of(db, quote, row.version)
    pdf_hash = sha256(original)
    name = " ".join(data.name.split())
    await set_context(db, tenant_id=quote.tenant_id, user_id=owner.id)
    await quotes.accept(
        db,
        quote,
        quotes.system_actor(owner, quote.tenant_id),
        via="esign",
        user_id=None,
        label=f"Customer: {name}"[:160],
        name=name,
        contact=address,
        ip=ip,
        user_agent=user_agent,
        doc_sha=row.sha256,
    )
    key, sig_hash = await _store_signature(quote, row.version, "customer", png)
    original_key = row.pdf_key
    if not original_key:
        original_key = f"quotes/{quote.tenant_id}/{quote.id}/v{row.version}-{pdf_hash[:12]}.pdf"
        await blobstore.put(original_key, original)
    esign = CrmQuoteEsign(
        tenant_id=quote.tenant_id,
        quote_id=quote.id,
        version=row.version,
        original_pdf_key=original_key,
        original_pdf_sha256=pdf_hash,
        document_sha256=row.sha256,
    )
    db.add(esign)
    ts = now()
    db.add(
        CrmQuoteSignature(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            version=row.version,
            party="customer",
            signer_name=name,
            signer_email=address,
            signature_key=key,
            signature_sha256=sig_hash,
            pdf_sha256=pdf_hash,
            ip=ip,
            user_agent=(user_agent or "")[:512] or None,
            consent=CONSENT,
            otp_verified_at=otp.verified_at,
            signed_at=ts,
        )
    )
    quotes.event(
        db,
        quote,
        "signed",
        label=f"Customer: {name}"[:160],
        ip=ip,
        user_agent=user_agent,
        details={"pdfSha256": pdf_hash, "email": _mask(address)},
    )
    await db.flush()
    await _rebuild(db, quote, esign)
    record(
        db,
        "quote.signed",
        user_id=owner.id,
        tenant_id=quote.tenant_id,
        ip=ip,
        details={
            "quote_id": quote.id,
            "number": quote.number,
            "version": row.version,
            "party": "customer",
            "pdf_sha256": pdf_hash,
        },
    )
    await pub._notify(db, quote, "quote_accepted", f"Signed online by {name}.")
    return await pub._out(db, quote, row)


async def public_state(db: AsyncSession, quote: CrmQuote, version: int) -> dict[str, Any]:
    sigs = await _signatures(db, quote, version)
    customer = next((s for s in sigs if s.party == "customer"), None)
    return {
        "signed": customer is not None,
        "signedBy": customer.signer_name if customer else None,
        "signedAt": customer.signed_at if customer else None,
        "countersigned": any(s.party == "company" for s in sigs),
    }


async def public_signed_pdf(db: AsyncSession, token: str) -> tuple[bytes, str]:
    from janus_api.crm import quotes_public as pub

    quote = await pub._quote(db, token)
    pub._count(quote, "get")
    row = await pub._version(db, quote)
    esign = await _esign(db, quote, row.version)
    if esign is None or not esign.signed_pdf_key:
        raise ApiError("not_signed", "This quotation has not been signed online.", 404, commit=True)
    data = await blobstore.get(esign.signed_pdf_key)
    await db.flush()
    return data, signed_name(quote, row.version)


def signed_name(quote: CrmQuote, version: int) -> str:
    return quotes.filename(quote, version).replace(".pdf", "-signed.pdf")


# ---------------------------------------------------------------------------------------------
# The company's side
# ---------------------------------------------------------------------------------------------


async def _esign(db: AsyncSession, quote: CrmQuote, version: int | None = None) -> Any:
    query = select(CrmQuoteEsign).where(
        CrmQuoteEsign.tenant_id == quote.tenant_id, CrmQuoteEsign.quote_id == quote.id
    )
    if version is not None:
        query = query.where(CrmQuoteEsign.version == version)
    return await db.scalar(query.order_by(CrmQuoteEsign.version.desc()).limit(1))


async def _check(key: str | None, expected: str | None, what: str) -> ps.Check:
    if not key or not expected:
        return ps.Check(ok=False, message=f"There is no {what} yet.")
    try:
        data = await blobstore.get(key)
    except OSError:
        return ps.Check(ok=False, message=f"The stored {what} is missing.")
    if sha256(data) != expected:
        return ps.Check(
            ok=False,
            message=f"The stored {what} has changed since it was signed. Do not rely on it.",
        )
    return ps.Check(ok=True, message=f"The {what} matches its recorded SHA-256.")


def _can_countersign(actor: Actor, sigs: list[CrmQuoteSignature]) -> bool:
    return (
        "quotes:approve" in actor.permissions
        and any(s.party == "customer" for s in sigs)
        and not any(s.party == "company" for s in sigs)
    )


async def summary(db: AsyncSession, actor: Actor, quote_id: int) -> ps.EsignSummary:
    quote = await quotes.visible(db, actor, quote_id)
    esign = await _esign(db, quote)
    if esign is None:
        return ps.EsignSummary(signed=None, aadhaar=AADHAAR)
    sigs = await _signatures(db, quote, esign.version)
    return ps.EsignSummary(
        signed=ps.EsignOut(
            version=esign.version,
            originalPdfSha256=esign.original_pdf_sha256,
            signedPdfSha256=esign.signed_pdf_sha256,
            signatures=[
                ps.SignatureOut(
                    party=s.party,
                    name=s.signer_name,
                    email=s.signer_email,
                    title=s.signer_title,
                    signedAt=s.signed_at,
                    otpVerifiedAt=s.otp_verified_at,
                    ip=s.ip,
                    userAgent=s.user_agent,
                    pdfSha256=s.pdf_sha256,
                )
                for s in sigs
            ],
            originalCheck=await _check(
                esign.original_pdf_key, esign.original_pdf_sha256, "quotation PDF"
            ),
            signedCheck=await _check(esign.signed_pdf_key, esign.signed_pdf_sha256, "signed copy"),
            canCountersign=_can_countersign(actor, sigs),
            kind=KIND,
        ),
        aadhaar=AADHAAR,
    )


async def signed_pdf(db: AsyncSession, actor: Actor, quote_id: int) -> tuple[bytes, str]:
    quote = await quotes.visible(db, actor, quote_id)
    esign = await _esign(db, quote)
    if esign is None or not esign.signed_pdf_key:
        raise ApiError("not_signed", "This quote has not been signed online.", 404)
    check = await _check(esign.signed_pdf_key, esign.signed_pdf_sha256, "signed copy")
    if not check.ok:
        raise ApiError("pdf_tampered", check.message, 409)
    return await blobstore.get(esign.signed_pdf_key), signed_name(quote, esign.version)


async def countersign(
    db: AsyncSession,
    actor: Actor,
    quote_id: int,
    data: ps.CountersignIn,
    ip: str | None,
    user_agent: str,
) -> ps.EsignSummary:
    quote = await quotes.visible(db, actor, quote_id, lock=True)
    esign = await _esign(db, quote)
    if esign is None:
        raise ApiError("not_signed", "The customer has not signed this quote yet.", 409)
    sigs = await _signatures(db, quote, esign.version)
    if any(s.party == "company" for s in sigs):
        raise ApiError("already_countersigned", "This quote is already countersigned.", 409)
    if "quotes:approve" not in actor.permissions:
        raise ApiError("forbidden", "A sales manager or admin countersigns quotes.", 403)
    png = signature_png(data.signature)
    # The countersignature is on the very PDF the customer signed.
    check = await _check(esign.original_pdf_key, esign.original_pdf_sha256, "quotation PDF")
    if not check.ok:
        raise ApiError("pdf_tampered", check.message, 409)
    settings = await quotes.settings_of(db, quote.tenant_id)
    key, sig_hash = await _store_signature(quote, esign.version, "company", png)
    db.add(
        CrmQuoteSignature(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            version=esign.version,
            party="company",
            signer_name=actor.user.name[:120],
            signer_email=actor.user.email,
            signer_title=(data.title.strip() or settings.signatory_title or None),
            user_id=actor.user.id,
            signature_key=key,
            signature_sha256=sig_hash,
            pdf_sha256=esign.original_pdf_sha256,
            ip=ip,
            user_agent=(user_agent or "")[:512] or None,
            consent="Countersigned for the company while signed in to Janus.",
            signed_at=now(),
        )
    )
    quotes.event(
        db,
        quote,
        "countersigned",
        user_id=actor.user.id,
        label=actor.user.name[:160],
        ip=ip,
        user_agent=user_agent,
        details={"pdfSha256": esign.original_pdf_sha256},
    )
    await db.flush()
    await _rebuild(db, quote, esign)
    record(
        db,
        "quote.countersigned",
        user_id=actor.user.id,
        tenant_id=quote.tenant_id,
        ip=ip,
        details={"quote_id": quote.id, "number": quote.number, "version": esign.version},
    )
    return await summary(db, actor, quote_id)
