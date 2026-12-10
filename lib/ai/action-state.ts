/**
 * "AI that acts" in CRM & Sales: Janus proposes a change as a card and nothing changes until the
 * person approves it. This file holds the card's types and its state machine as plain functions
 * (no React, no imports), so `node --test lib/ai/action-state.test.mjs` can check it.
 *
 * The shapes match the backend's ActionOut (/v1/ai/actions, camelCase JSON).
 */

export type ActionKind = "create_task" | "log_activity" | "create_lead" | "move_deal_stage" | "move_lead_stage" | "assign_lead" | "update_lead";
export type ActionStatus = "proposed" | "approved" | "rejected" | "done" | "failed" | "expired";
export type EditableType = "text" | "datetime" | "select" | "person" | "stage";
export type FieldValue = string | number | null;

export interface ActionField { label: string; value: string }
export interface ActionOption { value: string | number; label: string }
export interface ActionEditable { name: string; label: string; type: EditableType; value: FieldValue; options?: ActionOption[] }
export interface ActionResult { recordKind: string; recordId: string | number; href: string; label: string }

/** One proposed change, as the server keeps it. Its id is text, like every id the API sends. */
export interface ActionOut {
  id: string;
  kind: ActionKind | string;
  summary: string;
  fields: ActionField[];
  status: ActionStatus;
  source: "rules" | "ai";
  result?: ActionResult | null;
  error?: string | null;
  createdAt: string;
  expiresAt: string;
  editable: ActionEditable[];
}

/** "Which Sharma?" with the records it could be; a chip sends `value` as the next ask. */
export interface ActionNeeds { question: string; choices: { label: string; value: string }[] }

/** What the card shows. "working" is an approval the server is still carrying out. */
export type CardView = "proposed" | "working" | "saved" | "failed" | "cancelled" | "expired";

/** What the card shows for an action at `now` (ms). A proposal past its expiry is expired. */
export function viewOf(action: ActionOut, now: number): CardView {
  switch (action.status) {
    case "done": return "saved";
    case "failed": return "failed";
    case "rejected": return "cancelled";
    case "expired": return "expired";
    case "approved": return "working";
    default: {
      const expires = Date.parse(action.expiresAt);
      return Number.isFinite(expires) && expires <= now ? "expired" : "proposed";
    }
  }
}

/** Whether Approve, Edit and Cancel are offered. */
export function canDecide(view: CardView): boolean {
  return view === "proposed";
}

/** A request's outcome: the action the server returned, or the error it gave. */
export type Reply = { ok: true; action: ActionOut } | { ok: false; status: number; code?: string; message: string };

/** The card after an approve or cancel request: the action to show, and a line to show under it. */
export interface Outcome { action: ActionOut; notice?: string; keepEditing?: boolean }

/**
 * The next state after POST /ai/actions/{id}/approve or /reject.
 * - 2xx: the server's action, whatever it says (done, failed with its error, rejected).
 * - 409: the proposal can no longer be decided: cancelled when the server says it was rejected,
 *   else expired.
 * - 404: it is gone (or never was the person's); shown as failed, nothing was changed.
 * - 400/422 on approve: the edits were refused; the card stays open for editing with the reason.
 * - anything else (network, 5xx): nothing is known to have changed; the card stays as it was, with
 *   the reason, so the person can try again.
 */
export function afterDecision(action: ActionOut, decision: "approve" | "reject", reply: Reply): Outcome {
  if (reply.ok) return { action: reply.action };
  if (reply.status === 409) {
    const rejected = /reject|cancel/i.test(reply.code ?? "");
    return { action: { ...action, status: rejected ? "rejected" : "expired" } };
  }
  if (reply.status === 404) return { action: { ...action, status: "failed", error: "This proposal is no longer available. Ask Janus again." } };
  if (decision === "approve" && (reply.status === 400 || reply.status === 422)) return { action, notice: reply.message, keepEditing: true };
  return { action, notice: reply.message || "Could not reach Janus. Nothing was changed. Try again." };
}

/** The word for what was made, for "Saved · Open task →". */
export function recordNoun(recordKind: string | undefined): string {
  const kind = (recordKind ?? "").toLowerCase();
  if (["activity", "task", "follow_up", "followup"].includes(kind)) return "task";
  if (kind === "note") return "note";
  if (kind === "contact" || kind === "customer") return "customer";
  if (kind === "lead" || kind === "deal") return kind;
  return "record";
}

