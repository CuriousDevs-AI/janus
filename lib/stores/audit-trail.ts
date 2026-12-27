/**
 * Shared audit trail for the workspace stores (plan §8.6). Every money, stock, approval and access
 * change appends one entry with the acting user and the date. The newest entries come first and the
 * list is capped, so a long-running preview cannot grow without limit.
 */

export const TRAIL_LIMIT = 200;

export type TrailModule = "finance" | "operations" | "projects" | "support" | "it";

export interface TrailEntry {
  id: string;
  module: TrailModule;
  /** The business date the change belongs to (YYYY-MM-DD). */
  at: string;
  /** When the change was made (ISO time), so entries on the same day keep their order. */
  ts: string;
  by: string;
  text: string;
}

export function trailEntry(module: TrailModule, at: string, by: string, text: string): TrailEntry {
  const now = new Date();
  return { id: `trail-${module}-${now.getTime()}-${Math.random().toString(36).slice(2, 7)}`, module, at, ts: now.toISOString(), by, text };
}

/** Up to 29 October 2026 real accounts showed demo records too, so what a line from then is about may not be real. */
const REAL_FROM = "2026-10-30";
/** The saved lines a workspace shows. The older ones stay saved. */
export const realLines = (trail: TrailEntry[]) => trail.filter((entry) => (entry.ts ?? "") >= REAL_FROM);

/** Prepend an entry and keep the list within the cap. */
export function withTrail(trail: TrailEntry[], entry: TrailEntry): TrailEntry[] {
  return [entry, ...trail].slice(0, TRAIL_LIMIT);
}
