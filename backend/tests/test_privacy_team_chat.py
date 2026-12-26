"""An erasure takes the customer out of everything written in their project's channel."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.db import session_factory
from janus_api.core.person import ERASED
from janus_api.team.service import flush_scheduled
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_privacy_dpdp import _contact_id, _lead, _sql
from tests.test_privacy_workspace_stores import _erase, _hers, _project, _save, _stores
from tests.test_team_chat import PNG

SOON = (datetime.now(UTC) + timedelta(days=3)).isoformat()


class Chat:
    """Team Chat as one person uses it."""

    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str]) -> None:
        self.client, self.headers, self.sent = client, headers, 0

    async def get(self, path: str) -> Any:
        read = await self.client.get(f"/v1/team/{path}", headers=self.headers)
        assert read.status_code == 200, (path, read.text)
        return read.json()

    async def post(self, path: str, **sent: Any) -> Any:
        self.sent += 1
        headers = {**self.headers, "Idempotency-Key": f"{path}-{self.sent}"}
        made = await self.client.post(f"/v1/team/{path}", headers=headers, **sent)
        assert made.status_code in (200, 201), (path, made.text)
        return made.json()

    async def channel(self, named: str) -> dict[str, Any]:
        [found] = [c for c in await self.get("channels") if c["name"] == named]
        return dict(found)


async def _write(chat: Chat, space: str, colleague: int) -> dict[str, str]:
    """One of everything a channel holds, each naming her; returns the messages' ids."""
    at = f"spaces/{space}"
    said = await chat.post(f"{at}/messages", json={"body": "Kavya Shahqa: 90000 01101"})
    made = {"text": said["id"]}
    reply = {"body": "Rang Kavya Shahqa", "parent_id": int(said["id"])}
    made["reply"] = (await chat.post(f"{at}/messages", json=reply))["id"]
    posts: dict[str, dict[str, Any]] = {
        "announcement": {"title": "Kavya Shahqa signed"},
        "kudos": {"kudos_to": colleague, "kudos_value": "Calmed Kavya Shahqa"},
        "poll": {"options": ["Mon at Kavya Shahqa's", "At Shahqa's shop", "Tuesday"]},
        "event": {"title": "Visit Kavya", "place": "Kavya Shahqa's house", "starts_at": SOON},
        "meeting": {"title": "Call Kavya", "agenda": "Ring 90000 01101", "starts_at": SOON},
    }
    for kind, fields in posts.items():
        post = {"kind": kind, "body": "About Kavya Shahqa", **fields}
        made[kind] = (await chat.post(f"{at}/posts", json=post))["id"]
    for name, caption in (("kavya_shahqa-plan.png", ""), ("plan.png", "Kavya's plan")):
        file = {"file": (name, PNG, "image/png")}
        made[name] = (await chat.post(f"{at}/files", data={"body": caption}, files=file))["id"]
    await chat.post(f"messages/{made['poll']}/respond", json={"value": "1"})
    await chat.post(f"messages/{made['event']}/respond", json={"value": "going"})
    return made


async def _shown(chat: Chat, space: str) -> dict[str, Any]:
    """All a channel shows: its row in the list, messages, thread and files."""
    messages = await chat.get(f"spaces/{space}/messages")
    [root] = [m["id"] for m in messages if m["replyCount"]]
    [row] = [c for c in await chat.get("channels") if c["id"] == space]
    return {
        "row": row,
        "messages": {m["id"]: m for m in messages},
        "thread": await chat.get(f"messages/{root}/replies"),
        "media": await chat.get(f"spaces/{space}/media"),
    }


