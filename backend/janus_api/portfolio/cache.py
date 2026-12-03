"""What the Portfolio keeps for a few seconds, and when it lets go of it.

A summary takes many queries, so one is kept briefly to serve the requests that arrive together.
Kept figures must never outlive a change: every change in Janus is written to the audit log, so a
committed audit row for a company drops everything kept that reads that company, and one for a
person alone (their Portfolio preferences) drops what is kept for that person. Reads that are
themselves audited (the Portfolio reading a company) are not changes.

The cache is per process; another process sees a change at the latest when its copy expires.
"""

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from janus_api.audit.models import AuditLog

# Audited reads: they say who looked, and change nothing a summary shows.
READS = {"portfolio.company_read", "portfolio.digest_sent"}
MOST = 400


@dataclass
class _Entry:
    stored_at: float
    ttl: float
    user_id: int
    tenants: frozenset[int]
    value: Any


_entries: dict[str, _Entry] = {}
# Bumped by every drop, so a value read before a change is never stored after it.
_generation = 0


def generation() -> int:
    return _generation


def get[T](key: str, ttl: float, kind: type[T]) -> T | None:
    entry = _entries.get(key)
    if entry is None or time.monotonic() - entry.stored_at >= min(ttl, entry.ttl):
        return None
    return entry.value if isinstance(entry.value, kind) else None


def put(key: str, user_id: int, tenants: Iterable[int], value: Any, since: int, ttl: float) -> None:
    """Keeps `value`, unless something changed after `since` (a generation()) while it was read."""
    if since != _generation:
        return
    now = time.monotonic()
    _entries[key] = _Entry(now, ttl, user_id, frozenset(tenants), value)
    for old in [k for k, e in _entries.items() if now - e.stored_at > e.ttl]:
        _entries.pop(old, None)
    if len(_entries) > MOST:
        for old in sorted(_entries, key=lambda k: _entries[k].stored_at)[: len(_entries) - MOST]:
            _entries.pop(old, None)


def drop(*, users: Iterable[int] = (), tenants: Iterable[int] = ()) -> None:
    global _generation
    people, companies = set(users), set(tenants)
    if not people and not companies:
        return
    _generation += 1
    for key in [k for k, e in _entries.items() if e.user_id in people or e.tenants & companies]:
        _entries.pop(key, None)


_PENDING = "portfolio_cache_changes"


def _note_changes(session: Session, _context: Any, _instances: Any) -> None:
    for obj in session.new:
        if isinstance(obj, AuditLog) and obj.action not in READS:
            users, tenants = session.info.setdefault(_PENDING, (set(), set()))
            if obj.tenant_id is not None:
                tenants.add(obj.tenant_id)
            elif obj.user_id is not None:
                users.add(obj.user_id)


def _apply_changes(session: Session) -> None:
    pending = session.info.pop(_PENDING, None)
    if pending:
        drop(users=pending[0], tenants=pending[1])


def _forget_changes(session: Session) -> None:
    session.info.pop(_PENDING, None)


event.listen(Session, "before_flush", _note_changes)
event.listen(Session, "after_commit", _apply_changes)
event.listen(Session, "after_rollback", _forget_changes)
