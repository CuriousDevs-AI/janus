"""HR records kept on the server, with the access each person's role allows.

Who sees what:
- hr:manage (owners, admins, HR) sees and changes everything, including pay.
- hr:read sees every record, without other people's pay.
- Everyone sees the company directory (without pay) and their own leave and attendance.
- A manager (hr:team or hr:approve) also sees the leave and attendance of the people who report
  to them, and of any request that names them as an approver.

Who changes what:
- Only hr:manage adds or edits employees, or deletes anything.
- A person asks for leave for themselves, always as pending, and may change it while it waits.
- An approver decides a request but cannot change what was asked (dates, days, type, reason).
- A person records their own attendance for today; their manager may correct their team's.

A person is linked to their employee record by email. Someone with no record yet sees the
directory but cannot ask for leave or punch in until HR adds them.

Every kind of record has a scope (SCOPES): the directory; personal records, about one employee;
HR-only records such as recruitment and payroll issues; company-wide HR settings everyone reads;
and payroll months, which everyone sees without the company's totals so payslips know which
months are final.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, literal, or_, select

from janus_api.auth.service import Actor
from janus_api.core.deps import Db
from janus_api.core.errors import ApiError
from janus_api.hr import payroll, runs, schemas
from janus_api.hr.models import HrRecord
from janus_api.hr.rules import ALL, RULES, Rule
from janus_api.state import overview as state

FULL = "hr:manage"
READ_ALL = "hr:read"
TEAM = ("hr:team", "hr:approve")
PENDING = ("pending", "needs_clarification")
# What a leave request asked for; an approver decides on it but cannot change it.
LEAVE_FACTS = ("employeeId", "employeeName", "type", "from", "to", "days", "reason", "createdAt")
PAY_FIELDS = ("salaryMonthly", "salaryHistory")
# The person's own tax and bank details: theirs and HR's, like their pay.
PRIVATE_FIELDS = ("pan", "uan", "esiNumber", "bankName", "bankAccountLast4", "taxRegime")
RUN_TOTALS = ("gross", "deductions", "net", "deltaPercent", "issueCount", "employeeCount")
COMPANY = "company"
# HR's own log of who did what: written by the server, never changed or deleted.
LOG = "audit"
LOG_STEP = re.compile(r"^[a-z][a-z0-9_]{1,59}$")

SCOPES: dict[str, str] = {
    "employee": "directory",
    # About one employee: they, their manager, their approvers and HR see it.
    "leave": "personal",
    "attendance": "personal",
    "document": "personal",
    "document_extra": "personal",
    "onboarding": "personal",
    "expense": "personal",
    "expense_evidence": "personal",
    "regularisation": "personal",
    "letter": "personal",
    "review": "personal",
    "policy_question": "personal",
    "leave_adjustment": "personal",
    "acknowledgement": "personal",
    "exit": "personal",
    "career": "personal",
    "asset_request": "personal",
    "training": "personal",
    "shift_swap": "personal",
    # About one employee, and only theirs and HR's: their manager does not see it.
    "loan": "private",
    "tax_declaration": "private",
    # HR's own work.
    "candidate": "hr",
    "candidate_detail": "hr",
    "onboarding_note": "hr",
    "payroll_issue": "hr",
    "whatsapp": "hr",
    "signature": "hr",
    "compliance": "hr",
    "audit": "hr",
    "import": "hr",
    "filing": "hr",
    "exit_interview": "hr",
    # Company-wide HR settings: departments, roles, holidays, policies, leave rules.
    "config": "company",
    "training_program": "company",
    "roster": "company",
    "payroll_run": "run",
}
# Personal kinds a person or their manager may write in this slice; the others are HR's for now.
SELF_SERVICE = ("leave", "attendance")
# The records HR's own trail (kind "audit") speaks of, as the audit log names them.
TRAIL_SUBJECTS = {
    "leave": "leave",
    "expense": "expense claim",
    "employee": "employee record",
    "regularisation": "attendance correction",
    "letter": "letter request",
    "career": "career change",
    "exit": "exit",
}


def _days(start: str, end: str) -> str:
    """'14–15 Dec', '30 Dec – 2 Jan', or the one day."""
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end or start)
    except ValueError:
        return start
    if first == last:
        return f"{first.day} {first:%b}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {last:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


async def trail_subject(db: Db, tenant_id: int, record_key: str) -> str:
    """Whose record an HR trail entry is about, in words for the audit log ("the leave of Shalini
    Rao, 14–15 Dec"): the person and, for leave, the days; never pay or other contents."""
    row = await db.scalar(
        select(HrRecord).where(
            HrRecord.tenant_id == tenant_id,
            HrRecord.kind.in_(tuple(TRAIL_SUBJECTS)),
            HrRecord.key == record_key,
        )
    )
    if row is None:
        # Saved alongside its own trail entry, the record may not be on the server yet.
        thing = TRAIL_SUBJECTS.get(record_key.split("-", 1)[0], "HR record")
        return f"{'an' if thing[0] in 'aeiou' else 'a'} {thing}"
    data = row.data
    name = data.get("employeeName") or data.get("name")
    subject = f"the {TRAIL_SUBJECTS[row.kind]}" + (f" of {name}" if isinstance(name, str) else "")
    if row.kind == "leave" and isinstance(data.get("from"), str):
        subject += f", {_days(data['from'], str(data.get('to') or ''))}"
    return subject


async def whose(db: Db, tenant_id: int, kind: str, key: str) -> str | None:
    """The person an HR record is about, for the audit log: the name, never what it holds."""
    data = await db.scalar(
        select(HrRecord.data).where(
            HrRecord.tenant_id == tenant_id, HrRecord.kind == kind, HrRecord.key == key
        )
    )
    if data is None:
        return None
    name = data.get("employeeName") or (
        data.get("name") if kind in ("employee", "candidate") else None
    )
    if not name and isinstance(data.get("employeeId"), str):
        name = await db.scalar(
            select(HrRecord.data["name"].astext).where(
                HrRecord.tenant_id == tenant_id,
                HrRecord.kind == "employee",
                HrRecord.key == data["employeeId"],
            )
        )
    return name[:120] if isinstance(name, str) and name else None


def _has(actor: Actor, permission: str) -> bool:
    return permission in actor.permissions


def _team(actor: Actor) -> bool:
    return any(_has(actor, permission) for permission in TEAM)


def _hide(data: dict[str, Any], path: str) -> None:
    head, _, rest = path.partition(".")
    if rest and isinstance(data.get(head), dict):
        inner = dict(data[head])
        _hide(inner, rest)
        data[head] = inner
    elif not rest and head in data:
        data[head] = 0


def _out(row: HrRecord, *, pay: bool, own: bool = False) -> schemas.RecordOut:
    data = dict(row.data)
    rule = RULES.get(row.kind)
    if rule and not pay and not own:
        for path in rule.hidden_from_managers:
            _hide(data, path)
    if row.kind == "employee" and not pay:
        data["salaryMonthly"] = 0
        for name in ("salaryHistory", *PRIVATE_FIELDS):
            data.pop(name, None)
    if row.kind == "payroll_run" and not pay:
        for total in RUN_TOTALS:
            if total in data:
                data[total] = 0
        for name in runs.PRIVATE:
            data.pop(name, None)
    return schemas.RecordOut.model_validate(
        {"kind": row.kind, "key": row.key, "version": row.version, "data": data}
    )


async def _me(db: Db, actor: Actor) -> str | None:
    key: str | None = await db.scalar(
        select(HrRecord.key)
        .where(
            HrRecord.tenant_id == actor.session.tenant_id,
            HrRecord.kind == "employee",
            func.lower(HrRecord.data["email"].astext) == actor.user.email.lower(),
        )
        .order_by(HrRecord.id)
        .limit(1)
    )
    return key


def manages(actor: Actor) -> bool:
    return _has(actor, FULL)


async def my_key(db: Db, actor: Actor) -> str | None:
    """This person's own employee record, found by their email."""
    return await _me(db, actor)


async def team_keys(db: Db, actor: Actor, me: str) -> set[str]:
    return await _reports(db, actor, me)


async def _reports(db: Db, actor: Actor, me: str | None) -> set[str]:
    """The employees whose reporting manager is this person."""
    if me is None or not _team(actor):
        return set()
    rows = await db.scalars(
        select(HrRecord.key).where(
            HrRecord.tenant_id == actor.session.tenant_id,
            HrRecord.kind == "employee",
            HrRecord.data["managerId"].astext == me,
        )
    )
    return set(rows.all())


# Map entries carry no employee: they belong to whoever the record they hang off is about.
PARENT = {"expense_evidence": "expense", "document_extra": "document"}


async def _subject_of(db: Db, tenant_id: int, kind: str, key: str, data: dict[str, Any]) -> str:
    if kind == "acknowledgement":
        # Keyed "<policy>:<version>:<employee>".
        return key.rsplit(":", 1)[-1]
    if kind in PARENT:
        parent = await db.scalar(
            select(HrRecord.subject).where(
                HrRecord.tenant_id == tenant_id, HrRecord.kind == PARENT[kind], HrRecord.key == key
            )
        )
        # Extras of a company-wide document (a policy) are HR's.
        return parent or COMPANY
    return _subject(kind, key, data)


def _subject(kind: str, key: str, data: dict[str, Any]) -> str:
    if kind == "employee":
        return key
    if SCOPES[kind] not in ("personal", "private"):
        return COMPANY
    subject = data.get("employeeId")
    if not isinstance(subject, str) or not subject:
        raise ApiError("hr_subject", "The record must name the employee it is about.", 422)
    return subject


def _approvers(kind: str, data: dict[str, Any]) -> list[str]:
    if kind != "leave":
        return []
    people = {data.get("managerId")}
    for step in data.get("route") or []:
        if isinstance(step, dict) and step.get("kind") == "person":
            people.add(step.get("id"))
    return sorted(person for person in people if isinstance(person, str) and person)


_DIRECTORY_KINDS = [k for k, s in SCOPES.items() if s == "directory"]
_OPEN_KINDS = [k for k, s in SCOPES.items() if s in ("directory", "company", "run")]
_HR_KINDS = [k for k, s in SCOPES.items() if s == "hr"]
_PERSONAL_KINDS = [k for k, s in SCOPES.items() if s == "personal"]
_PRIVATE_KINDS = [k for k, s in SCOPES.items() if s == "private"]
# Generous but finite: one page of every kind a normal company generates.
_RECORD_LIMIT = 5000


async def list_records(db: Db, actor: Actor) -> schemas.RecordsOut:
    tenant_id = actor.session.tenant_id
    pay = _has(actor, FULL)
    read_all = pay or _has(actor, READ_ALL)
    me = await _me(db, actor)
    reports = await _reports(db, actor, me)

    base = select(HrRecord).where(HrRecord.tenant_id == tenant_id)
    if read_all:
        # HR / owner: see everything, bounded by a generous limit.
        query = base.order_by(HrRecord.id).limit(_RECORD_LIMIT)
    else:
        # Non-HR: directory + company/run (everyone), personal (own + reports + approver).
        # HR-only kinds are excluded entirely in SQL.
        personal_filter = or_(
            HrRecord.subject == (me or ""),
            HrRecord.subject.in_(reports) if reports else literal(False),
            HrRecord.approvers.any(literal(me)) if me else literal(False),
        )
        query = (
            base.where(
                or_(
                    HrRecord.kind.in_(_OPEN_KINDS),
                    HrRecord.kind.in_(_PERSONAL_KINDS) & personal_filter,
                    HrRecord.kind.in_(_PRIVATE_KINDS) & (HrRecord.subject == (me or "")),
                    # The file of a published company policy, for everyone who must read it.
                    (HrRecord.kind == "document_extra") & (HrRecord.subject == COMPANY),
                )
            )
            .order_by(HrRecord.id)
            .limit(_RECORD_LIMIT)
        )

    rows = (await db.scalars(query)).all()
    out: dict[str, list[schemas.RecordOut]] = {kind: [] for kind in SCOPES}
    for row in rows:
        scope = SCOPES.get(row.kind)
        if scope == "directory":
            out[row.kind].append(_out(row, pay=pay or row.key == me))
        elif scope in ("company", "run"):
            out[row.kind].append(_out(row, pay=read_all))
        elif scope == "hr":
            if read_all:
                out[row.kind].append(_out(row, pay=pay))
        elif (
            read_all
            or row.subject == me
            or (row.kind == "document_extra" and row.subject == COMPANY)
            or (scope == "personal" and (me in row.approvers or row.subject in reports))
        ):
            out[row.kind].append(_out(row, pay=pay, own=row.subject == me))
    return schemas.RecordsOut(
        me=me,
        admin=pay,
        seeded=bool(out["employee"]),
        records=out,
    )


def _near_today(value: object) -> bool:
    """Own attendance is for today; a day either side allows for time zones."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return False
    return abs(day - datetime.now(UTC).date()) <= timedelta(days=1)


def _is_day(value: object) -> bool:
    try:
        return bool(date.fromisoformat(str(value)[:10]))
    except ValueError:
        return False


async def save(
    db: Db, actor: Actor, kind: str, key: str, body: schemas.RecordIn
) -> schemas.RecordOut:
    tenant_id = actor.session.tenant_id
    data = dict(body.data)
    if data.get("id", key) != key:
        raise ApiError("hr_key", "The record's id does not match its address.", 422)
    data["id"] = key
    if kind == runs.KIND:
        raise ApiError("payroll_steps", "Payroll moves by its own steps, not by saving it.", 403)
    existing = await db.scalar(
        select(HrRecord)
        .where(HrRecord.tenant_id == tenant_id, HrRecord.kind == kind, HrRecord.key == key)
        .with_for_update()
    )
    if (existing.version if existing else 0) != body.expected_version:
        raise ApiError(
            "version_conflict", "Someone else changed this record. Reload to see it.", 409
        )
    if kind == LOG:
        data = await _log_entry(db, actor, key, data, existing)
    subject = await _subject_of(db, tenant_id, kind, key, data)
    if not _has(actor, FULL) and kind in RULES:
        data = await _check_personal(db, actor, kind, data, subject, existing)
        subject = existing.subject if existing else subject
    elif not _has(actor, FULL):
        deciding = await _check_write(db, actor, kind, data, subject, existing)
        if existing is not None and deciding:
            for fact in LEAVE_FACTS:
                if fact in existing.data:
                    data[fact] = existing.data[fact]
            subject = existing.subject
    # Claims are listed and counted by this day. One kept without it can still be decided.
    if (
        kind == "expense"
        and not _is_day(data.get("submittedAt"))
        and (existing is None or _is_day(existing.data.get("submittedAt")))
    ):
        raise ApiError("hr_claim_date", "Say which day the claim was submitted.", 422)
    if kind == "employee" and existing is not None and not _has(actor, FULL):
        for field in (*PAY_FIELDS, *PRIVATE_FIELDS):
            if field in existing.data:
                data[field] = existing.data[field]
    if existing is None:
        existing = HrRecord(
            tenant_id=tenant_id,
            kind=kind,
            key=key,
            subject=subject,
            approvers=_approvers(kind, data),
            data=data,
            version=1,
            updated_by=actor.user.id,
        )
        db.add(existing)
    else:
        existing.subject = subject
        existing.approvers = _approvers(kind, data)
        existing.data = data
        existing.version += 1
        existing.updated_by = actor.user.id
        existing.updated_at = datetime.now(UTC)
    await db.flush()
    return _out(existing, pay=_has(actor, FULL), own=True)


def _fields(rule: Rule, data: dict[str, Any]) -> dict[str, Any]:
    if not rule.in_value:
        return data
    # A map entry's value may be a plain value (an acknowledgement's date), with no fields.
    value = data.get("value")
    return dict(value) if isinstance(value, dict) else {}


def _merge(
    rule: Rule, old: dict[str, Any], new: dict[str, Any], allowed: tuple[str, ...]
) -> dict[str, Any]:
    """The stored record, with only the allowed fields taken from the new copy."""
    if allowed == ALL:
        return new
    before, after = _fields(rule, old), _fields(rule, new)
    merged = {**before, **{name: after[name] for name in allowed if name in after}}
    return {**old, "value": merged} if rule.in_value else merged


def _unfilled(kind: str, held: dict[str, Any]) -> bool:
    """A document HR asked the person for, which they have not sent yet."""
    if kind == "document":
        return held.get("status") == "missing"
    return not held.get("fileKey") and not held.get("body")


async def _check_personal(
    db: Db,
    actor: Actor,
    kind: str,
    data: dict[str, Any],
    subject: str,
    existing: HrRecord | None,
) -> dict[str, Any]:
    """The record to store for this save by someone who is not HR, or a refusal."""
    rule = RULES[kind]
    me = await _me(db, actor)
    if me is None:
        raise ApiError("no_employee_record", "Ask HR to add your employee record first.", 403)
    reports = await _reports(db, actor, me)
    owner = existing.subject if existing else subject
    if subject != owner:
        raise ApiError("hr_forbidden", "A record cannot move to another person.", 403)
    status = _fields(rule, data).get("status")
    if existing is None:
        allowed_values: dict[str, tuple[str | int | None, ...]] | None
        if owner == me:
            allowed_values = rule.asker_creates
        elif owner in reports:
            allowed_values = rule.decider_creates
        else:
            allowed_values = None
        if allowed_values is None:
            raise ApiError("hr_forbidden", "Only HR can add this.", 403)
        for name, values in allowed_values.items():
            if _fields(rule, data).get(name) not in values:
                starts = " or ".join(str(value) for value in values)
                raise ApiError("hr_status", f"A new record's {name} starts as {starts}.", 422)
        if kind == "career":
            data = await _with_current_pay(db, actor, data, owner)
        return data
    old = existing.data
    old_status = _fields(rule, old).get("status")
    if owner == me and kind != "career":
        allowed = rule.asker_fields
        if kind == "onboarding" and old.get("ownerRole") != "employee":
            allowed = ()
        if rule.asker_while is not None and (
            old_status not in rule.asker_while or status not in rule.asker_while
        ):
            allowed = ()
        if rule.asker_fills and _unfilled(kind, _fields(rule, old)):
            allowed = (*allowed, *rule.asker_fills)
        if not allowed:
            raise ApiError("hr_forbidden", "You cannot change this now; ask HR.", 403)
        return _merge(rule, old, data, allowed)
    if owner in reports or me in existing.approvers:
        allowed = rule.decider_fields
        if kind == "onboarding" and old.get("ownerRole") != "manager":
            allowed = ()
        if rule.decider_while is not None and old_status not in rule.decider_while:
            allowed = ()
        if not allowed:
            raise ApiError("hr_forbidden", "Only HR can change this.", 403)
        if rule.decider_statuses and status != old_status and status not in rule.decider_statuses:
            raise ApiError("hr_status", "Only HR can set that status.", 403)
        return _merge(rule, old, data, allowed)
    raise ApiError("hr_forbidden", "You cannot change this record.", 403)


async def _with_current_pay(
    db: Db, actor: Actor, data: dict[str, Any], employee: str
) -> dict[str, Any]:
    """A manager proposing a change cannot see current pay, so the server records it."""
    record = await db.scalar(
        select(HrRecord.data).where(
            HrRecord.tenant_id == actor.session.tenant_id,
            HrRecord.kind == "employee",
            HrRecord.key == employee,
        )
    )
    before = dict(data.get("before") or {})
    before["salaryMonthly"] = (record or {}).get("salaryMonthly", 0)
    return {**data, "before": before}


async def _log_entry(
    db: Db, actor: Actor, key: str, data: dict[str, Any], existing: HrRecord | None
) -> dict[str, Any]:
    """An entry of the HR log as the server writes it. Everyone's steps are logged, so anyone adds
    one, but who did it and when are the server's, never the screen's; nobody, HR included,
    changes one, and only HR reads them."""
    if existing is not None:
        raise ApiError("hr_forbidden", "The HR log cannot be changed.", 403)
    step = str(data.get("action", ""))
    if not LOG_STEP.match(step):
        raise ApiError("hr_log_step", "An HR log entry names its step.", 422)
    record_id = str(data.get("recordId", ""))[:80]
    me = await _me(db, actor)
    if not _has(actor, FULL):
        about = await db.scalar(
            select(HrRecord).where(
                HrRecord.tenant_id == actor.session.tenant_id,
                HrRecord.kind.in_(tuple(TRAIL_SUBJECTS)),
                HrRecord.key == record_id,
            )
        )
        if (
            about is not None
            and about.subject != me
            and me not in about.approvers
            and about.subject not in await _reports(db, actor, me)
        ):
            raise ApiError("hr_forbidden", "You cannot log a step on someone else's record.", 403)
    return {
        "id": key,
        "recordId": record_id,
        "action": step,
        "reason": str(data.get("reason", ""))[:500],
        "actorId": me or f"user-{actor.user.id}",
        "actorName": actor.user.name,
        "at": datetime.now(UTC).isoformat(),
    }


async def _check_write(
    db: Db,
    actor: Actor,
    kind: str,
    data: dict[str, Any],
    subject: str,
    existing: HrRecord | None,
) -> bool:
    """Refuses a save this person may not make. True when they are deciding someone's request."""
    if kind == "employee":
        raise ApiError("hr_forbidden", "Only HR can add or change employee records.", 403)
    if kind == LOG:
        return False
    if kind not in SELF_SERVICE:
        raise ApiError("hr_forbidden", "Only HR can change this.", 403)
    me = await _me(db, actor)
    if me is None:
        raise ApiError("no_employee_record", "Ask HR to add your employee record first.", 403)
    reports = await _reports(db, actor, me)
    if kind == "leave":
        if existing is None:
            if subject != me:
                raise ApiError("hr_forbidden", "You can only ask for leave for yourself.", 403)
            if data.get("status") != "pending":
                raise ApiError("leave_pending", "A new leave request starts as pending.", 422)
            return False
        if existing.subject != me and (me in existing.approvers or existing.subject in reports):
            return True
        if existing.subject == me:
            # While it waits, the asker may change or withdraw it (the screens mark that rejected).
            if existing.data.get("status") not in PENDING or data.get("status") not in (
                *PENDING,
                "rejected",
            ):
                raise ApiError(
                    "leave_decided", "This request has been decided; ask HR to change it.", 409
                )
            if subject != me:
                raise ApiError("hr_forbidden", "You can only change your own request.", 403)
            return False
        raise ApiError("hr_forbidden", "You cannot change this request.", 403)
    # attendance
    owner = existing.subject if existing else subject
    if subject != owner:
        raise ApiError("hr_forbidden", "Attendance cannot move to another person.", 403)
    if owner in reports or (owner == me and _near_today(data.get("date"))):
        return False
    raise ApiError(
        "hr_forbidden", "You can record your own attendance for today; ask your manager.", 403
    )


async def delete(db: Db, actor: Actor, kind: str, key: str) -> None:
    if kind == LOG:
        raise ApiError("hr_forbidden", "Nobody can delete from the HR log.", 403)
    row = await db.scalar(
        select(HrRecord).where(
            HrRecord.tenant_id == actor.session.tenant_id,
            HrRecord.kind == kind,
            HrRecord.key == key,
        )
    )
    if not _has(actor, FULL):
        # Someone may withdraw their own request while it waits; anything else is HR's.
        rule = RULES.get(kind)
        mine = row is not None and row.subject == await _me(db, actor)
        waiting = (
            row is not None and rule is not None and row.data.get("status") in rule.asker_withdraws
        )
        if not (mine and waiting):
            raise ApiError("hr_forbidden", "Only HR can delete HR records.", 403)
    if kind == runs.KIND:
        raise ApiError("payroll_steps", "A month's payroll cannot be deleted.", 403)
    if row is not None:
        from janus_api.hr import files

        await files.delete_for(db, actor.session.tenant_id, kind, key)
        await db.delete(row)
        await db.flush()


async def seed(db: Db, actor: Actor, body: schemas.BatchIn) -> schemas.RecordsOut:
    """The first upload: what an HR admin's browser held before HR moved to the server."""
    if not _has(actor, FULL):
        raise ApiError("hr_forbidden", "Only HR can upload HR records.", 403)
    tenant_id = actor.session.tenant_id
    # A kind is uploaded only while the server has none of it, so a record HR deleted cannot come
    # back from an old browser. Settings are one record each, so each one is checked on its own.
    present = set(
        (
            await db.scalars(
                select(HrRecord.kind).where(HrRecord.tenant_id == tenant_id).distinct()
            )
        ).all()
    )
    settings = set(
        (
            await db.scalars(
                select(HrRecord.key).where(
                    HrRecord.tenant_id == tenant_id, HrRecord.kind == "config"
                )
            )
        ).all()
    )
    seen: set[tuple[str, str]] = set()
    # Records that hang off another (receipts, document extras) go after it, to find its employee.
    ordered = sorted(body.records.items(), key=lambda pair: pair[0] in PARENT)
    for kind, items in ordered:
        # Payroll months are only ever made by running payroll here.
        if kind not in SCOPES or kind == runs.KIND or (kind in present and kind != "config"):
            continue
        for item in items:
            key = item.get("id")
            if not isinstance(key, str) or not key or len(key) > 80 or (kind, key) in seen:
                continue
            if kind == "config" and key in settings:
                continue
            seen.add((kind, key))
            if kind == LOG:
                # From a browser, from before the server kept the log: marked with who uploaded it,
                # since nobody can check what it says.
                item = {**item, "uploadedBy": actor.user.name}
            try:
                subject = await _subject_of(db, tenant_id, kind, key, item)
            except ApiError:
                continue
            db.add(
                HrRecord(
                    tenant_id=tenant_id,
                    kind=kind,
                    key=key,
                    subject=subject,
                    approvers=_approvers(kind, item),
                    data=item,
                    version=1,
                    updated_by=actor.user.id,
                )
            )
        await db.flush()
    await db.flush()
    return await list_records(db, actor)


# ---- The monthly payroll run, for Finance and the Portfolio --------------------------------

PayslipLine = payroll.Line


async def payroll_lines(db: Db, tenant_id: int, month: date) -> tuple[list[PayslipLine], bool]:
    """The month's payslips (the caller is in the company's context): the ones kept when the month
    was run, or else as they would be run now. Also says whether they were kept."""
    kept = await payroll.stored(db, tenant_id, month)
    if kept:
        return [payroll.line_of(row) for row in kept], True
    return [payroll.line_of(item) for item in await payroll.preview(db, tenant_id, month)], False


async def run_payroll(db: Db, tenant_id: int, month: date, user_id: int) -> list[PayslipLine]:
    """Runs the month once and keeps its payslips; asking again returns the same ones."""
    return await runs.run_now(db, tenant_id, month, user_id)


# ---- Equipment requests, for IT ------------------------------------------------------------

WITH_IT = ("manager_approved", "it_processing", "issued")


async def asset_requests(db: Db, tenant_id: int) -> list[schemas.AssetRequestOut]:
    """The equipment requests HR or a manager approved, for IT to issue: newest first."""
    rows = (
        await db.scalars(
            select(HrRecord)
            .where(
                HrRecord.tenant_id == tenant_id,
                HrRecord.kind == "asset_request",
                HrRecord.data["status"].astext.in_(WITH_IT),
            )
            .order_by(HrRecord.id.desc())
            .limit(200)
        )
    ).all()
    return [_request_out(row) for row in rows]


def _request_out(row: HrRecord) -> schemas.AssetRequestOut:
    return schemas.AssetRequestOut(
        id=row.key,
        employeeName=str(row.data.get("employeeName") or row.subject),
        category=str(row.data.get("category") or "other"),
        reason=str(row.data.get("reason") or ""),
        urgency=str(row.data.get("urgency") or "normal"),
        status=str(row.data.get("status")),
        requestedAt=str(row.data.get("requestedAt") or ""),
    )


async def move_asset_request(
    db: Db, actor: Actor, key: str, status: str
) -> schemas.AssetRequestOut:
    row = await db.scalar(
        select(HrRecord)
        .where(
            HrRecord.tenant_id == actor.session.tenant_id,
            HrRecord.kind == "asset_request",
            HrRecord.key == key,
        )
        .with_for_update()
    )
    if row is None or row.data.get("status") not in WITH_IT:
        raise ApiError("not_found", "This request is not with IT.", 404)
    if WITH_IT.index(status) <= WITH_IT.index(str(row.data["status"])):
        raise ApiError("request_moved", "This request has moved on. See it again.", 409)
    row.data = {**row.data, "status": status}
    row.version += 1
    row.updated_by = actor.user.id
    row.updated_at = datetime.now(UTC)
    await db.flush()
    return _request_out(row)


async def my_assets(db: Db, actor: Actor) -> list[schemas.MyAssetOut]:
    """The equipment IT's register says is with this person, matched by their name on record."""
    tenant_id = actor.session.tenant_id
    name = await db.scalar(
        select(HrRecord.data["name"].astext).where(
            HrRecord.tenant_id == tenant_id,
            HrRecord.kind == "employee",
            HrRecord.key == (await _me(db, actor) or ""),
        )
    )
    names = {value for value in (name, actor.user.name) if value}
    return [
        schemas.MyAssetOut(
            id=str(item.get("id")),
            name=str(item.get("name") or ""),
            category=str(item.get("kind") or ""),
            serial=str(item.get("serial") or ""),
        )
        for item in await state.assets_with(db, tenant_id, names)
    ]
