"""A customer's records in the workspace stores under a privacy request (privacy/service).

The stores hold whole screens' records as the browser wrote them, so a customer is in them by id
(`customerId`), through their tickets, conversations and projects, or only as typed text. STORES
says which lists are about a customer and which of their fields name them. Erasure replaces those
with "[erased]".

A browser that was open during the erasure still holds the old copy and saves it whole, so the
erasure also has to hold afterwards, when nothing says any more who the person was:
- a text erased on the server stays erased, whatever a save sends for it (`keep_erased`);
- a record of an erased customer that was not cleared (the browser had it and the server did not,
  or the erasure was before this) is cleared when it is saved and when it is read (`cleared`).

Not here, on purpose: the mirrors of invoices, credit notes, receipts and bank lines (books of
account, kept as the GST invoices are) and of stock dispatches, which Operations holds; IT and
supplier records are about staff and suppliers.
"""

from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.person import ERASED, Person
from janus_api.crm import overview as crm
from janus_api.state.models import WorkspaceState
from janus_api.support import overview as support

Record = dict[str, Any]


@dataclass(frozen=True)
class Listed:
    """One list of a store whose records are about a customer."""

    # The fields that link a record to the person: field -> what its id is of.
    links: dict[str, str]
    # What the person wrote, or their details. The first is always set, and so marks the record.
    blank: tuple[str, ...]
    # Texts that keep what they are about, with the person taken out.
    scrub: tuple[str, ...] = ()
    # The same, for texts the company wrote about its own work: left alone once the name is gone.
    mentions: tuple[str, ...] = ()
    # Blanked too when the record is the person themselves, not a business they answer for.
    own: tuple[str, ...] = ()
    # Typed text that says whose record it is when it has no customer id.
    typed: tuple[str, ...] = ()
    # Ids that records of the person bring with them, for the lists after this one.
    brings: dict[str, str] = field(default_factory=dict)


CUSTOMER = {"customerId": "customer"}
OF_PROJECT = {"projectId": "project"}
# Each store's lists, those that bring ids before those that need them.
STORES: dict[str, dict[str, Listed]] = {
    "janus.crm-records.v1": {
        "tickets": Listed(
            {"id": "ticket", **CUSTOMER},
            ("description", "handoff", "actions"),
            ("subject", "closedReason"),
            brings={"id": "ticket", "conversationId": "conversation"},
        ),
        "conversations": Listed(
            {"id": "conversation", **CUSTOMER},
            ("lastMessagePreview",),
            ("subject",),
            brings={"id": "conversation"},
        ),
        "messages": Listed(
            {"conversationId": "conversation"}, ("content", "attachments", "systemMeta")
        ),
        "customers": Listed({"id": "customer"}, ("name", "email", "phone", "tags")),
        "leads": Listed(CUSTOMER, ("requirement", "scoreReasons"), brings={"id": "lead"}),
        "deals": Listed(CUSTOMER, ("name", "tasks"), brings={"id": "deal"}),
        "approvals": Listed(CUSTOMER, ("actionLabel", "reasoning", "expectedImpact")),
        "activities": Listed({**CUSTOMER, "relatedId": "any"}, ("title", "description", "meta")),
    },
    "janus.renewals.v1": {"renewals": Listed(CUSTOMER, ("customerName",))},
    "janus.feedback.v1": {"feedback": Listed({"ticketId": "ticket"}, ("comment",))},
    "janus.projects.v1": {
        "projects": Listed(
            CUSTOMER,
            ("client",),
            mentions=("name",),
            typed=("client",),
            brings={"id": "project"},
        ),
        "milestones": Listed(OF_PROJECT, (), mentions=("name", "dispute")),
        "tasks": Listed(OF_PROJECT, (), mentions=("title",)),
        "changes": Listed(OF_PROJECT, (), mentions=("description",)),
        "versions": Listed(OF_PROJECT, (), mentions=("note",)),
        "timesheets": Listed(OF_PROJECT, (), mentions=("note",)),
    },
    "janus.finance.v1": {
        "customers": Listed(
            {},
            ("contactName", "contactEmail", "contactPhone"),
            mentions=("name", "company"),
            own=("address", "gstin", "pan"),
            typed=("contactEmail", "contactPhone", "contactName", "name"),
        ),
        "quotations": Listed(
            {}, ("customer", "notes"), mentions=("customerCompany",), typed=("customer",)
        ),
    },
}
# The lists whose names a store's trail repeats ("Created project …"), and the field it repeats.
TRAILED = {"janus.projects.v1": ("projects", "name"), "janus.finance.v1": ("customers", "name")}


