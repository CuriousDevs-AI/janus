import { TRAIL_LIMIT, type TrailEntry } from "@/lib/stores/audit-trail";
import { renumbered } from "@/lib/stores/numbering";

/**
 * Puts one browser's changes on top of what someone else saved to the same workspace store
 * meanwhile. A change is told from an old copy by comparing with the copy the changes were made on:
 * records changed on one side only keep that change, and one changed on both sides stays as the
 * server has it and is reported (`clash`), so the person can be told. A new record whose number
 * someone else took first gets the next one (`renumberings`), also in this browser's own trail lines
 * about it.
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
  "janus.it.v1": ["changes", "softwareRequests", "itPolicies"],
};

/** Lists whose numbers this browser gives (lib/stores/numbering.ts); every other number is the server's. */
const NUMBERED: Record<string, string[]> = {
  "janus.finance.v1": ["quotations", "paymentVouchers", "receiptVouchers", "contraEntries", "debitNotes", "journalEntries"],
  "janus.it.v1": ["incidents", "helpdesk", "problems"],
};

/** Lists that hold one record per `of`: a second one, made on an old copy, is refused and the person told why. */
const ONE_PER: Record<string, Record<string, { of: (row: Row) => unknown; why: (row: Row) => string }>> = {
  "janus.renewals.v1": { renewals: { of: (row) => row.customerId, why: (row) => `${row.customerName} already has a renewal, so the second one was not added.` } },
  "janus.finance.v1": {
    journalEntries: { of: (row) => row.reversalOf, why: () => "Someone else just reversed that journal entry, so yours was not added." },
    eInvoiceStatuses: { of: (row) => row.recordedBy && row.irn, why: () => "This IRN was just recorded on another invoice, so yours was not saved." },
    tdsDeposits: {
      of: (row) => [row.month, row.section, row.depositDate, row.bsrCode, row.challanNo].join("|"),
      why: (row) => `Challan ${row.challanNo} was just recorded for ${row.month}, ${row.section} by someone else, so yours was not added.`,
    },
  },
};

/** The words that together name a record in its trail lines (recordEInvoice and recordTdsDeposit in finance-store.ts). */
function namesOf(row: Row): string[] {
  const words = row.challanNo ? [row.month, row.section, row.bsrCode, row.challanNo] : [typeof row.irn === "string" ? `${row.irn.slice(0, 12)}…` : row.ewayBillNo ?? row.number];
  return wordsOf(words.filter((word) => typeof word === "string").join(" "));
}
const wordsOf = (text: string) => text.split(/[\s,;:()]+/).filter(Boolean);

/** Lists that are only ever added to, newest first, with how many lines each keeps. */
const LOGS: Record<string, number> = { trail: TRAIL_LIMIT, log: Infinity };

/** A record's new number, and the texts of the trail lines that name it, by line id. */
export interface Renumbering { id: string; from: string; to: string; lines: Record<string, string> }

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

/** No line of either side is dropped: newest first, within the cap. */
function mergeTrail(mine: unknown[], theirs: unknown[], cap: number): unknown[] {
  const ids = new Set(theirs.map((line) => (line as TrailEntry).id));
  const added = mine.filter((line) => !ids.has((line as TrailEntry).id));
  if (!added.length) return theirs;
  const when = (line: unknown) => (line as TrailEntry).ts ?? "";
  return [...added, ...theirs].sort((a, b) => when(b).localeCompare(when(a))).slice(0, cap);
}

/** A copy (or a store's state) with the new numbers put in. */
export function withNumbers<T extends object>(copy: T, changes: Renumbering[]): T {
  if (!changes.length) return copy;
  const row = (value: unknown) => {
    if (!isRow(value)) return value;
    const change = changes.find((c) => (c.id === value.id && c.from === value.number) || c.lines[value.id as string]);
    return !change ? value : change.id === value.id ? { ...value, number: change.to } : { ...value, text: change.lines[value.id as string] };
  };
  return Object.fromEntries(Object.entries(copy).map(([key, value]) => [key, Array.isArray(value) ? value.map(row) : key === "state" && isRow(value) ? withNumbers(value, changes) : value])) as T;
}

