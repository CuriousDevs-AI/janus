// Run with: node --test lib/ai/action-state.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { actionsForIds, afterDecision, canDecide, editedPayload, mergeActions, recordNoun, resultLine, savedProposalIds, savedProposals, startValues, viewOf } from "./action-state.ts";

const NOW = Date.parse("2026-11-30T06:00:00Z");
const action = (over = {}) => ({
  id: "7", kind: "create_task", summary: "Call task for Ramesh Sharma, tomorrow 11:00 am",
  fields: [{ label: "Lead", value: "Ramesh Sharma" }, { label: "When", value: "Tomorrow, 11:00 am" }],
  status: "proposed", source: "rules", createdAt: "2026-11-30T05:00:00Z", expiresAt: "2026-12-01T05:00:00Z",
  editable: [
    { name: "title", label: "Title", type: "text", value: "Call Ramesh Sharma" },
    { name: "due_at", label: "When", type: "datetime", value: "2026-12-01T05:30:00Z" },
    { name: "owner_id", label: "Owner", type: "person", value: 3 },
    { name: "kind", label: "Kind", type: "select", value: "call", options: [{ value: "call", label: "Call" }, { value: "meeting", label: "Meeting" }] },
  ],
  ...over,
});

test("each server status maps to one card view", () => {
  assert.equal(viewOf(action(), NOW), "proposed");
  assert.equal(viewOf(action({ status: "done" }), NOW), "saved");
  assert.equal(viewOf(action({ status: "failed" }), NOW), "failed");
  assert.equal(viewOf(action({ status: "rejected" }), NOW), "cancelled");
  assert.equal(viewOf(action({ status: "expired" }), NOW), "expired");
  assert.equal(viewOf(action({ status: "approved" }), NOW), "working");
});

test("a proposal past its expiry shows as expired and cannot be decided", () => {
  const old = action({ expiresAt: "2026-11-30T05:59:59Z" });
  assert.equal(viewOf(old, NOW), "expired");
  assert.equal(canDecide(viewOf(old, NOW)), false);
  assert.equal(canDecide(viewOf(action(), NOW)), true);
  assert.equal(canDecide("saved"), false);
});

test("approve returning the action shows what the server says", () => {
  const done = action({ status: "done", result: { recordKind: "activity", recordId: 91, href: "/crm/activities?open=91", label: "Call Ramesh Sharma" } });
  const out = afterDecision(action(), "approve", { ok: true, action: done });
  assert.equal(viewOf(out.action, NOW), "saved");
  assert.equal(out.notice, undefined);
  const failed = afterDecision(action(), "approve", { ok: true, action: action({ status: "failed", error: "This lead is now owned by someone else." }) });
  assert.equal(viewOf(failed.action, NOW), "failed");
  assert.equal(resultLine(failed.action, "failed"), "Not saved: This lead is now owned by someone else.");
});

test("409 means expired, or cancelled when the server says it was rejected", () => {
  assert.equal(afterDecision(action(), "approve", { ok: false, status: 409, code: "action_expired", message: "x" }).action.status, "expired");
  assert.equal(afterDecision(action(), "approve", { ok: false, status: 409, code: "action_rejected", message: "x" }).action.status, "rejected");
});

test("404 is failed and says nothing changed; network errors keep the card to try again", () => {
  const gone = afterDecision(action(), "approve", { ok: false, status: 404, message: "Not found" });
  assert.equal(gone.action.status, "failed");
  assert.match(gone.action.error, /no longer available/);
  const offline = afterDecision(action(), "reject", { ok: false, status: 503, message: "Janus could not reach the API." });
  assert.equal(offline.action.status, "proposed");
  assert.equal(offline.notice, "Janus could not reach the API.");
  assert.equal(offline.keepEditing, undefined);
});

test("refused edits keep the card open for editing with the reason", () => {
  const out = afterDecision(action(), "approve", { ok: false, status: 422, message: "Pick a time in the future." });
  assert.equal(out.action.status, "proposed");
  assert.equal(out.keepEditing, true);
  assert.equal(out.notice, "Pick a time in the future.");
  // A refused cancel is not an edit problem.
  assert.equal(afterDecision(action(), "reject", { ok: false, status: 422, message: "x" }).keepEditing, undefined);
});