def _lists(data: Record) -> Record:
    """The store's lists: a saved store wraps them in `state`, beside its version."""
    state = data.get("state")
    return state if isinstance(state, dict) else data


def _records(lists: Record, name: str) -> list[Record]:
    rows = lists.get(name)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _found(
    key: str, data: Record, customers: set[str], tickets: set[str], person: Person | None = None
) -> Iterator[tuple[str, Listed, Record]]:
    """The person's records in a store: of these customers and tickets, and, with `person`, those
    whose typed text names only them."""
    lists = _lists(data)
    known: dict[str, set[str]] = {"customer": customers, "ticket": set(tickets)}
    for name, listed in STORES[key].items():
        for row in _records(lists, name):
            theirs = any(
                isinstance(row.get(link), str)
                and any(
                    row[link] in ids
                    for of, ids in known.items()
                    if of == kind or (kind == "any" and of != "customer")
                )
                for link, kind in listed.links.items()
            )
            if not theirs and person and not row.get("customerId"):
                theirs = any(person.only(row.get(text)) for text in listed.typed)
            if theirs:
                for id_field, kind in listed.brings.items():
                    if isinstance(row.get(id_field), str) and row[id_field]:
                        known.setdefault(kind, set()).add(row[id_field])
                yield name, listed, row


def _blanked(value: object) -> object:
    """A text reads as erased; a list is emptied; anything else is left out."""
    return ERASED if isinstance(value, str) else [] if isinstance(value, list) else None


def _scrubbed(value: object, person: Person) -> object:
    if isinstance(value, str):
        return person.scrub(value)
    if isinstance(value, dict) and isinstance(value.get("reason"), str):
        # A milestone's dispute; who raised it is a colleague.
        return {**value, "reason": person.scrub(value["reason"])}
    return value


def _clear(listed: Listed, row: Record, person: Person | None) -> None:
    themselves = person is not None and str(row.get("name")).strip().lower() in person.said
    for name in (*listed.blank, *(listed.own if themselves else ())):
        if row.get(name) not in (None, "", []):
            row[name] = _blanked(row[name])
    if listed.blank:
        row[listed.blank[0]] = ERASED
    for name in listed.scrub:
        if isinstance(row.get(name), str):
            row[name] = person.scrub(row[name]) if person else ERASED
    for name in listed.mentions:
        if person and name in row:
            row[name] = _scrubbed(row[name], person)


def _clear_trail(key: str, lists: Record, names: set[str], person: Person) -> None:
    """Takes the person out of the names of their records (`names`) in the trail. A name another
    record still has does not say whose line it is, so those lines stay."""
    list_name, name_field = TRAILED[key]
    names -= {row.get(name_field) for row in _records(lists, list_name)}
    for line in _records(lists, "trail"):
        for name in names:
            if isinstance(line.get("text"), str):
                line["text"] = line["text"].replace(name, person.scrub(name))


async def _stores(db: AsyncSession, tenant_id: int, *, lock: bool = False) -> list[WorkspaceState]:
    query = (
        select(WorkspaceState)
        .where(WorkspaceState.tenant_id == tenant_id, WorkspaceState.store_key.in_(STORES))
        .order_by(WorkspaceState.id)
    )
    return list((await db.scalars(query.with_for_update() if lock else query)).all())