/**
 * One browser's changes without what it did not change, so that what waits for a person who is signed out
 * is not a second copy of the company's records. Merging them gives the same as merging the whole
 * copies. A list whose rows were moved, or added in the middle, is kept whole; of any other the first
 * unchanged row stays, as it says at which end the new rows were put.
 */
export function changesOnly(base: StoreCopy, mine: Row): { base: StoreCopy; mine: Row } {
  if (!base) return { base, mine };
  const [was, ours]: Row[] = [{ ...base }, { ...mine }];
  for (const key of Object.keys(ours)) {
    const [before, here] = [base[key], mine[key]];
    if (key === "state" && isRow(before) && isRow(here)) {
      const inner = changesOnly(before, here);
      [was[key], ours[key]] = [inner.base, inner.mine];
    } else if (typeof here === "object" && same(before, here)) {
      delete was[key];
      delete ours[key];
    } else if (Array.isArray(before) && Array.isArray(here)) {
      const [old, now] = [keyed(key, before), keyed(key, here)];
      if (!old || !now) continue;
      const order = [...now.keys()];
      const first = order.findIndex((row) => old.has(row));
      const added = order.filter((row) => !old.has(row));
      const above = added.filter((row) => order.indexOf(row) < first);
      const rebuilt = [...above, ...[...old.keys()].filter((row) => now.has(row)), ...added.filter((row) => !above.includes(row))];
      if (!same(rebuilt, order)) continue;
      const kept = ([row]: [string, unknown]) => row === order[first] || !old.has(row) || !now.has(row) || !same(old.get(row), now.get(row));
      was[key] = [...old].filter(kept).map(([, value]) => value);
      ours[key] = [...now].filter(kept).map(([, value]) => value);
    }
  }
  return { base: was, mine: ours };
}

/** The tickets a person's browser has something of its own about: one without a conversation is wholly the server's (lib/support/ticket-records.ts). */
const ownTickets = (tickets: unknown) => (Array.isArray(tickets) ? tickets.filter((ticket) => !isRow(ticket) || ticket.conversationId) : tickets);

/** Whether two copies differ only in what every browser fills from its own API. */
export function onlyMirrored(store: string, base: StoreCopy, mine: StoreCopy): boolean {
  const [was, ours] = [base, mine].map((copy) => (isRow(copy?.state) ? copy.state : {}));
  return Object.keys(ours).every((key) => MIRRORED[store]?.includes(key) || same(was[key], ours[key])
    || (store === "janus.crm-records.v1" && key === "tickets" && same(ownTickets(was[key] ?? []), ownTickets(ours[key]))));
}

/** `refused` says why a second record was not added. */
export interface Merged { data: Row; changed: boolean; clash: boolean; renumberings: Renumbering[]; refused: string[] }

