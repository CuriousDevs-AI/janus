"""The deploy endpoints: /health/migrate exists only with a deploy token, /health/db says only
whether the database answers unless the caller holds that token."""

import subprocess
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from janus_api import main
from janus_api.core.config import get_settings

TOKEN = "deploy-token-for-tests-0123456789"


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="upgraded", stderr="")

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    return calls


def token(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(get_settings(), "migrate_token", SecretStr(value))


async def test_migrate_is_absent_without_a_configured_token(
    client: httpx.AsyncClient, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    token(monkeypatch, "")
    unknown = await client.post("/health/no-such-endpoint")
    for headers in ({}, {"X-Janus-Deploy-Token": TOKEN}, {"X-Janus-Deploy-Token": ""}):
        response = await client.post("/health/migrate", headers=headers)
        assert response.status_code == 404
        assert response.json() == unknown.json()
    assert ran == []


async def test_migrate_refuses_a_missing_or_wrong_token(
    client: httpx.AsyncClient, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    token(monkeypatch, TOKEN)
    assert (await client.post("/health/migrate")).status_code == 403
    for wrong in ("", "nope", TOKEN[:-1], TOKEN + "x"):
        response = await client.post("/health/migrate", headers={"X-Janus-Deploy-Token": wrong})
        assert response.status_code == 403
    assert ran == []


async def test_migrate_runs_alembic_with_the_right_token(
    client: httpx.AsyncClient, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    token(monkeypatch, TOKEN)
    response = await client.post("/health/migrate", headers={"X-Janus-Deploy-Token": TOKEN})
    assert response.status_code == 200
    assert response.json() == {"exit_code": "0", "stdout": "upgraded", "stderr": ""}
    assert len(ran) == 1 and ran[0][-2:] == ["upgrade", "head"]


async def test_db_health_is_only_ok_for_anonymous_callers(
    client: httpx.AsyncClient, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    for configured, headers in (
        ("", {}),
        ("", {"X-Janus-Deploy-Token": TOKEN}),
        (TOKEN, {}),
        (TOKEN, {"X-Janus-Deploy-Token": "nope"}),
    ):
        token(monkeypatch, configured)
        response = await client.get("/health/db", headers=headers)
        assert response.status_code == 200
        assert response.json() == {"ok": True}
    assert ran == []


async def test_db_health_lists_tables_for_the_deploy_token(
    client: httpx.AsyncClient, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    token(monkeypatch, TOKEN)
    response = await client.get("/health/db", headers={"X-Janus-Deploy-Token": TOKEN})
    body = response.json()
    assert response.status_code == 200 and body["ok"] is True
    assert "tenants" in body["tables"].split(",") and body["table_count"] > 0
    # The tables are there, so nothing was migrated.
    assert "auto_migrate" not in body and ran == []
