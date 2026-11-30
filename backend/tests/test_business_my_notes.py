"""My notes are one person's own, kept on the server, and nobody else can read or change them."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_my_notes_are_kept_on_the_server_for_their_owner_only(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    note = await client.post(
        "/v1/me/notes", headers=owner.headers, json={"kind": "note", "title": "Call the CA"}
    )
    assert note.status_code == 201, note.text
    task = await client.post(
        "/v1/me/notes", headers=owner.headers, json={"kind": "task", "title": "File GSTR-1"}
    )
    assert task.status_code == 422  # a task needs a due date
    task = await client.post(
        "/v1/me/notes",
        headers=owner.headers,
        json={"kind": "task", "title": "File GSTR-1", "dueDate": "2026-12-11"},
    )
    assert task.status_code == 201, task.text
    done = await client.patch(
        f"/v1/me/notes/{task.json()['id']}",
        headers=owner.headers,
        json={"completed": True, "pinned": True, "tags": ["tax", "tax"]},
    )
    assert done.status_code == 200, done.text
    assert done.json()["completed"] and done.json()["pinned"] and done.json()["tags"] == ["tax"]

    moved = await client.post(
        "/v1/me/notes/import",
        headers=owner.headers,
        json=[
            {
                "kind": "reminder",
                "title": "Renew trade licence",
                "createdAt": "2026-01-02T10:00:00+05:30",
            }
        ],
    )
    assert moved.status_code == 201, moved.text
    mine = (await client.get("/v1/me/notes", headers=owner.headers)).json()
    assert [item["title"] for item in mine] == ["Call the CA", "File GSTR-1", "Renew trade licence"]

    rep = await accept_new(client, await invite(client, mailbox, owner, "notes@example.com"))
    assert (await client.get("/v1/me/notes", headers=rep)).json() == []
    other = await client.patch(
        f"/v1/me/notes/{note.json()['id']}", headers=rep, json={"title": "Changed"}
    )
    assert other.status_code == 404
    taken = await client.delete(f"/v1/me/notes/{note.json()['id']}", headers=rep)
    assert taken.status_code == 404
    gone = await client.delete(f"/v1/me/notes/{note.json()['id']}", headers=owner.headers)
    assert gone.status_code == 204
