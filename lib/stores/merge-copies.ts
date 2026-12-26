import { TRAIL_LIMIT, type TrailEntry } from "@/lib/stores/audit-trail";

/**
 * Puts one browser's changes on top of what someone else saved to the same workspace store
 * meanwhile. A change is told from an old copy by comparing with the copy the changes were made on:
 * records changed on one side only keep that change, and one changed on both sides stays as the
 * server has it and is reported (`clash`), so the person can be told.
 */

type Row = Record<string, unknown>;
export type StoreCopy = Row | null;

/** The field that names a row, for lists whose rows have no id. */
const ROW_KEYS: Record<string, string> = { rates: "person", closures: "projectId", accounts: "code", currencyRates: "code", eInvoiceStatuses: "invoiceId" };

/** Fields every browser fills from their own API; the copy here only mirrors them, so two that differ are no clash. */
const MIRRORED: Record<string, string[]> = {
  "janus.finance.v1": ["invoices", "creditNotes", "budgetLines", "fundRequests", "bills", "expenses", "pettyCashTopUps", "bankEntries", "bankLines", "openingCash", "shareCapital", "closeReviews", "plans"],
  "janus.operations.v1": ["items", "batches", "movements", "adjustments", "dispatches", "returns", "transfers", "counts", "purchaseOrders", "requisitions"],
  "janus.period-lock.v1": ["lockedThrough"],
  "janus.workflow-rules.v1": ["adjustmentApprovalValue", "matchTolerancePercent"],
  "janus.it.v1": ["changes"],
};

/** What the server writes where a customer's details were erased (backend core/person.py). */
const ERASED = "[erased]";

const isRow = (value: unknown): value is Row => Boolean(value) && typeof value === "object" && !Array.isArray(value);

/** A value as text, whatever order its keys are in. */
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (isRow(value)) return `{${Object.keys(value).filter((key) => value[key] !== undefined).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
const same = (a: unknown, b: unknown) => (a === undefined || b === undefined ? a === b : canonical(a) === canonical(b));

/** A row's id, or the field that names it, or its whole text. */
function rowKey(list: string, row: unknown): string {
  const field = ROW_KEYS[list] ?? "id";
  return isRow(row) && typeof row[field] === "string" ? `${field}:${row[field]}` : canonical(row);
}
/** A list's rows by key; null when two rows share one. */
function keyed(list: string, rows: unknown[]): Map<string, unknown> | null {
  const found = new Map(rows.map((row) => [rowKey(list, row), row]));
  return found.size === rows.length ? found : null;
}

/**
 * The server's copy with this browser's words wherever a customer was erased. An erasure is then no
 * change to clash with, and the server, which keeps those texts erased, still learns from the save
 * which words to take out of the rest of it (backend state/privacy.py keep_erased).
 */
function unerased(theirs: unknown, mine: unknown, name = ""): unknown {
  if (typeof theirs === "string") return theirs.includes(ERASED) && typeof mine === "string" ? mine : theirs;
  if (Array.isArray(theirs) && Array.isArray(mine)) {
    const ours = keyed(name, mine);
    return ours ? theirs.map((row) => unerased(row, ours.get(rowKey(name, row)))) : theirs;
  }
  if (isRow(theirs) && isRow(mine)) return Object.fromEntries(Object.entries(theirs).map(([key, value]) => [key, unerased(value, mine[key], key)]));
  return theirs;
}

/** The trail is only ever added to, so no line of either side is dropped: newest first, within its cap. */
function mergeTrail(mine: unknown[], theirs: unknown[]): unknown[] {
  const ids = new Set(theirs.map((line) => (line as TrailEntry).id));
  const added = mine.filter((line) => !ids.has((line as TrailEntry).id));
  if (!added.length) return theirs;
  const when = (line: unknown) => (line as TrailEntry).ts ?? "";
  return [...added, ...theirs].sort((a, b) => when(b).localeCompare(when(a))).slice(0, TRAIL_LIMIT);
}

export function mergeCopies(store: string, base: StoreCopy, mine: Row, server: StoreCopy): { data: Row; changed: boolean; clash: boolean } {
  if (!server) return { data: mine, changed: true, clash: false };
  const theirs = unerased(server, mine) as Row;
  let clash = false;

  /** One value or record: whoever changed it wins; the server's when both did. */
  const pick = (was: unknown, ours: unknown, now: unknown) => {
    if (same(ours, now) || same(ours, was)) return now;
    if (same(now, was)) return ours;
    clash = true;
    return now;
  };
  const list = (name: string, was: unknown[], ours: unknown[], now: unknown[]) => {
    const [before, here, there] = [was, ours, now].map((rows) => keyed(name, rows));
    if (!before || !here || !there) return pick(was, ours, now);
    const kept = [...there].map(([key, row]) => pick(before.get(key), here.get(key), row));
    // Rows only this browser has: new here, or removed by someone else (then only a change made here is a clash).
    const only = [...here].filter(([key]) => !there.has(key));
    // New rows stay at the end of the list they were put at.
    const top = [...here.keys()].findIndex((key) => there.has(key));
    const added = (rows: typeof only) => rows.map(([key, row]) => pick(before.get(key), row, undefined));
    const above = new Set([...here.keys()].slice(0, Math.max(0, top)));
    return [...added(only.filter(([key]) => above.has(key))), ...kept, ...added(only.filter(([key]) => !above.has(key)))].filter((row) => row !== undefined);
  };
  const field = (name: string, was: unknown, ours: unknown, now: unknown) => {
    if (name === "trail" && Array.isArray(ours) && Array.isArray(now)) return mergeTrail(ours, now);
    if (same(now, was)) return ours;
    if (MIRRORED[store]?.includes(name)) return now;
    return Array.isArray(ours) && Array.isArray(now) ? list(name, Array.isArray(was) ? was : [], ours, now) : pick(was, ours, now);
  };
  const fields = (was: Row, ours: Row, now: Row, nested: boolean): Row => Object.fromEntries(
    [...new Set([...Object.keys(now), ...Object.keys(ours)])]
      .map((key) => [key, nested && key === "state" && isRow(ours[key]) && isRow(now[key]) ? fields(isRow(was[key]) ? was[key] : {}, ours[key], now[key], false) : field(key, was[key], ours[key], now[key])])
      .filter(([, value]) => value !== undefined),
  );
  const data = fields(base ?? {}, mine, theirs, true);
  return { data, changed: !same(data, theirs), clash };
}