test("cancel returning a rejected action shows Cancelled", () => {
  const out = afterDecision(action(), "reject", { ok: true, action: action({ status: "rejected" }) });
  assert.equal(viewOf(out.action, NOW), "cancelled");
  assert.equal(resultLine(out.action, "cancelled"), "Cancelled. Nothing was changed.");
  assert.equal(resultLine(action(), "proposed"), "Not saved yet. Approve to save it.");
});

test("the edited payload carries only changed fields, in the server's types", () => {
  const { editable } = action();
  const start = startValues(editable);
  assert.deepEqual(start, { title: "Call Ramesh Sharma", due_at: "2026-12-01T05:30:00Z", owner_id: "3", kind: "call" });
  assert.deepEqual(editedPayload(editable, start), {});
  const toServer = (field, text) => field.type === "datetime" ? `${text}:00+05:30` : text;
  assert.deepEqual(editedPayload(editable, { ...start, owner_id: "12", kind: "meeting", due_at: "2026-12-01T15:00" }, toServer),
    { owner_id: 12, kind: "meeting", due_at: "2026-12-01T15:00:00+05:30" });
  assert.deepEqual(editedPayload(editable, { ...start, title: "  " }), { title: null });
  // With a datetime shown in the company's zone, an untouched time is not sent.
  const toInput = (field, text) => field.type === "datetime" ? "2026-12-01T11:00" : text;
  const local = startValues(editable, toInput);
  assert.equal(local.due_at, "2026-12-01T11:00");
  assert.deepEqual(editedPayload(editable, local, toServer, toInput), {});
  assert.deepEqual(editedPayload(editable, { ...local, due_at: "2026-12-01T12:00" }, toServer, toInput), { due_at: "2026-12-01T12:00:00+05:30" });
});

test("record nouns for the Open link", () => {
  assert.equal(recordNoun("activity"), "task");
  assert.equal(recordNoun("lead"), "lead");
  assert.equal(recordNoun("deal"), "deal");
  assert.equal(recordNoun("contact"), "customer");
  assert.equal(recordNoun(undefined), "record");
});

test("saved answers give back their proposal ids and snapshots; fresh copies win", () => {
  assert.deepEqual(savedProposalIds({ proposals: [action(), { id: 8 }], proposalIds: [8, "9", -1, "x", 0, "07", 1.5] }), ["7", "8", "9"]);
  assert.deepEqual(savedProposalIds({ proposal_ids: [4] }), ["4"]);
  assert.deepEqual(savedProposalIds({}), []);
  assert.deepEqual(savedProposalIds(null), []);
  const snaps = savedProposals({ proposals: [action(), { id: 8 }, null, action({ id: "x" })] });
  assert.equal(snaps.length, 1);
  const fresh = action({ status: "done" });
  assert.equal(actionsForIds(["7", "9"], snaps, [fresh])[0].status, "done");
  assert.equal(actionsForIds(["7", "9"], snaps, []).length, 1);
  assert.equal(mergeActions([action(), action({ id: "8" })], [fresh])[0].status, "done");
  assert.equal(mergeActions([action(), action({ id: "8" })], [fresh])[1].status, "proposed");
});

test("a saved card comes back after a reload, as the server keeps it (ids as text) or as numbers", () => {
  // GET /v1/ai/chats/crm-sales: ids are text, like every id the API sends.
  const meta = { proposals: [action({ id: "67" })], proposalIds: ["67"] };
  const ids = savedProposalIds(meta);
  assert.deepEqual(ids, ["67"]);
  const onLoad = actionsForIds(ids, savedProposals(meta), []);
  assert.deepEqual(onLoad.map((card) => [card.id, viewOf(card, NOW)]), [["67", "proposed"]]);
  // GET /v1/ai/actions?ids=67 says how it stands now.
  const now = actionsForIds(ids, onLoad, [action({ id: "67", status: "done" })]);
  assert.deepEqual(now.map((card) => [card.id, card.status]), [["67", "done"]]);
  // An answer kept with number ids reads the same.
  const old = { proposals: [action({ id: 67 })], proposalIds: [67] };
  assert.deepEqual(actionsForIds(savedProposalIds(old), savedProposals(old), []).map((card) => card.id), ["67"]);
  assert.equal(mergeActions([action({ id: 67 })], [action({ id: "67", status: "rejected" })])[0].status, "rejected");
});
