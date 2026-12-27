import { realLines, type TrailEntry } from "@/lib/stores/audit-trail";

/**
 * Keeps the server's copy of these fields when a saved browser copy loads. Saved state loads after the
 * page starts, so without this a stale copy could replace what the server just returned. The audit trail
 * is kept only in the saved copy, so it is shown from there.
 */
export function mergeServerOwned<S extends object>(keys: (keyof S)[]) {
  return (persisted: unknown, current: S): S => {
    const next = { ...current, ...(persisted as Partial<S>) };
    for (const key of keys) next[key] = current[key];
    const { trail } = next as { trail?: TrailEntry[] };
    return Array.isArray(trail) ? { ...next, trail: realLines(trail) } : next;
  };
}
