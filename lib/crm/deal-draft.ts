/**
 * What someone typed on a deal and has not saved, kept in this browser tab until they save or
 * discard it, so opening another page (or Go to, or Back) never loses it. Only the fields they
 * changed are kept, per person and deal.
 */
export type DealDraft = Record<string, string>;

const keyOf = (userId: string, dealId: string, part: "form" | "note") => `janus:deal-draft:${part}:${userId}:${dealId}`;

export function readDraft(userId: string, dealId: string, part: "form" | "note"): DealDraft | null {
  if (typeof window === "undefined") return null;
  try {
    const kept: unknown = JSON.parse(window.sessionStorage.getItem(keyOf(userId, dealId, part)) ?? "null");
    if (!kept || typeof kept !== "object") return null;
    const fields = Object.entries(kept).filter((entry): entry is [string, string] => typeof entry[1] === "string");
    return fields.length ? Object.fromEntries(fields) : null;
  } catch {
    return null;
  }
}

/** Keeps the draft; an empty one is removed. */
export function keepDraft(userId: string, dealId: string, part: "form" | "note", draft: DealDraft | null): void {
  try {
    const key = keyOf(userId, dealId, part);
    if (draft && Object.keys(draft).length) window.sessionStorage.setItem(key, JSON.stringify(draft));
    else window.sessionStorage.removeItem(key);
  } catch {
    // A browser that keeps nothing (private mode, full): the page works as before.
  }
}

/** The fields whose value differs from the saved deal's; amounts are compared as numbers. */
export function changedFields(saved: DealDraft, now: DealDraft): DealDraft {
  const same = (key: string) => key === "amount" ? Number(saved[key] || 0) === Number(now[key] || 0) : (saved[key] ?? "") === now[key];
  return Object.fromEntries(Object.entries(now).filter(([key]) => !same(key)));
}