/** The card's closing line for a finished action. */
export function resultLine(action: ActionOut, view: CardView): string {
  switch (view) {
    case "saved": return "Saved";
    case "failed": return action.error ? `Not saved: ${action.error}` : "Not saved. Nothing was changed.";
    case "cancelled": return "Cancelled. Nothing was changed.";
    case "expired": return "Expired, ask again.";
    case "working": return "Saving…";
    default: return "Not saved yet. Approve to save it.";
  }
}

/** Turns a server value's text into an input's text (used for ISO → datetime-local). */
export type ToInput = (field: ActionEditable, text: string) => string;
const asIs: ToInput = (_field, text) => text;

/** The inputs' starting values: each editable field's value as the text its input holds. */
export function startValues(editable: ActionEditable[], toInput: ToInput = asIs): Record<string, string> {
  return Object.fromEntries(editable.map((field) => [field.name, field.value === null || field.value === undefined || field.value === "" ? "" : toInput(field, String(field.value))]));
}

/**
 * The edited payload for approve: only the fields the person changed, each in the type the server
 * gave (numbers stay numbers; a cleared field is null). `toServer` turns an input's text into the
 * server's value (datetime-local → ISO in the company's zone); `toInput` is the way back, so an
 * untouched field is never sent. Empty when nothing changed.
 */
export function editedPayload(
  editable: ActionEditable[],
  values: Record<string, string>,
  toServer: (field: ActionEditable, text: string) => FieldValue = (_field, text) => text,
  toInput: ToInput = asIs,
): Record<string, FieldValue> {
  const start = startValues(editable, toInput);
  const payload: Record<string, FieldValue> = {};
  for (const field of editable) {
    const text = (values[field.name] ?? "").trim();
    if (text === start[field.name].trim()) continue;
    if (!text) { payload[field.name] = null; continue; }
    // A person is picked by id; ids and other numbers go back as numbers.
    const numeric = (typeof field.value === "number" || field.type === "person") && /^-?\d+(\.\d+)?$/.test(text);
    payload[field.name] = numeric ? Number(text) : toServer(field, text);
  }
  return payload;
}

/**
 * An action's id as the server sends it (a positive whole number as text), from whatever a saved
 * answer or a reply holds: "67" and 67 both give "67"; anything else gives null.
 */
export function actionId(value: unknown): string | null {
  const text = typeof value === "number" && Number.isSafeInteger(value) ? String(value) : value;
  return typeof text === "string" && /^[1-9]\d*$/.test(text) ? text : null;
}

/** The proposal ids a saved answer keeps (its metadata), in order, without repeats. */
export function savedProposalIds(meta: Record<string, unknown> | null | undefined): string[] {
  const ids: string[] = [];
  const add = (value: unknown) => {
    const id = actionId(value);
    if (id && !ids.includes(id)) ids.push(id);
  };
  const proposals = meta?.proposals;
  if (Array.isArray(proposals)) for (const item of proposals) add(item && typeof item === "object" ? (item as { id?: unknown }).id : item);
  for (const key of ["proposalIds", "proposal_ids"]) {
    const list = meta?.[key];
    if (Array.isArray(list)) list.forEach(add);
  }
  return ids;
}

/** The action snapshots a saved answer keeps, if it kept them whole. */
export function savedProposals(meta: Record<string, unknown> | null | undefined): ActionOut[] {
  const proposals = meta?.proposals;
  if (!Array.isArray(proposals)) return [];
  return proposals.flatMap((item: Partial<ActionOut> | null) => {
    const id = item && typeof item === "object" ? actionId(item.id) : null;
    if (!item || !id || typeof item.summary !== "string") return [];
    return [{ ...item, id, fields: item.fields ?? [], editable: item.editable ?? [] } as ActionOut];
  });
}

/** Actions by their id, the later ones winning. */
const byActionId = (actions: ActionOut[]) => new Map(actions.flatMap((action) => {
  const id = actionId(action.id);
  return id ? [[id, action] as const] : [];
}));

/** Replaces each action with its fresh copy from the server, keeping the order. */
export function mergeActions(current: ActionOut[], fresh: ActionOut[]): ActionOut[] {
  const byId = byActionId(fresh);
  return current.map((action) => {
    const id = actionId(action.id);
    return (id && byId.get(id)) || action;
  });
}

/** The saved answer's actions: the fresh copies for its ids, else its own snapshots. */
export function actionsForIds(ids: string[], snapshots: ActionOut[], fresh: ActionOut[]): ActionOut[] {
  const byId = byActionId([...snapshots, ...fresh]);
  return ids.map((id) => byId.get(id)).filter((action): action is ActionOut => Boolean(action));
}
