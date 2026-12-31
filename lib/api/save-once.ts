"use client";

import { api } from "@/lib/api/client";

/**
 * One press is one record. While a save is on its way a second press of the same save joins it, and a
 * save that failed keeps its Idempotency-Key, so pressing again replays it and the server books it once.
 * The key is dropped once the server has the record and the screen shows it; the next save is a new one.
 */
const saves = new Map<string, { key: string; running: Promise<unknown> | null }>();

/**
 * Sends `body` to `path`. `done` shows the saved record, once however often the button was pressed.
 * `key` names what is saved when it may be saved only once, on any screen (one quotation's invoice).
 * `prefix` is for records whose own key the browser gives (`po-…`): it stays the same on a replay too.
 */
export function saveOnce<Row>(path: string, body: Record<string, unknown>, done: (row: Row) => void | Promise<void>, { key = crypto.randomUUID(), prefix }: { key?: string; prefix?: string } = {}): Promise<Row> {
  const id = `${path}\n${JSON.stringify(body)}`;
  const save = saves.get(id) ?? { key, running: null };
  saves.set(id, save);
  save.running ??= api<Row>(path, {
    method: "POST",
    headers: { "Idempotency-Key": save.key },
    body: JSON.stringify(prefix ? { key: `${prefix}-${save.key}`, ...body } : body),
  })
    .then(async (row) => {
      await done(row);
      saves.delete(id);
      return row;
    })
    .finally(() => { save.running = null; });
  return save.running as Promise<Row>;
}

const running = new Map<string, Promise<unknown>>();

/** For saves the server cannot recognise as repeats: a second press while one is on its way joins it. */
export function joinSave<Result>(id: string, save: () => Promise<Result>): Promise<Result> {
  const current = running.get(id) ?? save().finally(() => running.delete(id));
  running.set(id, current);
  return current as Promise<Result>;
}