async def export_rows(
    db: AsyncSession, tenant_id: int, person: Person, tickets: set[str]
) -> list[Record]:
    """The person's records in the stores: which list each is in, and the texts it holds."""
    customers = {str(i) for i in person.ids}
    return [
        {"kept_in": name}
        | {
            text: row[text]
            for text in (*listed.blank, *listed.scrub, *listed.mentions)
            if row.get(text) not in (None, "", [])
        }
        for store in await _stores(db, tenant_id)
        for name, listed, row in _found(store.store_key, store.data, customers, tickets, person)
    ]


async def erase_customer(
    db: AsyncSession, tenant_id: int, person: Person, tickets: set[str], user_id: int
) -> set[str]:
    """Takes the person (as they were before the erasure) out of the stores. The version moves on,
    so an open browser's next save is checked against the erased copy. Returns the screens' ids of
    their projects, which Projects keeps its own record of."""
    customers = {str(i) for i in person.ids}
    projects: set[str] = set()
    for store in await _stores(db, tenant_id, lock=True):
        data = deepcopy(store.data)
        trailed: set[str] = set()
        for name, listed, row in _found(store.store_key, data, customers, tickets, person):
            if TRAILED.get(store.store_key, ("",))[0] == name:
                trailed.add(str(row.get("name") or ""))
            if name == "projects":
                projects.add(str(row.get("id")))
            _clear(listed, row, person)
        if trailed := trailed - {""}:
            _clear_trail(store.store_key, _lists(data), trailed, person)
        if data != store.data:
            store.data = data
            store.version += 1
            store.updated_by = user_id
    await db.flush()
    return projects


async def cleared(db: AsyncSession, tenant_id: int, key: str, data: Record) -> Record:
    """The store without the details of customers whose erasure did not reach it."""
    if key not in STORES:
        return data
    lists = _lists(data)
    customers: set[int] = set()
    tickets: set[str] = set()
    for name, listed in STORES[key].items():
        for row in _records(lists, name):
            for link, kind in listed.links.items():
                value = row.get(link)
                if not isinstance(value, str):
                    continue
                if kind == "customer" and value.isascii() and value.isdigit() and len(value) < 19:
                    customers.add(int(value))
                elif kind == "ticket":
                    tickets.add(value)
    opened_for = await support.customers_of(db, tenant_id, tickets)
    erased = await crm.erased_customers(db, tenant_id, customers | set(opened_for.values()))
    if not erased:
        return data
    data = deepcopy(data)
    theirs = {ticket for ticket, customer in opened_for.items() if customer in erased}
    for _, listed, row in _found(key, data, {str(i) for i in erased}, theirs):
        if listed.blank and row.get(listed.blank[0]) != ERASED:
            _clear(listed, row, None)
    return data


def keep_erased(key: str, stored: Record, sent: Record) -> Record:
    """`sent`, with everything erased in `stored` kept erased."""
    kept: Record = _kept(stored, sent)
    for name, listed in STORES.get(key, {}).items():
        for row in _records(_lists(kept), name):
            if listed.blank and row.get(listed.blank[0]) == ERASED:
                for emptied in listed.blank:
                    if isinstance(row.get(emptied), list | dict):
                        row[emptied] = _blanked(row[emptied])
    return kept


def _kept(stored: Any, sent: Any) -> Any:
    """`sent` with the texts marked erased in `stored` as they are there; records match by id."""
    if isinstance(stored, str):
        return stored if ERASED in stored else sent
    if isinstance(stored, dict) and isinstance(sent, dict):
        return {k: _kept(stored[k], v) if k in stored else v for k, v in sent.items()}
    if isinstance(stored, list) and isinstance(sent, list):
        before = {
            row["id"]: row
            for row in stored
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
        return [
            _kept(before[row["id"]], row)
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in before
            else row
            for row in sent
        ]
    return sent
