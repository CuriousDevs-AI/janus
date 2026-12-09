from datetime import timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.auth.two_step import code_at, current_step
from janus_api.core.security import now
from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, signup


async def _code(admin_engine: AsyncEngine, secret: str) -> str:
    """The current code, after forgetting the last step used, so a test can sign in again."""
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE users SET totp_last_step = NULL"))
    return code_at(secret, current_step())


async def _switch_on(client: httpx.AsyncClient, account: Account) -> tuple[str, list[str]]:
    setup = await client.post(
        "/v1/me/two-step/setup", headers=account.headers, json={"password": PASSWORD}
    )
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauthUri"].startswith("otpauth://totp/Janus%3A")
    wrong = await client.post(
        "/v1/me/two-step/confirm", headers=account.headers, json={"code": "000000"}
    )
    assert wrong.status_code == 400
    done = await client.post(
        "/v1/me/two-step/confirm",
        headers=account.headers,
        json={"code": code_at(secret, current_step())},
    )
    assert done.status_code == 200, done.text
    codes = done.json()["codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    return secret, codes


async def _password_step(client: httpx.AsyncClient, address: str) -> str:
    response = await client.post("/v1/auth/login", json={"email": address, "password": PASSWORD})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["two_step_required"] is True and "access_token" not in body
    return body["challenge"]


async def test_enrol_sign_in_with_code_and_recovery_code(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    secret, codes = await _switch_on(client, owner)
    async with admin_engine.connect() as db:
        stored = await db.scalar(text("SELECT totp_secret FROM users"))
        hashes = await db.scalar(text("SELECT recovery_codes FROM users"))
    assert secret not in stored  # encrypted at rest
    assert codes[0].replace("-", "") not in hashes  # only hashes are kept
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    assert me["twoStep"] == {"enabled": True, "required": False}

    challenge = await _password_step(client, owner.email)
    bad = await client.post("/v1/auth/two-step", json={"challenge": challenge, "code": "123456"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "invalid_code"
    good = await client.post(
        "/v1/auth/two-step",
        json={"challenge": challenge, "code": code_at(secret, current_step() + 1)},
    )
    assert good.status_code == 200, good.text
    headers = {"Authorization": f"Bearer {good.json()['access_token']}"}
    assert (await client.get("/v1/me", headers=headers)).status_code == 200
    # The same code cannot be used twice.
    again = await client.post(
        "/v1/auth/two-step",
        json={"challenge": challenge, "code": code_at(secret, current_step() + 1)},
    )
    assert again.status_code == 401

    # A recovery code works once.
    challenge = await _password_step(client, owner.email)
    used = await client.post(
        "/v1/auth/two-step", json={"challenge": challenge, "code": codes[0].lower()}
    )
    assert used.status_code == 200, used.text
    twice = await client.post("/v1/auth/two-step", json={"challenge": challenge, "code": codes[0]})
    assert twice.status_code == 401
    status = (await client.get("/v1/me/two-step", headers=headers)).json()
    assert status["enabled"] and status["recoveryCodesLeft"] == 9

    # New codes replace the old.
    fresh = await client.post(
        "/v1/me/two-step/recovery-codes",
        headers=headers,
        json={"password": PASSWORD, "code": await _code(admin_engine, secret)},
    )
    assert fresh.status_code == 200, fresh.text
    challenge = await _password_step(client, owner.email)
    old = await client.post("/v1/auth/two-step", json={"challenge": challenge, "code": codes[1]})
    assert old.status_code == 401

    # Switching it off needs the password and a code; then sign-in is one step again.
    off = await client.post(
        "/v1/me/two-step/disable",
        headers=headers,
        json={"password": PASSWORD, "code": await _code(admin_engine, secret)},
    )
    assert off.status_code == 200, off.text
    plain = await client.post("/v1/auth/login", json={"email": owner.email, "password": PASSWORD})
    assert "access_token" in plain.json()
    async with admin_engine.connect() as db:
        actions = set((await db.scalars(text("SELECT action FROM audit_log"))).all())
    assert {
        "auth.two_step_enabled",
        "auth.two_step_failed",
        "auth.recovery_code_used",
        "auth.recovery_codes_regenerated",
        "auth.two_step_disabled",
    } <= actions


async def test_wrong_codes_lock_the_account_and_challenge_expires(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    secret, _ = await _switch_on(client, owner)
    challenge = await _password_step(client, owner.email)
    for _ in range(5):
        response = await client.post(
            "/v1/auth/two-step", json={"challenge": challenge, "code": "111111"}
        )
        assert response.status_code == 401
    locked = await client.post(
        "/v1/auth/two-step",
        json={"challenge": challenge, "code": await _code(admin_engine, secret)},
    )
    assert locked.status_code == 429
    # The password step is locked too, by the same count, and says so.
    blocked = await client.post("/v1/auth/login", json={"email": owner.email, "password": PASSWORD})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "too_many_attempts"
    assert (
        await client.post("/v1/auth/two-step", json={"challenge": "x" * 40, "code": "123456"})
    ).status_code == 401


async def test_owner_requires_two_step_for_everyone(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", role="admin")
    )
    # Only the Owner may require it, and only once they use it themselves.
    assert (
        await client.patch("/v1/security/policy", headers=admin, json={"requireTwoStep": True})
    ).status_code == 403
    first = await client.patch(
        "/v1/security/policy", headers=owner.headers, json={"requireTwoStep": True}
    )
    assert first.status_code == 409
    await _switch_on(client, owner)
    policy = await client.patch(
        "/v1/security/policy", headers=owner.headers, json={"requireTwoStep": True}
    )
    assert policy.status_code == 200, policy.text
    assert policy.json()["requireTwoStep"] is True
    assert policy.json()["withoutTwoStepCount"] == 1
    assert policy.json()["withoutTwoStep"][0]["email"] == "admin@example.com"

    # The admin without it may read who they are and set it up, nothing else.
    me = (await client.get("/v1/me", headers=admin)).json()
    assert me["twoStep"] == {"enabled": False, "required": True}
    blocked = await client.get("/v1/members", headers=admin)
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "two_step_required"
    setup = await client.post("/v1/me/two-step/setup", headers=admin, json={"password": PASSWORD})
    secret = setup.json()["secret"]
    await client.post(
        "/v1/me/two-step/confirm", headers=admin, json={"code": code_at(secret, current_step())}
    )
    assert (await client.get("/v1/members", headers=admin)).status_code == 200
    # While the company requires it, it cannot be switched off.
    off = await client.post(
        "/v1/me/two-step/disable",
        headers=admin,
        json={"password": PASSWORD, "code": await _code(admin_engine, secret)},
    )
    assert off.status_code == 409


async def test_admin_sees_and_ends_members_sessions(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    # An agent cannot see anyone's sessions.
    assert (await client.get("/v1/security/sessions", headers=agent)).status_code == 403
    page = await client.get("/v1/security/sessions", headers=owner.headers)
    assert page.status_code == 200, page.text
    rows = page.json()["items"]
    theirs = [row for row in rows if row["email"] == "agent@example.com"]
    assert len(theirs) == 1 and not theirs[0]["current"]
    assert any(row["current"] for row in rows)
    small = await client.get("/v1/security/sessions?limit=1", headers=owner.headers)
    assert len(small.json()["items"]) == 1 and small.json()["nextBefore"]

    ended = await client.delete(f"/v1/security/sessions/{theirs[0]['id']}", headers=owner.headers)
    assert ended.status_code == 200, ended.text
    assert (await client.get("/v1/me", headers=agent)).status_code == 401

    again = await accept_new(client, await invite(client, mailbox, owner, "two@example.com"))
    two_id = (await client.get("/v1/me", headers=again)).json()["user"]["id"]
    out = await client.post(f"/v1/security/members/{two_id}/sign-out", headers=owner.headers)
    assert out.status_code == 200, out.text
    assert (await client.get("/v1/me", headers=again)).status_code == 401
    async with admin_engine.connect() as db:
        actions = set((await db.scalars(text("SELECT action FROM audit_log"))).all())
    assert {"auth.member_session_ended", "auth.member_signed_out"} <= actions


async def test_idle_sessions_are_signed_out(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    wrong = await client.patch(
        "/v1/security/policy", headers=owner.headers, json={"idleTimeoutMinutes": 7}
    )
    assert wrong.status_code == 422
    policy = await client.patch(
        "/v1/security/policy", headers=owner.headers, json={"idleTimeoutMinutes": 30}
    )
    assert policy.status_code == 200 and policy.json()["idleTimeoutMinutes"] == 30
    assert (await client.get("/v1/me", headers=owner.headers)).status_code == 200
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE sessions SET last_used_at = :at"), {"at": now() - timedelta(minutes=31)}
        )
    idle = await client.get("/v1/me", headers=owner.headers)
    assert idle.status_code == 401 and idle.json()["error"]["code"] == "session_idle"
    assert (
        await client.post("/v1/auth/refresh", json={"refresh_token": owner.refresh})
    ).status_code == 401
    # Back to no idle limit.
    fresh = await client.post("/v1/auth/login", json={"email": owner.email, "password": PASSWORD})
    headers = {"Authorization": f"Bearer {fresh.json()['access_token']}"}
    reset = await client.patch(
        "/v1/security/policy", headers=headers, json={"idleTimeoutMinutes": None}
    )
    assert reset.json()["idleTimeoutMinutes"] is None
