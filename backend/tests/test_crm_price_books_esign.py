"""Price books (price by customer, deal, quantity tier and date; discount limits by role) and the
electronic signature on a quote (email code, the hash of the exact PDF, the signed copy and its
certificate, tampering, countersigning), each kept to its own company."""

import base64
import hashlib
import io
import re
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core import blobstore
from janus_api.crm import attachments
from janus_api.crm.quotes import today as ist_today
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


@pytest.fixture(autouse=True)
def files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))  # Removes stored files.
    return tmp_path


@pytest.fixture(autouse=True)
async def clear_products(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_products CASCADE"))


def _png() -> str:
    image = Image.new("RGBA", (320, 120), (255, 255, 255, 0))
    draw = ImageDraw.Draw(image)
    draw.line(
        [(20, 90), (90, 30), (160, 95), (230, 25), (300, 80)], fill=(20, 20, 20, 255), width=5
    )
    out = io.BytesIO()
    image.save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def _blank_png() -> str:
    out = io.BytesIO()
    Image.new("RGBA", (320, 120), (255, 255, 255, 0)).save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


async def _product(client: httpx.AsyncClient, who: dict[str, str], name: str, price: str) -> str:
    made = await client.post(
        "/v1/products",
        headers=who,
        json={"name": name, "unitPrice": price, "hsn": "9403", "taxPct": "18"},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(client: httpx.AsyncClient, who: dict[str, str], key: str) -> tuple[str, str]:
    lead = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": key},
        json={
            "name": f"Ravi {key}",
            "phone": f"9000{abs(hash(key)) % 1000000:06d}",
            "company": "Acme Traders",
        },
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=who,
        json={"name": f"Order {key}", "amount": "0", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    return str(deal.json()["id"]), str(lead.json()["id"])


async def _item(
    client: httpx.AsyncClient,
    who: dict[str, str],
    deal_id: str,
    product: str,
    qty: str = "2",
    price: str | None = "1000.00",
) -> None:
    # Without a price, the deal's price book (else the catalogue) prices the line.
    made = await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=who,
        json={
            "productId": product,
            "description": "Steel rack",
            "quantity": qty,
            "gstRate": 18,
            "hsn": "9403",
            **({"unitPrice": price} if price is not None else {}),
        },
    )
    assert made.status_code == 201, made.text


async def _book(
    client: httpx.AsyncClient,
    who: dict[str, str],
    name: str,
    entries: list[dict[str, Any]],
    **extra: Any,
) -> str:
    made = await client.post(
        "/v1/price-books", headers=who, json={"name": name, "entries": entries, **extra}
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _price(
    client: httpx.AsyncClient, who: dict[str, str], quote_id: str, product: str, qty: str
) -> dict[str, Any]:
    got = await client.get(
        f"/v1/quotes/{quote_id}/price?productId={product}&quantity={qty}", headers=who
    )
    assert got.status_code == 200, got.text
    return dict(got.json())


async def _assign(
    client: httpx.AsyncClient, who: dict[str, str], kind: str, record: str, book: str | None
) -> httpx.Response:
    return await client.put(
        "/v1/price-books/assign",
        headers=who,
        json={"kind": kind, "recordId": record, "priceBookId": book},
    )


async def _contact_of(admin_engine: AsyncEngine, deal_id: str) -> str:
    async with admin_engine.connect() as db:
        found = await db.scalar(
            text(
                "SELECT l.contact_id FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :d"
            ),
            {"d": int(deal_id)},
        )
    return str(found)


# ---------------------------------------------------------------------------------------------
# Price books
# ---------------------------------------------------------------------------------------------


async def test_price_follows_deal_then_customer_then_default_by_tier_and_date(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    today = ist_today()
    retail = await _book(
        client,
        h,
        "Retail",
        [
            {"productId": rack, "minQty": "1", "unitPrice": "950"},
            {"productId": rack, "minQty": "10", "unitPrice": "900"},
            # A price that starts next month is not used yet.
            {
                "productId": rack,
                "minQty": "1",
                "unitPrice": "990",
                "validFrom": (today + timedelta(days=30)).isoformat(),
            },
        ],
        isDefault=True,
    )
    wholesale = await _book(client, h, "Wholesale", [{"productId": rack, "unitPrice": "800"}])
    distributor = await _book(
        client, h, "Distributor", [{"productId": rack, "unitPrice": "700"}], active=False
    )
    expired = await _book(
        client,
        h,
        "Diwali 2025",
        [{"productId": rack, "unitPrice": "600"}],
        validFrom=(today - timedelta(days=60)).isoformat(),
        validTo=(today - timedelta(days=1)).isoformat(),
    )
    export = await _book(
        client, h, "Export USD", [{"productId": rack, "unitPrice": "12"}], currency="USD"
    )
    # Only one default: making another the default moves it.
    books = (await client.get("/v1/price-books", headers=h)).json()
    assert [b["name"] for b in books if b["isDefault"]] == ["Retail"]
    assert {b["name"]: b["live"] for b in books}["Diwali 2025"] is False

    deal_id, _ = await _deal(client, h, "pb-1")
    contact = await _contact_of(admin_engine, deal_id)
    await _item(client, h, deal_id, rack, price=None)
    quote = await client.post(f"/v1/deals/{deal_id}/quote", headers=h, json={"sameState": True})
    assert quote.status_code == 201, quote.text
    q = quote.json()
    # The deal line took the default book's price for its quantity, and the quote keeps it.
    assert q["items"][0]["unitPrice"] == "950.00" and q["items"][0]["listPrice"] == "950.00"

    p = await _price(client, h, q["id"], rack, "1")
    assert (p["unitPrice"], p["source"], p["priceBookName"]) == ("950.00", "default", "Retail")
    assert (await _price(client, h, q["id"], rack, "12"))["unitPrice"] == "900.00"
    assert (await _price(client, h, q["id"], rack, "10"))["minQty"] == "10"

    # The customer's book wins over the default; the deal's wins over the customer's.
    assert (await _assign(client, h, "contact", contact, wholesale)).status_code == 200
    p = await _price(client, h, q["id"], rack, "12")
    assert (p["unitPrice"], p["source"]) == ("800.00", "customer")
    # A switched-off or out-of-date book is passed over.
    assert (await _assign(client, h, "deal", deal_id, distributor)).status_code == 200
    assert (await _price(client, h, q["id"], rack, "1"))["source"] == "customer"
    assert (await _assign(client, h, "deal", deal_id, expired)).status_code == 200
    assert (await _price(client, h, q["id"], rack, "1"))["source"] == "customer"
    # A dollar book never prices a rupee quote, and says so.
    assert (await _assign(client, h, "deal", deal_id, export)).status_code == 200
    p = await _price(client, h, q["id"], rack, "1")
    assert p["unitPrice"] == "800.00" and "USD" in (p["note"] or "")
    applies = (await client.get(f"/v1/deals/{deal_id}/price-book", headers=h)).json()
    assert applies["effectiveBookName"] == "Wholesale" and applies["dealBook"]["priceBookName"]
    # Taking assignments off falls back to the default, then the catalogue.
    await _assign(client, h, "deal", deal_id, None)
    await _assign(client, h, "contact", contact, None)
    assert (await _price(client, h, q["id"], rack, "1"))["priceBookName"] == "Retail"
    await client.delete(f"/v1/price-books/{retail}", headers=h)
    p = await _price(client, h, q["id"], rack, "1")
    assert (p["unitPrice"], p["source"], p["listPrice"]) == ("1000.00", "catalogue", None)

    # The deal takes the book prices again, and refreshing the quote from the deal follows;
    # GST is worked out as before.
    await _assign(client, h, "deal", deal_id, wholesale)
    repriced = await client.post(f"/v1/deals/{deal_id}/items/book-prices", headers=h)
    assert repriced.status_code == 200, repriced.text
    refreshed = (await client.post(f"/v1/quotes/{q['id']}/refresh", headers=h)).json()
    assert refreshed["items"][0]["unitPrice"] == "800.00"
    assert refreshed["taxable"] == "1600.00" and refreshed["cgst"] == "144.00"

    bad = await client.post(
        "/v1/price-books",
        headers=h,
        json={
            "name": "Bad",
            "entries": [
                {"productId": rack, "unitPrice": "1"},
                {"productId": rack, "unitPrice": "2"},
            ],
        },
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "duplicate_tier"
    async with admin_engine.connect() as db:
        actions = set(
            (
                await db.scalars(
                    text("SELECT action FROM audit_log WHERE action LIKE 'price_book.%'")
                )
            ).all()
        )
    assert {"price_book.created", "price_book.assigned", "price_book.deleted"} <= actions


async def test_selling_below_the_book_counts_against_the_roles_discount_limit(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    await _book(client, h, "Retail", [{"productId": rack, "unitPrice": "1000"}], isDefault=True)

    # A rep can neither set limits nor manage or assign books.
    assert (
        await client.put(
            "/v1/quotes/discount-limits",
            headers=rep,
            json={"limits": [{"role": "agent", "maxPct": "50"}]},
        )
    ).status_code == 403
    assert (
        await client.post("/v1/price-books", headers=rep, json={"name": "Mine"})
    ).status_code == 403
    limits = (await client.get("/v1/quotes/discount-limits", headers=h)).json()
    assert {r["role"] for r in limits["limits"]} >= {"agent", "manager"}
    saved = await client.put(
        "/v1/quotes/discount-limits", headers=h, json={"limits": [{"role": "agent", "maxPct": "5"}]}
    )
    assert saved.status_code == 200
    assert {r["role"]: r["maxPct"] for r in saved.json()["limits"]}["agent"] == "5.00"

    deal_id, _ = await _deal(client, rep, "lim-1")
    await _item(client, rep, deal_id, rack)
    q = (
        await client.post(f"/v1/deals/{deal_id}/quote", headers=rep, json={"sameState": True})
    ).json()
    assert q["approval"]["state"] == "not_needed" and q["approval"]["limitPct"] == "5.00"
    # The rep types 900 against a book price of 1000: 10% off, above the agent's 5%.
    line = q["items"][0]
    body = {
        "lockVersion": q["lockVersion"],
        "title": q["title"],
        "validUntil": q["validUntil"],
        "notes": "",
        "terms": "",
        "paymentTerms": "",
        "deliveryTerms": "",
        "supplyType": q["supplyType"],
        "sameState": True,
        "billTo": {"name": q["billTo"]["name"], "company": q["billTo"]["company"]},
        "quoteDiscount": "0",
        "lines": [
            {
                "productId": rack,
                "description": line["description"],
                "hsn": "9403",
                "quantity": "2",
                "unitPrice": "900",
                "gstRate": "18",
            }
        ],
    }
    edited = await client.put(f"/v1/quotes/{q['id']}", headers=rep, json=body)
    assert edited.status_code == 200, edited.text
    e = edited.json()
    assert e["items"][0]["listPrice"] == "1000.00" and e["maxDiscountPct"] == "10.00"
    assert e["approval"]["state"] == "required" and "request_approval" in e["allowedActions"]
    asked = await client.post(f"/v1/quotes/{q['id']}/request-approval", headers=rep, json={})
    assert asked.json()["approval"]["state"] == "pending"

    # Within the limit needs nothing: a 15% role limit clears the same price.
    await client.put(
        "/v1/quotes/discount-limits",
        headers=h,
        json={"limits": [{"role": "agent", "maxPct": "15"}]},
    )
    again = await client.put(
        f"/v1/quotes/{q['id']}", headers=rep, json={**body, "lockVersion": e["lockVersion"]}
    )
    assert again.json()["approval"]["state"] == "not_needed"
    # Back to the company's limit (none): no role limit row left.
    cleared = await client.put(
        "/v1/quotes/discount-limits",
        headers=h,
        json={"limits": [{"role": "agent", "maxPct": None}]},
    )
    assert {r["role"]: r["maxPct"] for r in cleared.json()["limits"]}["agent"] is None


# ---------------------------------------------------------------------------------------------
# E-signature
# ---------------------------------------------------------------------------------------------


async def _sent_quote(
    client: httpx.AsyncClient, mailbox: Mailbox, who: dict[str, str], key: str
) -> tuple[str, str]:
    rack = await _product(client, who, f"Rack {key}", "1000")
    deal_id, _ = await _deal(client, who, key)
    await _item(client, who, deal_id, rack)
    q = (
        await client.post(f"/v1/deals/{deal_id}/quote", headers=who, json={"sameState": True})
    ).json()
    sent = await client.post(
        f"/v1/quotes/{q['id']}/send", headers=who, json={"channel": "manual", "note": "By hand"}
    )
    assert sent.status_code == 200, sent.text
    return q["id"], str(sent.json()["link"]).rsplit("/", 1)[1]


def _code(mailbox: Mailbox, address: str) -> str:
    for to, _subject, body in reversed(mailbox.messages):
        if to == address:
            found = re.search(r"\b(\d{6})\b", body)
            assert found
            return found.group(1)
    raise AssertionError("No signing code")


async def test_the_customer_signs_with_an_email_code_and_the_pdf_hash_matches(
    client: httpx.AsyncClient, mailbox: Mailbox, files: Path
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    quote_id, token = await _sent_quote(client, mailbox, owner.headers, "sign-1")
    base = f"/v1/public/quotes/{token}"
    view = (await client.get(base)).json()
    assert view["canSign"] and not view["signed"]
    pdf = (await client.get(f"{base}/pdf")).content
    who = {"name": "Ravi Kumar", "email": "Ravi@Buyer.example", "version": 1}

    started = await client.post(f"{base}/sign/start", json=who)
    assert started.status_code == 200, started.text
    assert started.json()["sentTo"] == "r***@buyer.example"
    code = _code(mailbox, "ravi@buyer.example")
    sign = {**who, "signature": _png(), "agree": True}

    blank = await client.post(
        f"{base}/sign", json={**sign, "code": code, "signature": _blank_png()}
    )
    assert blank.status_code == 422 and blank.json()["error"]["code"] == "signature_blank"
    wrong = "000000" if code != "000000" else "111111"
    bad = await client.post(f"{base}/sign", json={**sign, "code": wrong})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "code_wrong"
    # A code for one email does not sign as another.
    other = await client.post(
        f"{base}/sign", json={**sign, "email": "x@buyer.example", "code": code}
    )
    assert other.status_code == 409 and other.json()["error"]["code"] == "code_expired"

    signed = await client.post(f"{base}/sign", json={**sign, "code": code})
    assert signed.status_code == 200, signed.text
    out = signed.json()
    assert out["status"] == "accepted" and out["signed"] and out["signedBy"] == "Ravi Kumar"
    # The code is spent.
    again = await client.post(f"{base}/sign", json={**sign, "code": code})
    assert again.status_code == 409

    q = (await client.get(f"/v1/quotes/{quote_id}", headers=owner.headers)).json()
    assert (q["status"], q["acceptedVia"]) == ("accepted", "esign")
    panel = (await client.get(f"/v1/quotes/{quote_id}/signature", headers=owner.headers)).json()
    s = panel["signed"]
    assert panel["aadhaar"]["ok"] is False and "licensed" in panel["aadhaar"]["message"]
    assert "not an Aadhaar eSign" in s["kind"]
    # The hash is of the exact PDF the customer downloads.
    assert s["originalPdfSha256"] == hashlib.sha256(pdf).hexdigest()
    customer = s["signatures"][0]
    assert customer["pdfSha256"] == s["originalPdfSha256"] and customer["otpVerifiedAt"]
    assert (customer["ip"], customer["userAgent"], customer["email"]) == (
        "127.0.0.1",
        "Janus tests",
        "ravi@buyer.example",
    )
    assert s["originalCheck"]["ok"] and s["signedCheck"]["ok"]

    copy = await client.get(f"/v1/quotes/{quote_id}/signed-pdf", headers=owner.headers)
    assert (
        copy.status_code == 200 and hashlib.sha256(copy.content).hexdigest() == s["signedPdfSha256"]
    )
    signed_pages = PdfReader(io.BytesIO(copy.content)).pages
    assert len(signed_pages) == len(PdfReader(io.BytesIO(pdf)).pages) + 1
    certificate = signed_pages[-1].extract_text()
    assert s["originalPdfSha256"] in certificate.replace("\n", "") and "Ravi Kumar" in certificate
    assert (await client.get(f"{base}/signed-pdf")).content == copy.content
    # The audit log credits the customer with the signature and the win, not the deal's owner.
    trail = (
        await client.get("/v1/audit/events?area=sales&limit=30", headers=owner.headers)
    ).json()["events"]
    theirs = {e["action"] for e in trail if e["who"] == "Customer: Ravi Kumar"}
    assert {"quote.signed", "quote.status_changed", "deal.won"} <= theirs
    owners = {e["action"] for e in trail if e["whoId"] == str(owner.user_id)}
    assert not owners & {"quote.signed", "deal.won"}

    # The company countersigns: a rep cannot; a manager can, once.
    rep_try = await client.post(
        f"/v1/quotes/{quote_id}/countersign", headers=rep, json={"signature": _png(), "agree": True}
    )
    assert rep_try.status_code == 403
    counter = await client.post(
        f"/v1/quotes/{quote_id}/countersign",
        headers=owner.headers,
        json={"title": "Director", "signature": _png(), "agree": True},
    )
    assert counter.status_code == 200, counter.text
    c = counter.json()["signed"]
    assert [x["party"] for x in c["signatures"]] == ["customer", "company"]
    assert (
        c["signedPdfSha256"] != s["signedPdfSha256"]
        and c["originalPdfSha256"] == s["originalPdfSha256"]
    )
    assert c["canCountersign"] is False
    # The customer-only copy it replaces, with their name, email, IP and signature, is removed.
    assert [p.name for p in files.rglob("*-signed-*.pdf")] == [
        f"v1-signed-{c['signedPdfSha256'][:12]}.pdf"
    ]
    # The company's own countersignature stays with the person who signed.
    trail = (await client.get("/v1/audit/events?area=sales&limit=5", headers=owner.headers)).json()[
        "events"
    ]
    countersigned = next(e for e in trail if e["action"] == "quote.countersigned")
    assert countersigned["whoId"] == str(owner.user_id)
    twice = await client.post(
        f"/v1/quotes/{quote_id}/countersign",
        headers=owner.headers,
        json={"signature": _png(), "agree": True},
    )
    assert twice.status_code == 409
    assert (await client.get(base)).json()["countersigned"] is True

    # Tampering: change one byte of the stored quotation PDF and the check fails.
    stored = next(p for p in files.rglob("*.pdf") if "signed" not in p.name)
    raw = bytearray(stored.read_bytes())
    raw[-10] = (raw[-10] + 1) % 256
    stored.write_bytes(bytes(raw))
    panel = (await client.get(f"/v1/quotes/{quote_id}/signature", headers=owner.headers)).json()
    assert panel["signed"]["originalCheck"]["ok"] is False
    assert "changed" in panel["signed"]["originalCheck"]["message"]
    signed_file = next(
        p for p in files.rglob("*-signed-*.pdf") if c["signedPdfSha256"][:12] in p.name
    )
    signed_file.write_bytes(signed_file.read_bytes() + b"\n%tampered")
    refused = await client.get(f"/v1/quotes/{quote_id}/signed-pdf", headers=owner.headers)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "pdf_tampered"


async def test_a_quote_whose_stored_pdf_is_lost_is_signed_on_a_copy_that_is_kept(
    client: httpx.AsyncClient, mailbox: Mailbox, files: Path
) -> None:
    owner = await signup(client, mailbox)
    quote_id, token = await _sent_quote(client, mailbox, owner.headers, "sign-lost")
    base = f"/v1/public/quotes/{token}"
    pdf = (await client.get(f"{base}/pdf")).content
    # The file leaves storage while the version still names it.
    for stored in files.rglob("*.pdf"):
        stored.unlink()
    who = {"name": "Ravi Kumar", "email": "ravi@buyer.example", "version": 1}
    assert (await client.post(f"{base}/sign/start", json=who)).status_code == 200
    code = _code(mailbox, "ravi@buyer.example")
    signed = await client.post(
        f"{base}/sign", json={**who, "signature": _png(), "agree": True, "code": code}
    )
    assert signed.status_code == 200, signed.text
    s = (await client.get(f"/v1/quotes/{quote_id}/signature", headers=owner.headers)).json()[
        "signed"
    ]
    assert s["originalPdfSha256"] == hashlib.sha256(pdf).hexdigest()
    assert s["originalCheck"]["ok"] and s["signedCheck"]["ok"]


async def test_codes_expire_lock_after_five_tries_and_are_hashed(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    _quote_id, token = await _sent_quote(client, mailbox, owner.headers, "otp-1")
    base = f"/v1/public/quotes/{token}"
    who = {"name": "Ravi Kumar", "email": "ravi@buyer.example", "version": 1}
    await client.post(f"{base}/sign/start", json=who)
    code = _code(mailbox, "ravi@buyer.example")
    async with admin_engine.connect() as db:
        stored = await db.scalar(text("SELECT code_hash FROM crm_quote_sign_otps"))
    assert stored and code not in stored
    sign = {**who, "signature": _png(), "agree": True}
    wrong = "000000" if code != "000000" else "111111"
    # Each link takes five answers an hour, so the lock is tested in the database.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE crm_quote_sign_otps SET attempts = 5"))
        await db.execute(text("UPDATE crm_quotes SET link_posts = 0"))
    locked = await client.post(f"{base}/sign", json={**sign, "code": code})
    assert locked.status_code == 429 and locked.json()["error"]["code"] == "code_locked"
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE crm_quote_sign_otps"
                " SET attempts = 0, expires_at = now() - interval '1 minute'"
            )
        )
        await db.execute(text("UPDATE crm_quotes SET link_posts = 0"))
    late = await client.post(f"{base}/sign", json={**sign, "code": code})
    assert late.status_code == 409 and late.json()["error"]["code"] == "code_expired"
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quote_sign_otps SET expires_at = now() + interval '5 minutes'")
        )
        await db.execute(text("UPDATE crm_quotes SET link_posts = 0"))
    bad = await client.post(f"{base}/sign", json={**sign, "code": wrong})
    assert bad.status_code == 422
    async with admin_engine.connect() as db:
        tries = await db.scalar(text("SELECT attempts FROM crm_quote_sign_otps"))
    assert tries == 1
    # Signatures are append-only evidence.
    ok = await client.post(f"{base}/sign", json={**sign, "code": code})
    assert ok.status_code == 200, ok.text
    with pytest.raises(Exception, match="append-only"):
        async with admin_engine.begin() as db:
            await db.execute(text("UPDATE crm_quote_signatures SET signer_name = 'Someone else'"))


async def test_price_books_and_signatures_stay_in_their_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "other@example.com")
    rack = await _product(client, first.headers, "Steel rack", "1000")
    book = await _book(
        client, first.headers, "Retail", [{"productId": rack, "unitPrice": "900"}], isDefault=True
    )
    quote_id, token = await _sent_quote(client, mailbox, first.headers, "iso-1")
    await client.post(
        f"/v1/public/quotes/{token}/sign/start",
        json={"name": "Ravi Kumar", "email": "ravi@buyer.example", "version": 1},
    )
    code = _code(mailbox, "ravi@buyer.example")
    signed = await client.post(
        f"/v1/public/quotes/{token}/sign",
        json={
            "name": "Ravi Kumar",
            "email": "ravi@buyer.example",
            "version": 1,
            "code": code,
            "signature": _png(),
            "agree": True,
        },
    )
    assert signed.status_code == 200, signed.text

    h2 = second.headers
    assert (await client.get("/v1/price-books", headers=h2)).json() == []
    assert (await client.get(f"/v1/price-books/{book}", headers=h2)).status_code == 404
    assert (
        await client.put(f"/v1/price-books/{book}", headers=h2, json={"name": "Mine"})
    ).status_code == 404
    # Their product cannot go into my book, nor their book onto my records.
    other = await client.post(
        "/v1/price-books",
        headers=h2,
        json={"name": "Retail", "entries": [{"productId": rack, "unitPrice": "1"}]},
    )
    assert other.status_code == 404
    mine = await _book(client, h2, "Own", [])
    deal_id, _ = await _deal(client, first.headers, "iso-2")
    assert (await _assign(client, first.headers, "deal", deal_id, mine)).status_code == 404
    assert (await _assign(client, h2, "deal", deal_id, mine)).status_code == 404
    assert (await client.get(f"/v1/quotes/{quote_id}/signature", headers=h2)).status_code == 404
    assert (await client.get(f"/v1/quotes/{quote_id}/signed-pdf", headers=h2)).status_code == 404
    assert (
        await client.get(f"/v1/quotes/{quote_id}/price?productId={rack}", headers=h2)
    ).status_code == 404