export function mergeCopies(store: string, base: StoreCopy, mine: Row, server: StoreCopy): Merged {
  const renumberings: Renumbering[] = [];
  const refused: string[] = [];
  if (!server) return { data: mine, changed: true, clash: false, renumberings, refused };
  const theirs = unerased(server, mine) as Row;
  let clash = false;
  /** The names of records whose change here was not taken. */
  const lost: string[][] = [];
  const lose = (row: unknown) => { if (isRow(row) && namesOf(row).length) lost.push(namesOf(row)); };

  /** One value or record: whoever changed it wins; the server's when both did. */
  const pick = (was: unknown, ours: unknown, now: unknown) => {
    if (same(ours, now) || same(ours, was)) return now;
    if (same(now, was)) return ours;
    clash = true;
    lose(ours);
    return now;
  };
  const list = (name: string, was: unknown[], ours: unknown[], now: unknown[]) => {
    const [before, here, there] = [was, ours, now].map((rows) => keyed(name, rows));
    if (!before || !here || !there) return pick(was, ours, now);
    const one = ONE_PER[store]?.[name];
    const holder = new Map(one ? now.filter(isRow).filter(one.of).map((row) => [one.of(row), rowKey(name, row)]) : []);
    /** Whether another record of the server's already is the one there may be. */
    const second = (row: unknown): row is Row => Boolean(one && isRow(row) && one.of(row)) && (holder.get(one!.of(row as Row)) ?? rowKey(name, row)) !== rowKey(name, row);
    const refuse = (row: Row) => { refused.push(one!.why(row)); lose(row); };
    const kept = [...there].map(([key, row]) => {
      const ours = here.get(key);
      if (second(ours) && !same(ours, before.get(key)) && !same(ours, row)) {
        refuse(ours);
        return row;
      }
      // Our own new record, saved before under its new number: the answer to that save was lost.
      const moved = NUMBERED[store]?.includes(name) && !before.has(key) && isRow(ours) && isRow(row) && ours.number !== row.number && same({ ...ours, number: row.number }, row);
      if (moved) renumberings.push({ id: String(row.id), from: String(ours.number), to: String(row.number), lines: {} });
      return moved ? row : pick(before.get(key), ours, row);
    });
    // Rows only this browser has: new here, or removed by someone else (then only a change made here is a clash).
    const only = [...here].filter(([key]) => !there.has(key));
    // New rows stay at the end of the list they were put at.
    const top = [...here.keys()].findIndex((key) => there.has(key));
    const fresh = only.map(([, row]) => row).filter((row): row is Row => isRow(row) && !before.has(rowKey(name, row)));
    // A row that will be refused needs no new number.
    const refusable = new Set(fresh.filter(second));
    const news = new Map<unknown, unknown>();
    if (NUMBERED[store]?.includes(name)) {
      const rows = [...now, ...fresh].filter(isRow);
      const taken = new Set(now.filter(isRow).map((row) => row.number));
      for (const row of fresh.filter((row) => taken.has(row.number) && !refusable.has(row)).sort((a, b) => String(a.number).localeCompare(String(b.number)))) {
        const change = { id: String(row.id), from: String(row.number), to: renumbered(String(row.number), rows), lines: {} };
        rows.push({ number: change.to });
        renumberings.push(change);
        news.set(row, { ...row, number: change.to });
      }
    }
    for (const row of refusable) {
      refuse(row);
      news.set(row, undefined);
    }
    const added = (rows: typeof only) => rows.map(([key, row]) => (news.has(row) ? news.get(row) : pick(before.get(key), row, undefined)));
    const above = new Set([...here.keys()].slice(0, Math.max(0, top)));
    return [...added(only.filter(([key]) => above.has(key))), ...kept, ...added(only.filter(([key]) => !above.has(key)))].filter((row) => row !== undefined);
  };
  const field = (name: string, was: unknown, ours: unknown, now: unknown) => {
    if (LOGS[name] && Array.isArray(ours) && Array.isArray(now)) return mergeTrail(ours, now, LOGS[name]);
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
  // This browser's new trail lines about a renumbered record say its new number, and the first one;
  // those about a record someone else had changed first say that the change was not saved. (One left
  // out would come back with the next save.)
  const [ours, before, there] = [mine, base, theirs].map((copy) => (isRow(copy?.state) ? copy.state : copy ?? {}));
  for (const name of Object.keys(LOGS)) {
    const lines = (copy: Row) => (Array.isArray(copy[name]) ? (copy[name] as TrailEntry[]) : []);
    const old = new Set([...lines(before), ...lines(there)].map((line) => line.id));
    for (const line of lines(ours).filter(({ id }) => !old.has(id))) {
      const change = renumberings.find(({ from }) => new RegExp(`\\b${from}\\b`).test(line.text));
      if (change) change.lines[line.id] = `${line.text.replaceAll(change.from, change.to)} (first numbered ${change.from})`;
    }
    if (!lost.length) continue;
    const names = (text: string) => {
      const words = new Set(wordsOf(text));
      return lost.some((name) => name.every((word) => words.has(word)));
    };
    const holder = isRow(data.state) ? data.state : data;
    if (Array.isArray(holder[name])) holder[name] = (holder[name] as TrailEntry[]).map((line) => (!old.has(line.id) && names(line.text) ? { ...line, text: `Not saved, as someone else had changed it first: ${line.text}` } : line));
  }
  const saved = withNumbers(data, renumberings);
  return { data: saved, changed: !same(saved, theirs), clash, renumberings, refused };
}
