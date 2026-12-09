import asyncio
import os
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from janus_api.core.security import digest, now
from tests.conftest import Mailbox
from tests.helpers import NEW_PASSWORD, PASSWORD, login, signup


async def test_signup_verify_refresh_logout(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox, verify=False)
    token = mailbox.token(account.email, "verify-email")
    async with admin_engine.connect() as db:
        row = (await db.execute(text("SELECT password_hash FROM users"))).one()
        assert row.password_hash.startswith("$argon2id$")
        assert await db.scalar(text("SELECT token_hash FROM email_verifications")) == digest(token)
        assert await db.scalar(text("SELECT refresh_hash FROM sessions")) == digest(account.refresh)
    me = (await client.get("/v1/me", headers=account.headers)).json()
    assert me["role"] == "owner" and "sources:manage" in me["permissions"]
    assert me["user"]["email_verified_at"] is None
    assert (
        await client.post(
            "/v1/invitations",
            headers=account.headers,
            json={"email": "member@example.com", "role": "agent"},
        )
    ).status_code == 403
    assert (await client.post("/v1/auth/verify-email", json={"token": token})).status_code == 200
    assert (await client.post("/v1/auth/verify-email", json={"token": token})).status_code == 400
    pair = await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
    assert pair.status_code == 200, pair.text
    assert pair.json()["refresh_token"] != account.refresh
    assert (
        await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
    ).status_code == 401
    headers = {"Authorization": f"Bearer {pair.json()['access_token']}"}
    assert (await client.post("/v1/auth/logout", headers=headers)).status_code == 200
    assert (await client.get("/v1/me", headers=headers)).status_code == 401
    assert (
        await client.post("/v1/auth/refresh", json={"refresh_token": pair.json()["refresh_token"]})
    ).status_code == 401
    async with admin_engine.connect() as db:
        actions = set((await db.scalars(text("SELECT action FROM audit_log"))).all())
        assert {
            "auth.signup",
            "auth.email_verified",
            "auth.login",
            "auth.refresh",
            "auth.logout",
        } <= actions


async def test_concurrent_refresh_only_one_wins(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    account = await signup(client, mailbox)
    results = await asyncio.gather(
        *[
            client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
            for _ in range(2)
        ]
    )
    assert sorted(r.status_code for r in results) == [200, 401]


async def test_a_rotated_refresh_token_presented_again_ends_the_session(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    first = await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
    assert first.status_code == 200, first.text
    # Straight after a rotation the old token is refused but ends nothing: the other of two
    # refreshes a browser sent at once.
    raced = await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
    assert raced.status_code == 401
    second = await client.post(
        "/v1/auth/refresh", json={"refresh_token": first.json()["refresh_token"]}
    )
    assert second.status_code == 200, second.text
    # Later, a copy of the first token is used: the session ends for both holders.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE session_retired_refreshes SET retired_at = :at"),
            {"at": now() - timedelta(minutes=5)},
        )
    replayed = await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
    assert replayed.status_code == 401
    latest = second.json()
    assert (
        await client.post("/v1/auth/refresh", json={"refresh_token": latest["refresh_token"]})
    ).status_code == 401
    me = await client.get("/v1/me", headers={"Authorization": f"Bearer {latest['access_token']}"})
    assert me.status_code == 401
    async with admin_engine.connect() as db:
        actions = (await db.scalars(text("SELECT action FROM audit_log"))).all()
    assert actions.count("auth.refresh_reused") == 1


async def test_the_worker_prunes_retired_refresh_tokens_that_can_no_longer_be_used(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from janus_api.auth.prune import prune_retired_refreshes

    async def rotate(token: str) -> dict[str, str]:
        response = await client.post("/v1/auth/refresh", json={"refresh_token": token})
        assert response.status_code == 200, response.text
        tokens: dict[str, str] = response.json()
        return tokens

    kept = await signup(client, mailbox)
    first = await rotate(kept.refresh)
    latest = await rotate(first["refresh_token"])
    ended = await signup(client, mailbox, "ended@example.com")
    ended_tokens = await rotate(ended.refresh)
    out = await client.post(
        "/v1/auth/logout", headers={"Authorization": f"Bearer {ended_tokens['access_token']}"}
    )
    assert out.status_code == 200, out.text
    expired = await signup(client, mailbox, "expired@example.com")
    await rotate(expired.refresh)
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE sessions SET expires_at = now() - interval '1 minute' WHERE user_id ="
                " (SELECT id FROM users WHERE email = 'expired@example.com')"
            )
        )
        # The first token of the kept session was retired longer ago than a session lasts.
        await db.execute(
            text("UPDATE session_retired_refreshes SET retired_at = :at WHERE refresh_hash = :h"),
            {"at": now() - timedelta(days=31), "h": digest(kept.refresh)},
        )
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db, db.begin():
            # A batch at a time.
            assert await db.scalar(text("SELECT public.prune_retired_refreshes(1)")) == 1
        assert await prune_retired_refreshes(factory) == 2
        assert await prune_retired_refreshes(factory) == 0
    finally:
        await engine.dispose()
    async with admin_engine.connect() as db:
        left = (await db.scalars(text("SELECT refresh_hash FROM session_retired_refreshes"))).all()
    assert left == [digest(first["refresh_token"])]
    # A token retired inside the session's life still ends the session when it comes back.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE session_retired_refreshes SET retired_at = :at"),
            {"at": now() - timedelta(minutes=5)},
        )
    replayed = await client.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replayed.status_code == 401
    after = await client.post("/v1/auth/refresh", json={"refresh_token": latest["refresh_token"]})
    assert after.status_code == 401