async def test_an_erasure_clears_every_kind_of_post_in_the_projects_channel(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    hers, twins = await _customers(client, owner, admin_engine)
    # A colleague who shares her first name.
    colleague = await accept_new(client, await invite(client, mailbox, owner, "km@example.com"))
    colleague_id = (await client.get("/v1/me", headers=colleague)).json()["user"]["id"]
    await _sql(
        admin_engine, "UPDATE users SET name = 'Kavya Menon' WHERE id = :u", u=int(colleague_id)
    )
    chat = Chat(client, owner.headers)
    names = {"p-1": "shahqa-kitchen", "p-2": "second-kitchen"}
    spaces = {key: (await chat.channel(name))["id"] for key, name in names.items()}
    # A channel that is no project's, where she is spoken of too.
    spaces["none"] = (await chat.post("channels", json={"name": "site-visits"}))["id"]
    made = {key: await _write(chat, space, int(colleague_id)) for key, space in spaces.items()}
    before = {key: await _shown(chat, space) for key, space in spaces.items()}

    await _erase(client, owner, hers, "kavya@example.in")

    ids, now = made["p-1"], await _shown(chat, spaces["p-1"])
    posts = now["messages"]
    kudos = posts[ids["kudos"]]["kudos"]
    assert (kudos["to"]["name"], kudos["value"]) == ("Kavya Menon", f"Calmed {ERASED}")
    poll, event = posts[ids["poll"]]["poll"], posts[ids["event"]]["event"]
    assert [(o["id"], o["text"], o["votes"]) for o in poll["options"]] == [
        ("1", f"Mon at {ERASED}'s", 1),
        ("2", f"At {ERASED}'s shop", 0),
        ("3", "Tuesday", 0),
    ]
    assert (poll["myVote"], poll["total"]) == ("1", 1)
    was = before["p-1"]["messages"][ids["event"]]["event"]
    assert event == {**was, "place": f"{ERASED}'s house"} and event["mine"] == "going"
    assert posts[ids["event"]]["title"] == f"Visit {ERASED}"
    assert posts[ids["announcement"]]["title"] == f"{ERASED} signed"
    assert posts[ids["meeting"]]["title"] == f"Call {ERASED}"
    assert posts[ids["meeting"]]["meeting"]["agenda"] == f"Ring {ERASED}"
    unnamed = posts[ids["kavya_shahqa-plan.png"]]
    assert unnamed["body"] == unnamed["attachments"][0]["filename"] == f"{ERASED}-plan.png"
    assert "plan.png" in {f["filename"] for f in now["media"]}
    kudos["to"]["name"] = ""
    assert not _hers(json.dumps(now)), now

    # A vote can still be moved, to an option that no longer names her.
    moved = await chat.post(f"messages/{ids['poll']}/respond", json={"value": "2"})
    assert [o["votes"] for o in moved["poll"]["options"]] == [0, 1, 0]
    # The same-name customer's channel and the company's other channel keep every word.
    for key in ("p-2", "none"):
        assert await _shown(chat, spaces[key]) == before[key], key


async def test_the_channel_list_does_not_preview_the_erased_customer(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    hers, _ = await _customers(client, owner, admin_engine)
    chat = Chat(client, owner.headers)
    space = (await chat.channel("shahqa-kitchen"))["id"]
    event = {"kind": "event", "body": "Site visit", "title": "Visit Kavya", "starts_at": SOON}
    await chat.post(f"spaces/{space}/posts", json=event)
    await _erase(client, owner, hers, "kavya@example.in")
    assert (await chat.channel("erased-kitchen"))["lastMessagePreview"] == f"📅 Visit {ERASED}"


async def test_a_message_scheduled_before_the_erasure_is_sent_without_the_customer(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    hers, _ = await _customers(client, owner, admin_engine)
    chat = Chat(client, owner.headers)
    spaces = [(await chat.channel(name))["id"] for name in ("shahqa-kitchen", "second-kitchen")]
    ring = {"body": "Ring Kavya Shahqa", "send_at": SOON}
    for space in spaces:
        await chat.post(f"spaces/{space}/schedule", json=ring)
    await _erase(client, owner, hers, "kavya@example.in")
    texts = [f"Ring {ERASED}", "Ring Kavya Shahqa"]
    waiting = {s["spaceId"]: s["body"] for s in await chat.get("scheduled")}
    assert [waiting[space] for space in spaces] == texts

    await _sql(
        admin_engine,
        "UPDATE team_scheduled_messages SET send_at = now() - interval '1 minute'"
        " WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    async with session_factory()() as db:
        assert await flush_scheduled(db) == 2
        await db.commit()
    for space, text in zip(spaces, texts, strict=True):
        shown = await chat.get(f"spaces/{space}/messages")
        assert text in [m["body"] for m in shown]
    assert await chat.get("scheduled") == []


async def test_a_message_forwarded_out_of_the_projects_channel_is_cleared_where_it_went(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    hers, _ = await _customers(client, owner, admin_engine)
    colleague = await accept_new(client, await invite(client, mailbox, owner, "km@example.com"))
    colleague_id = (await client.get("/v1/me", headers=colleague)).json()["user"]["id"]
    chat = Chat(client, owner.headers)
    ours, twins = [(await chat.channel(f"{name}-kitchen"))["id"] for name in ("shahqa", "second")]
    visits = (await chat.post("channels", json={"name": "site-visits"}))["id"]
    direct = (await chat.post("conversations", json={"user_id": int(colleague_id)}))["id"]

    async def say(space: str, body: str) -> str:
        return str((await chat.post(f"spaces/{space}/messages", json={"body": body}))["id"])

    async def forward(message: str, to: str) -> str:
        sent = await chat.post(f"messages/{message}/forward", json={"to_space_id": int(to)})
        return str(sent["id"])

    words = "Ring Kavya Shahqa on 90000 01101"
    said = await say(ours, words)
    file = {"file": ("kavya_shahqa-plan.png", PNG, "image/png")}
    plan = (await chat.post(f"spaces/{ours}/files", data={"body": ""}, files=file))["id"]
    long = await say(ours, "Kavya Shahqa " + "x" * 3987)
    edited = await say(ours, "Kavya Shahqa moved")
    in_direct = await forward(said, direct)
    in_visits = await forward(said, visits)
    ring, old = f"Ring {ERASED} on {ERASED}", "[Forwarded from #shahqa-kitchen]\n"
    new, via = "[Forwarded from #erased-kitchen]\n", "[Forwarded from #site-visits]\n"
    cleared = {
        in_direct: new + ring,
        in_visits: new + ring,
        await forward(in_visits, direct): via + new + ring,
        await forward(in_direct, visits): f"[Forwarded from a conversation]\n{new}{ring}",
        await forward(in_visits, twins): via + new + ring,
        await forward(in_visits, ours): via + new + ring,
        await forward(plan, visits): f"{new}{ERASED}-plan.png",
        await forward(edited, visits): f"{new}{ERASED} moved",
    }
    cut = await forward(long, visits)
    edit = await client.patch(
        f"/v1/team/messages/{edited}", headers=owner.headers, json={"body": "Moved"}
    )
    assert edit.status_code == 200, edit.text
    # The same-name customer's, and what was only typed: the line itself, or below other words.
    same_name = await say(twins, words)
    in_visits = await forward(same_name, visits)
    kept = {
        same_name: words,
        in_visits: f"[Forwarded from #second-kitchen]\n{words}",
        await forward(same_name, direct): f"[Forwarded from #second-kitchen]\n{words}",
        await forward(in_visits, direct): f"{via}[Forwarded from #second-kitchen]\n{words}",
        await say(visits, words): words,
        await say(direct, f"See:\n{old}{words}"): f"See:\n{old}{words}",
    }
    await _sql(admin_engine, "UPDATE team_messages SET created_at = created_at - interval '1 hour'")
    typed = await say(visits, f"{old}Kavya Shahqa was never written there")
    kept[typed] = f"{old}Kavya Shahqa was never written there"

    await _erase(client, owner, hers, "kavya@example.in")

    shown = {
        m["id"]: m["body"]
        for space in (ours, twins, visits, direct)
        for m in await chat.get(f"spaces/{space}/messages")
    }
    assert {i: shown[i] for i in cleared} == cleared
    assert {i: shown[i] for i in kept} == kept
    assert shown[cut].startswith(f"{new}{ERASED} xxx") and len(shown[cut]) <= 4000


async def _customers(
    client: httpx.AsyncClient, owner: Account, engine: AsyncEngine
) -> tuple[int, int]:
    """Two customers of one name, each with a project and its channel."""
    hers, twins = [
        await _contact_id(engine, (await _lead(client, owner, "Kavya Shahqa", phone, email))["id"])
        for phone, email in (
            ("9000001101", "kavya@example.in"),
            ("9000001102", "second@example.in"),
        )
    ]
    for key, name in (("p-1", "Shahqa kitchen"), ("p-2", "Second kitchen")):
        await _project(client, owner, key, name)
    projects = "janus.projects.v1"
    await _save(client, owner, projects, _stores(str(hers), str(twins))[projects], 0)
    return hers, twins
