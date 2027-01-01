"""Receipts and documents people upload in HR, and the requests other screens save there."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite
from tests.test_hr_records import _company, _save

PDF = b"%PDF-1.4 receipt"


async def _upload(client, headers, kind, key, subject, data=PDF, name="receipt.pdf"):
    return await client.post(
        f"/v1/hr/files/{kind}/{key}",
        headers=headers,
        data={"subject": subject},
        files={"file": (name, data, "application/pdf")},
    )


async def _open(client: httpx.AsyncClient, headers, key: str) -> int:
    return (await client.get(f"/v1/hr/files/{key}", headers=headers)).status_code


async def test_a_receipt_reaches_the_approver_and_nobody_else(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, meera = await _company(client, mailbox)
    sent = await _upload(client, asha, "expense", "exp-1", "emp-003")
    assert sent.status_code == 201, sent.text
    key = sent.json()["key"]
    # Before the claim is saved only the person and HR have it.
    assert await _open(client, ravi, key) == 404
    claim = {
        "id": "exp-1",
        "employeeId": "emp-003",
        "amount": 1200,
        "submittedAt": "2026-10-30",
        "status": "manager_review",
    }
    assert (await _save(client, asha, "expense", "exp-1", claim)).status_code == 200
    for headers in (asha, ravi, owner.headers):
        assert await _open(client, headers, key) == 200
    assert await _open(client, meera, key) == 404
    got = await client.get(f"/v1/hr/files/{key}", headers=ravi)
    assert got.content == PDF and got.headers["content-type"] == "application/pdf"

    assert (await _upload(client, meera, "expense", "exp-1", "emp-004")).status_code == 403
    assert (await _upload(client, asha, "expense", "exp-2", "emp-004")).status_code == 403
    script = await _upload(client, asha, "expense", "exp-2", "emp-003", b"<html>", "r.pdf")
    assert script.status_code == 422
    big = await _upload(client, asha, "expense", "exp-2", "emp-003", PDF + b"0" * 5_300_000)
    assert big.status_code == 413
    approved = {**claim, "status": "approved"}
    assert (await _save(client, ravi, "expense", "exp-1", approved, 1)).status_code == 200
    assert (await _upload(client, asha, "expense", "exp-1", "emp-003")).status_code == 409


async def test_a_persons_own_document_and_what_their_manager_may_open(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    keys = {}
    for key, category in (("doc-1", "Identity & verification"), ("doc-2", "Tax & statutory")):
        keys[key] = (await _upload(client, asha, "document", key, "emp-003")).json()["key"]
        document = {
            "id": key,
            "employeeId": "emp-003",
            "name": "Mine",
            "category": category,
            "status": "current",
            "signatureStatus": "draft",
            "visibility": "employee_manager",
        }
        assert (await _save(client, asha, "document", key, document)).status_code == 200
        extra = {"id": key, "value": {"fileKey": f"srv:{keys[key]}", "versions": []}}
        saved = await _save(client, asha, "document_extra", key, extra)
        assert saved.status_code == 200, saved.text
    assert await _open(client, ravi, keys["doc-1"]) == 200
    assert await _open(client, ravi, keys["doc-2"]) == 404
    signed = {**document, "id": "doc-3", "signatureStatus": "signed"}
    assert (await _save(client, asha, "document", "doc-3", signed)).status_code == 422
    gone = await client.delete("/v1/hr/records/document/doc-1", headers=owner.headers)
    assert gone.is_success, gone.text
    assert await _open(client, owner.headers, keys["doc-1"]) == 404


async def test_loans_equipment_and_training_are_kept_for_the_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    loan = {
        "id": "loan-1",
        "employeeId": "emp-003",
        "amount": 9000,
        "status": "pending",
        "approvedBy": None,
        "totalRepaid": 0,
    }
    given = {**loan, "status": "disbursed"}
    assert (await _save(client, asha, "loan", "loan-1", given)).status_code == 422
    assert (await _save(client, asha, "loan", "loan-1", loan)).status_code == 200
    assert (await _save(client, asha, "loan", "loan-1", given, 1)).status_code == 403
    assert (await _save(client, ravi, "loan", "loan-1", given, 1)).status_code == 403
    assert (await _save(client, owner.headers, "loan", "loan-1", given, 1)).status_code == 200

    wanted = {
        "id": "ar-1",
        "employeeId": "emp-003",
        "employeeName": "Asha",
        "category": "laptop",
        "reason": "Mine is broken",
        "urgency": "urgent",
        "status": "requested",
        "approvedBy": None,
        "requestedAt": "2026-10-30",
    }
    assert (await _save(client, asha, "asset_request", "ar-1", wanted)).status_code == 200
    made = await client.post(
        "/v1/roles", headers=owner.headers, json={"name": "IT desk", "permissions": ["it:manage"]}
    )
    assert made.status_code == 201, made.text
    it = await accept_new(
        client, await invite(client, mailbox, owner, "it@example.com", role="IT desk")
    )
    queue = "/v1/hr/asset-requests"
    assert (await client.get(queue, headers=it)).json() == []
    issued = {**wanted, "status": "issued"}
    assert (await _save(client, ravi, "asset_request", "ar-1", issued, 1)).status_code == 403
    yes = {**wanted, "status": "manager_approved", "approvedBy": "emp-002"}
    assert (await _save(client, ravi, "asset_request", "ar-1", yes, 1)).status_code == 200
    (waiting,) = (await client.get(queue, headers=it)).json()
    assert waiting["category"] == "laptop"
    assert (await client.get(queue, headers=asha)).status_code == 403
    done = await client.post(f"{queue}/ar-1", headers=it, json={"status": "issued"})
    assert done.status_code == 200, done.text
    again = await client.post(f"{queue}/ar-1", headers=it, json={"status": "issued"})
    assert again.status_code == 409
    assert (await client.get("/v1/hr/my-assets", headers=asha)).json() == []

    course = {"id": "tr-1", "employeeId": "emp-003", "programId": "p-1", "status": "assigned"}
    assert (await _save(client, asha, "training", "tr-1", course)).status_code == 403
    assert (await _save(client, owner.headers, "training", "tr-1", course)).status_code == 200
    finished = {**course, "status": "completed", "programId": "p-2"}
    kept = await _save(client, asha, "training", "tr-1", finished, 1)
    assert kept.json()["data"]["status"] == "completed"
    assert kept.json()["data"]["programId"] == "p-1"