async def test_signed_in_requests_never_wait_on_the_person_or_session_row(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE sessions SET last_used_at = :at"), {"at": now() - timedelta(minutes=5)}
        )
    # Another request holds both rows (a profile save, a busy request of the same session): a
    # signed-in request still answers at once, and leaves the last-used time to that one.
    async with admin_engine.begin() as db:
        await db.execute(
            text("SELECT 1 FROM users WHERE email = :e FOR UPDATE"), {"e": account.email}
        )
        await db.execute(text("SELECT 1 FROM sessions FOR UPDATE"))
        me = await asyncio.wait_for(client.get("/v1/me", headers=account.headers), 5)
        assert me.status_code == 200
    async with admin_engine.connect() as db:
        stale = await db.scalar(text("SELECT max(last_used_at) FROM sessions"))
    assert stale < now() - timedelta(minutes=4)
    assert (await client.get("/v1/me", headers=account.headers)).status_code == 200
    async with admin_engine.connect() as db:
        used = await db.scalar(text("SELECT max(last_used_at) FROM sessions"))
    assert used > now() - timedelta(minutes=1)


async def test_session_revocation(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    first = await signup(client, mailbox)
    second = await login(client, first.email)
    listed = (await client.get("/v1/auth/sessions", headers=first.headers)).json()
    assert listed["total"] == 2 and len(listed["items"]) == 2 and listed["items"][0]["current"]
    other = next(s for s in listed["items"] if not s["current"])
    assert other["device"] == "Janus tests" and other["ip"] == "127.0.0.1"
    assert (
        await client.delete(f"/v1/auth/sessions/{other['id']}", headers=first.headers)
    ).status_code == 200
    assert (await client.get("/v1/me", headers=second.headers)).status_code == 401
    third = await login(client, first.email)
    assert (await client.post("/v1/auth/logout-all", headers=first.headers)).status_code == 200
    for account in [first, third]:
        assert (await client.get("/v1/me", headers=account.headers)).status_code == 401


async def test_sign_out_all_others_ends_every_session_beyond_the_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    first = await signup(client, mailbox)
    second = await login(client, first.email)
    # More live sessions than the list shows (as after many sign-ins from scripts or tabs).
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO sessions (user_id, tenant_id, refresh_hash, device, ip, expires_at,"
                " last_used_at) SELECT user_id, tenant_id, md5(random()::text || n), device, ip,"
                " expires_at, last_used_at - interval '1 day' FROM sessions,"
                " generate_series(1, 60) n WHERE id = (SELECT min(id) FROM sessions)"
            )
        )
    listed = (await client.get("/v1/auth/sessions", headers=first.headers)).json()
    assert listed["total"] == 62 and len(listed["items"]) == 50 and listed["items"][0]["current"]
    done = await client.delete("/v1/auth/sessions", headers=first.headers)
    assert done.status_code == 200 and done.json()["message"] == "Signed out of 61 other devices."
    assert (await client.get("/v1/me", headers=second.headers)).status_code == 401
    after = (await client.get("/v1/auth/sessions", headers=first.headers)).json()
    assert after["total"] == 1 and after["items"][0]["current"]


