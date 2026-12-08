"""The audit log: filters in SQL, a server cursor, details in words, CSV and how long it is kept."""

import ast
import csv
import io
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.audit.events import QUIET, _area
from janus_api.audit.words import WORDS
from janus_api.state.router import STORE_ACTIONS
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _add(
    engine: AsyncEngine,
    tenant_id: int,
    action: str,
    *,
    user_id: int | None = None,
    at: datetime | None = None,
    count: int = 1,
    details: str = "{}",
) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO audit_log (tenant_id, user_id, action, ip, details, created_at) "
                "SELECT :tenant, CAST(:user AS bigint), :action, '10.0.0.1',"
                " CAST(:details AS jsonb), :at "
                "FROM generate_series(1, :count)"
            ),
            {
                "tenant": tenant_id,
                "user": user_id,
                "action": action,
                "details": details,
                "at": at or datetime.now(UTC),
                "count": count,
            },
        )


async def test_area_filter_finds_old_events_behind_many_newer_ones(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    old = datetime.now(UTC) - timedelta(days=30)
    await _add(
        admin_engine,
        owner.tenant_id,
        "business.workspace_deactivated",
        user_id=owner.user_id,
        at=old,
        details='{"workspace_id": 7, "type": "hr_people", "secret_token": "x"}',
    )
    # Far more than five pages of sales events since.
    await _add(admin_engine, owner.tenant_id, "deal.updated", user_id=owner.user_id, count=400)
    page = await client.get("/v1/audit/events?area=settings&limit=5", headers=owner.headers)
    assert page.status_code == 200, page.text
    found = [
        row for row in page.json()["events"] if row["action"] == "business.workspace_deactivated"
    ]
    assert len(found) == 1
    assert found[0]["what"] == "Switched off a workspace"
    assert found[0]["area"] == "settings"
    details = {item["label"]: item["value"] for item in found[0]["details"]}
    assert details["Workspace"] == "HR & People"
    assert not any("secret" in label.lower() for label in details)

    # Each module has its own area; none of these is "other".
    for action, area in (
        ("operations.goods_received", "operations"),
        ("it.change_requested", "it"),
        ("project.created", "projects"),
        ("hr.record_saved", "hr"),
        ("business.automation_created", "workflows"),
        ("business.audit_retention_set", "settings"),
    ):
        await _add(admin_engine, owner.tenant_id, action, user_id=owner.user_id)
        rows = (await client.get(f"/v1/audit/events?area={area}", headers=owner.headers)).json()
        assert action in [row["action"] for row in rows["events"]], (action, area)
    workflows = (await client.get("/v1/audit/events?area=workflows", headers=owner.headers)).json()
    assert all(row["action"].startswith("business.automation") for row in workflows["events"])
    settings = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()
    assert not any(row["action"].startswith("business.automation") for row in settings["events"])


async def test_cursor_person_and_date_filters(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    me = (await client.get("/v1/me", headers=admin)).json()
    admin_id = int(me["user"]["id"])
    await _add(admin_engine, owner.tenant_id, "deal.created", user_id=admin_id, count=7)

    # Pages follow the server's cursor, and the last page says there is no more.
    seen: list[str] = []
    cursor = ""
    while True:
        page = (
            await client.get(
                f"/v1/audit/events?person={admin_id}&limit=3{cursor}", headers=owner.headers
            )
        ).json()
        seen += [row["id"] for row in page["events"]]
        assert all(row["whoId"] == str(admin_id) for row in page["events"])
        if page["next"] is None:
            break
        cursor = f"&before={page['next']}"
    assert len(seen) == len(set(seen))
    assert len(seen) >= 7

    # Dates are whole India days, inclusive.
    long_ago = datetime(2025, 1, 10, 20, 0, tzinfo=UTC)  # 11 January in India
    await _add(admin_engine, owner.tenant_id, "deal.won", user_id=admin_id, at=long_ago)
    day = (
        await client.get("/v1/audit/events?from=2025-01-11&to=2025-01-11", headers=owner.headers)
    ).json()
    assert [row["action"] for row in day["events"]] == ["deal.won"]
    before = (
        await client.get("/v1/audit/events?from=2025-01-09&to=2025-01-10", headers=owner.headers)
    ).json()
    assert before["events"] == []
    backwards = await client.get(
        "/v1/audit/events?from=2025-02-01&to=2025-01-01", headers=owner.headers
    )
    assert backwards.status_code == 422


async def test_csv_export_is_filtered_and_audited(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _add(
        admin_engine,
        owner.tenant_id,
        "organization.profile_updated",
        user_id=owner.user_id,
        details='{"fields": "legalName,businessHours"}',
    )
    await _add(admin_engine, owner.tenant_id, "deal.created", user_id=owner.user_id)
    exported = await client.get("/v1/audit/export?area=settings", headers=owner.headers)
    assert exported.status_code == 200, exported.text
    body = exported.json()
    assert body["filename"].startswith("janus-audit-log-") and body["filename"].endswith(".csv")
    rows = list(csv.DictReader(io.StringIO(body["csv"])))
    assert [row["What"] for row in rows] == ["Updated the company profile"]
    assert rows[0]["Details"] == "What changed: legal name, business hours"
    assert rows[0]["Email"] == "owner@example.com"
    assert body["truncated"] is False
    trail = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()
    assert "business.audit_exported" in [row["action"] for row in trail["events"]]


async def test_only_the_owner_sets_retention_and_older_events_go(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    now = datetime.now(UTC)
    await _add(admin_engine, owner.tenant_id, "deal.created", at=now - timedelta(days=800))
    await _add(admin_engine, owner.tenant_id, "deal.updated", at=now - timedelta(days=500))
    await _add(admin_engine, owner.tenant_id, "deal.won", at=now - timedelta(days=100))

    shown = await client.get("/v1/audit/settings", headers=admin)
    assert shown.json() == {"retentionYears": 7, "canChange": False}
    refused = await client.put("/v1/audit/settings", headers=admin, json={"retentionYears": 1})
    assert refused.status_code == 403
    wrong = await client.put(
        "/v1/audit/settings", headers=owner.headers, json={"retentionYears": 3}
    )
    assert wrong.status_code == 422

    two = await client.put("/v1/audit/settings", headers=owner.headers, json={"retentionYears": 2})
    assert two.status_code == 200, two.text
    assert two.json()["removed"] == 1
    one = await client.put("/v1/audit/settings", headers=owner.headers, json={"retentionYears": 1})
    assert one.json()["removed"] == 1
    async with admin_engine.connect() as connection:
        left = (
            await connection.execute(
                text(
                    "SELECT action FROM audit_log"
                    " WHERE tenant_id = :tenant AND action LIKE 'deal.%'"
                ),
                {"tenant": owner.tenant_id},
            )
        ).scalars()
        assert list(left) == ["deal.won"]
    assert (await client.get("/v1/audit/settings", headers=owner.headers)).json()[
        "retentionYears"
    ] == 1
    trail = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()
    change = next(r for r in trail["events"] if r["action"] == "business.audit_retention_set")
    assert change["what"] == "Changed how long the audit log is kept"

    # The app itself still cannot delete from the trail.
    async with admin_engine.connect() as connection:
        allowed = await connection.scalar(
            text("SELECT has_table_privilege('janus_app', 'audit_log', 'DELETE')")
        )
    assert allowed is False


async def test_workspace_state_saves_are_audited_once_per_stretch(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    version = 0
    for _ in range(3):
        saved = await client.put(
            "/v1/workspace-state/janus.it.v1",
            headers=owner.headers,
            json={"data": {"assets": []}, "expected_version": version},
        )
        assert saved.status_code == 200, saved.text
        version = saved.json()["version"]
    trail = (await client.get("/v1/audit/events?area=it", headers=owner.headers)).json()
    saves = [row for row in trail["events"] if row["action"] == "it.records_saved"]
    assert len(saves) == 1
    assert {"label": "Records", "value": "IT"} in saves[0]["details"]


async def test_sign_on_privacy_and_removed_access_read_as_sentences(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    for action, details in (
        ("organization.sso_updated", '{"provider": "google"}'),
        ("organization.sso_updated", '{"provider": "none"}'),
        ("privacy.settings_updated", '{"fields": "public_enabled"}'),
        ("privacy.request_updated", '{"changes": "linked to Kavya Rao", "request_id": 1}'),
        ("privacy.export_downloaded", '{"contact_id": 82, "request_id": 1}'),
    ):
        await _add(admin_engine, owner.tenant_id, action, user_id=owner.user_id, details=details)
    rows = (await client.get("/v1/audit/events", headers=owner.headers)).json()["events"]
    said = [row["what"] for row in rows if row["action"].split(".")[0] != "auth"]
    assert said[:5] == [
        "Downloaded the data export for privacy request DPR-00001",
        "Changed privacy request DPR-00001: linked to Kavya Rao",
        "Changed the privacy settings",
        "Switched off single sign-on",
        "Set single sign-on to Google",
    ]
    privacy = (await client.get("/v1/audit/events?area=privacy", headers=owner.headers)).json()
    assert {row["area"] for row in privacy["events"]} == {"privacy"}
    assert len(privacy["events"]) == 3

    # Taking the extra access away reads as removing it.
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    rohan = next(item["id"] for item in members if item["email"] == "rohan@example.com")
    for permissions in (["stock:adjust"], []):
        given = await client.put(
            f"/v1/members/{rohan}/workspace-access",
            headers=owner.headers,
            json={"permissions": permissions},
        )
        assert given.status_code == 200, given.text
    people = (await client.get("/v1/audit/events?area=people", headers=owner.headers)).json()
    assert [row["what"] for row in people["events"][:2]] == [
        "Removed Member's extra access",
        "Gave Member access to Stock",
    ]


# Actions whose name is built at run time, so the scan below cannot read them from the call.
BUILT_ACTIONS = [
    *(f"knowledge.source_{step}" for step in ("added", "changed", "reindexed", "replaced")),
    *(f"knowledge.source_{step}" for step in ("approved", "deleted")),
    *(f"crm.sequence.{step}" for step in ("activated", "paused", "resumed", "archived")),
    *(f"activity.bulk_{step}" for step in ("complete", "reassign", "reschedule", "delete")),
    *(f"finance.budget_{kind}" for kind in ("allocation", "draw", "release")),
    *(f"plugin.meta_{purpose}_connected" for purpose in ("leads", "messenger", "instagram")),
    *("quote.approved", "quote.approval_rejected"),
    *(
        f"company.{kind}_{end}"
        for kind in ("restore_new", "restore_replace", "sandbox_copy", "sandbox_reset")
        for end in ("done", "failed")
    ),
    "company.sandbox_delete_done",
    "company.sandbox_delete_failed",
    *STORE_ACTIONS.values(),
]


def _recorded_actions() -> set[str]:
    """Every action name written as text in a call that records to the trail."""
    shaped = re.compile(r"^[a-z_]+(\.[a-z_]+)+$")

    def texts(node: ast.expr) -> list[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.IfExp):
            return texts(node.body) + texts(node.orelse)
        return []

    found: set[str] = set()
    for path in (Path(__file__).parent.parent / "janus_api").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            name = name or (node.func.id if isinstance(node.func, ast.Name) else "")
            if name in ("record", "record_coalesced", "_audit"):
                found |= {t for arg in node.args for t in texts(arg) if shaped.match(t)}
    return found


def test_every_recorded_action_reads_as_words_under_its_area() -> None:
    actions = (_recorded_actions() | set(BUILT_ACTIONS)) - set(QUIET)
    assert len(actions) > 400
    assert sorted(a for a in actions if a not in WORDS) == []
    assert sorted(a for a in actions if _area(a) == "other") == []
