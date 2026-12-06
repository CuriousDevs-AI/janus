"""A record id that is not a number is refused with 422, never a 500 from int()."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import signup


async def test_a_word_where_an_id_belongs_is_a_clear_422(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for path, body in (
        ("/v1/activities", {"kind": "call", "subject": "x", "contactId": "undefined"}),
        ("/v1/leads/assign", {"leadIds": ["abc"], "ownerId": None}),
        ("/v1/leads/bulk-stage", {"leadIds": ["1 OR 1=1"], "stage": "contacted"}),
    ):
        got = await client.post(path, headers=owner.headers, json=body)
        assert got.status_code == 422, (path, got.status_code, got.text)