async def test_reset_password_generic_response_and_revocation(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
) -> None:
    first = await signup(client, mailbox)
    second = await login(client, first.email)
    known = await client.post("/v1/auth/forgot-password", json={"email": first.email})
    unknown = await client.post("/v1/auth/forgot-password", json={"email": "unknown@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    token = mailbox.token(first.email, "reset-password")
    async with admin_engine.connect() as db:
        row = (
            await db.execute(text("SELECT token_hash, expires_at, created_at FROM password_resets"))
        ).one()
        assert row.token_hash == digest(token)
        assert timedelta(minutes=29) < row.expires_at - row.created_at < timedelta(minutes=31)
    body = {"token": token, "new_password": NEW_PASSWORD}
    assert (await client.post("/v1/auth/reset-password", json=body)).status_code == 200
    assert (await client.post("/v1/auth/reset-password", json=body)).status_code == 400
    for account in [first, second]:
        assert (await client.get("/v1/me", headers=account.headers)).status_code == 401
        assert (
            await client.post("/v1/auth/refresh", json={"refresh_token": account.refresh})
        ).status_code == 401
    assert (
        await client.post("/v1/auth/login", json={"email": first.email, "password": PASSWORD})
    ).status_code == 401
    await login(client, first.email, NEW_PASSWORD)


async def test_password_change_keeps_current_session(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    first = await signup(client, mailbox)
    second = await login(client, first.email)
    body = {"current_password": "wrong-value", "new_password": NEW_PASSWORD}
    assert (
        await client.post("/v1/me/change-password", headers=first.headers, json=body)
    ).status_code == 400
    body["current_password"] = PASSWORD
    assert (
        await client.post("/v1/me/change-password", headers=first.headers, json=body)
    ).status_code == 200
    assert (await client.get("/v1/me", headers=first.headers)).status_code == 200
    assert (await client.get("/v1/me", headers=second.headers)).status_code == 401
    await login(client, first.email, NEW_PASSWORD)


async def test_lockout_email_ip_pair_and_expiry(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    unknown = await client.post(
        "/v1/auth/login", json={"email": "unknown@example.com", "password": "wrong-value"}
    )
    for _ in range(5):
        response = await client.post(
            "/v1/auth/login", json={"email": account.email, "password": "wrong-value"}
        )
        assert response.status_code == 401 and response.json() == unknown.json()
    # Locked from this address: said plainly, the same for an address with no account.
    response = await client.post(
        "/v1/auth/login", json={"email": account.email, "password": PASSWORD}
    )
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_attempts"
    for _ in range(5):
        await client.post(
            "/v1/auth/login", json={"email": "unknown@example.com", "password": "wrong-value"}
        )
    nobody = await client.post(
        "/v1/auth/login", json={"email": "unknown@example.com", "password": "wrong-value"}
    )
    assert nobody.status_code == 429 and nobody.json() == response.json()
    async with admin_engine.begin() as db:
        row = (await db.execute(text("SELECT failed_login_count, locked_until FROM users"))).one()
        assert row.failed_login_count == 5
        assert now() + timedelta(minutes=14) < row.locked_until < now() + timedelta(minutes=16)
        await db.execute(
            text("UPDATE login_attempts SET locked_until = now() - interval '1 minute'")
        )
    await login(client, account.email)


async def test_resend_limit_and_expired_tokens(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox, verify=False)

    async def resend() -> httpx.Response:
        return await client.post("/v1/auth/resend-verification", json={"email": account.email})

    async def thirty_seconds_pass() -> None:
        async with admin_engine.begin() as db:
            await db.execute(
                text("UPDATE email_verifications SET created_at = created_at - interval '31 s'")
            )

    # Straight after the signup email, another has to wait 30 seconds.
    early = await resend()
    assert early.status_code == 429 and early.json()["error"]["code"] == "resend_too_soon"
    for _ in range(5):
        await thirty_seconds_pass()
        assert (await resend()).status_code == 200
        assert (await resend()).json()["error"]["code"] == "resend_too_soon"
    await thirty_seconds_pass()
    limited = await resend()
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"
    token = mailbox.token(account.email, "verify-email")
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE email_verifications SET expires_at = now() - interval '1 second'")
        )
    assert (await client.post("/v1/auth/verify-email", json={"token": token})).status_code == 400
    await client.post("/v1/auth/forgot-password", json={"email": account.email})
    token = mailbox.token(account.email, "reset-password")
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE password_resets SET expires_at = now() - interval '1 second'")
        )
    assert (
        await client.post(
            "/v1/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}
        )
    ).status_code == 400


@pytest.mark.parametrize("password", ["short", "password", "12345678", "Password"])
async def test_password_policy(client: httpx.AsyncClient, password: str) -> None:
    response = await client.post(
        "/v1/auth/signup",
        json={
            "name": "Owner",
            "email": "owner@example.com",
            "password": password,
            "business_name": "Shop",
        },
    )
    assert response.status_code == 422
    assert set(response.json()) == {"error"}


async def test_bad_and_expired_access_tokens(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    import jwt

    from janus_api.core.config import get_settings

    account = await signup(client, mailbox)
    key = get_settings().jwt_secret.get_secret_value()
    claims = jwt.decode(account.access, key, algorithms=["HS256"], audience="janus-api")
    assert claims["exp"] - claims["iat"] == 900
    claims["exp"] = int((now() - timedelta(seconds=1)).timestamp())
    expired = jwt.encode(claims, key, algorithm="HS256")
    for token in ["invalid-access-token", expired, account.access + "tampered"]:
        response = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401 and set(response.json()) == {"error"}
    other = await signup(client, mailbox, "other@example.com")
    sessions = (await client.get("/v1/auth/sessions", headers=other.headers)).json()["items"]
    assert (
        await client.delete(f"/v1/auth/sessions/{sessions[0]['id']}", headers=account.headers)
    ).status_code == 404
    response = await client.get("/v1/me", headers=account.headers)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]


async def test_the_api_is_never_framed_or_sniffed_and_its_map_is_for_development(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.core.config import get_settings
    from janus_api.main import shows_docs

    answer = await client.get("/v1/me")
    assert answer.status_code == 401
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["x-frame-options"] == "DENY"
    assert answer.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "strict-transport-security" not in answer.headers
    # A web form's thank-you note may show inside the frame a company put the form in.
    posted = await client.post("/v1/web-forms/no-such-form/submit", json={"data": {}})
    assert posted.headers["x-content-type-options"] == "nosniff"
    assert "x-frame-options" not in posted.headers
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 200
    assert shows_docs("development") and not shows_docs("production")
    monkeypatch.setattr(get_settings(), "environment", "production")
    secured = await client.get("/v1/me")
    assert secured.headers["strict-transport-security"].startswith("max-age=")


async def test_signup_with_username_and_no_company_then_sign_in_by_username(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    body = {"name": "Pankaj", "email": "p@example.com", "password": PASSWORD}
    created = await client.post("/v1/auth/signup", json={**body, "username": "Pankaj.N"})
    assert created.status_code == 201, created.text
    token = mailbox.token("p@example.com", "verify-email")
    assert (await client.post("/v1/auth/verify-email", json={"token": token})).status_code == 200
    # The username is kept in lower case and signs in like the email does, in any case.
    signed_in = await client.post(
        "/v1/auth/login", json={"email": "PANKAJ.N", "password": PASSWORD}
    )
    assert signed_in.status_code == 200, signed_in.text
    me = (
        await client.get(
            "/v1/me", headers={"Authorization": f"Bearer {signed_in.json()['access_token']}"}
        )
    ).json()
    assert me["user"]["username"] == "pankaj.n"
    # With no company given, the first one is named after the person until setup renames it.
    assert me["tenant"]["name"] == "Pankaj's company"
    wrong = await client.post("/v1/auth/login", json={"email": "pankaj.n", "password": "nope-nope"})
    assert wrong.status_code == 401
    # A username belongs to one account, whatever its case.
    taken = await client.post(
        "/v1/auth/signup", json={**body, "email": "q@example.com", "username": "PANKAJ.n"}
    )
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "username_taken"
    bad = await client.post(
        "/v1/auth/signup", json={**body, "email": "r@example.com", "username": "no spaces"}
    )
    assert bad.status_code == 422


def _from(address: str) -> httpx.AsyncClient:
    from janus_api.main import app

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(address, 1)), base_url="http://test"
    )


async def test_a_stranger_cannot_lock_the_owner_out_and_spread_guesses_stay_slow(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    wrong = {"email": account.email, "password": "wrong-value"}
    right = {"email": account.email, "password": PASSWORD}
    # Five wrong passwords from one address lock that address only.
    async with _from("10.0.0.1") as stranger:
        for _ in range(5):
            assert (await stranger.post("/v1/auth/login", json=wrong)).status_code == 401
        assert (await stranger.post("/v1/auth/login", json=right)).status_code == 429
    async with _from("10.0.0.50") as owner:
        assert (await owner.post("/v1/auth/login", json=right)).status_code == 200

    # Guesses spread over many addresses: past 20 for the account, one try every 30 seconds.
    for n in range(2, 5):
        async with _from(f"10.0.0.{n}") as stranger:
            for _ in range(5):
                assert (await stranger.post("/v1/auth/login", json=wrong)).status_code == 401
    async with _from("10.0.0.99") as another:
        slowed = await another.post("/v1/auth/login", json=right)
        assert slowed.status_code == 429, slowed.text
        assert "30 seconds" in slowed.json()["error"]["message"]
        async with admin_engine.begin() as db:
            await db.execute(
                text("UPDATE login_attempts SET updated_at = now() - interval '31 seconds'")
            )
        assert (await another.post("/v1/auth/login", json=right)).status_code == 200

    # Resetting the password lets the owner straight back in from a locked address.
    await client.post("/v1/auth/forgot-password", json={"email": account.email})
    token = mailbox.token(account.email, "reset-password")
    reset = await client.post(
        "/v1/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}
    )
    assert reset.status_code == 200, reset.text
    async with _from("10.0.0.1") as stranger:
        again = {"email": account.email, "password": NEW_PASSWORD}
        assert (await stranger.post("/v1/auth/login", json=again)).status_code == 200


async def test_paced_guessing_never_keeps_the_owner_out(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    right = {"email": account.email, "password": PASSWORD}

    async def guess(address: str) -> None:
        async with _from(address) as stranger:
            wrong = {"email": account.email, "password": "wrong-value"}
            assert (await stranger.post("/v1/auth/login", json=wrong)).status_code == 401

    async def later() -> None:
        async with admin_engine.begin() as db:
            await db.execute(
                text("UPDATE login_attempts SET updated_at = updated_at - interval '31 seconds'")
            )

    for n in range(1, 6):
        for _ in range(4):
            await guess(f"10.0.0.{n}")
    # 31 seconds after the last wrong guess, a first try from a new address is not spaced by
    # its own new count.
    await later()
    async with _from("10.0.0.98") as fresh:
        assert (await fresh.post("/v1/auth/login", json=right)).status_code == 200

    # One guess every 30 seconds: a new address waits and is told the way out; the address the
    # owner signed in from before (the signup) gets in.
    await later()
    await guess("10.0.0.1")
    async with _from("10.0.0.99") as unknown:
        slowed = await unknown.post("/v1/auth/login", json=right)
    assert slowed.status_code == 429
    assert "Forgot password" in slowed.json()["error"]["message"]
    assert (await client.post("/v1/auth/login", json=right)).status_code == 200


async def test_wrong_tries_older_than_the_window_never_count(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    account = await signup(client, mailbox)
    right = {"email": account.email, "password": PASSWORD}

    async def wrong(address: str, times: int) -> None:
        async with _from(address) as person:
            for _ in range(times):
                guess = {"email": account.email, "password": "wrong-value"}
                assert (await person.post("/v1/auth/login", json=guess)).status_code == 401

    async def a_day_passes() -> None:
        async with admin_engine.begin() as db:
            await db.execute(
                text(
                    "UPDATE login_attempts SET updated_at = updated_at - interval '1 day',"
                    " failed_at = ARRAY(SELECT t - interval '1 day' FROM unnest(failed_at) t)"
                )
            )

    # Four typos yesterday and one today are one try today: the office is not locked.
    await wrong("10.1.1.1", 4)
    await a_day_passes()
    await wrong("10.1.1.1", 1)
    async with _from("10.1.1.1") as office:
        assert (await office.post("/v1/auth/login", json=right)).status_code == 200

    # Sixteen wrong tries yesterday over four addresses and one each today are four lately: a
    # new address is not spaced.
    for n in range(2, 6):
        await wrong(f"10.2.0.{n}", 4)
    await a_day_passes()
    for n in range(2, 6):
        await wrong(f"10.2.0.{n}", 1)
    async with _from("10.9.9.8") as fresh:
        assert (await fresh.post("/v1/auth/login", json=right)).status_code == 200

    # Five within the window still lock the address.
    await wrong("10.3.0.1", 5)
    async with _from("10.3.0.1") as stranger:
        assert (await stranger.post("/v1/auth/login", json=right)).status_code == 429
