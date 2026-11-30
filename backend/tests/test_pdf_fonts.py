"""Report and quotation PDFs print Hindi and the rupee sign as typed (Noto Sans with Noto Sans
Devanagari, core/pdf_fonts); without those fonts they fall back to the Latin-1 core fonts as
before ("Rs", other scripts replaced)."""

import io
from typing import Any

import httpx
import pytest
from pypdf import PdfReader

from janus_api.core import pdf_fonts
from tests.conftest import Mailbox
from tests.helpers import Account, signup

EXPORT = "/v1/crm/report-builder/export"
NAME = "मेहता गारमेंट्स"
fonts = pytest.mark.skipif(not pdf_fonts.unicode(), reason="the Noto PDF fonts are not installed")


def _text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


async def _deal_for_mehta(client: httpx.AsyncClient, owner: Account) -> str:
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "mehta"},
        json={"name": NAME, "phone": "9876543210", "company": NAME},
    )
    assert lead.status_code == 201, lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=owner.headers,
        json={"name": NAME, "amount": "45000.00", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    return str(deal.json()["id"])


async def _report_pdf(client: httpx.AsyncClient, owner: Account) -> bytes:
    body: dict[str, Any] = {
        "title": f"{NAME} का पाइपलाइन",
        "spec": {"source": "deals", "columns": ["name", "amount", "stage"]},
    }
    got = await client.post(f"{EXPORT}?format=pdf", headers=owner.headers, json=body)
    assert got.status_code == 200, got.text
    return got.content


async def _quote_pdf(client: httpx.AsyncClient, owner: Account, deal_id: str) -> bytes:
    item = await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=owner.headers,
        json={
            "description": f"{NAME}: कुर्ते, advance ₹45,000",
            "quantity": "1",
            "unitPrice": "45000.00",
            "gstRate": 5,
        },
    )
    assert item.status_code == 201, item.text
    quote = await client.post(
        f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
    )
    assert quote.status_code == 201, quote.text
    got = await client.get(f"/v1/quotes/{quote.json()['id']}/pdf", headers=owner.headers)
    assert got.status_code == 200 and got.content.startswith(b"%PDF"), got.text
    return got.content


@fonts
async def test_report_and_quote_pdfs_print_hindi_and_the_rupee_sign(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal_for_mehta(client, owner)

    report = _text(await _report_pdf(client, owner))
    assert NAME in report and "₹45,000" in report, report
    assert "?" not in report and "Rs" not in report

    quote = _text(await _quote_pdf(client, owner, deal_id))
    assert NAME in quote and "₹45,000" in quote, quote
    assert "Total (₹)" in quote
    assert "?" not in quote and "Rs." not in quote


async def test_without_the_fonts_pdfs_keep_the_latin_core_fonts(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_fonts, "unicode", lambda: False)
    owner = await signup(client, mailbox)
    deal_id = await _deal_for_mehta(client, owner)

    report = _text(await _report_pdf(client, owner))
    assert "Rs 45,000" in report and NAME not in report and "?" in report

    quote = _text(await _quote_pdf(client, owner, deal_id))
    assert "Total (Rs.)" in quote and "Rs.45,000" in quote and NAME not in quote


def test_the_fonts_ship_in_the_package_with_their_licences() -> None:
    names = {path.name for path in pdf_fonts.FONTS.iterdir()}
    if not pdf_fonts.unicode():
        pytest.skip("the Noto PDF fonts are not installed")
    assert {"OFL-NotoSans.txt", "OFL-NotoSansDevanagari.txt"} <= names
