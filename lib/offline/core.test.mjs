// Run with: node --test lib/offline/core.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  alreadySaved, belongsTo, changeProblems, dialable, keepsOfflineLists, makeChange, mergeLead, outcomeOf, pendingDone, pickLead, pickTask, prune,
  recentLeads, recordKey, recoverInterrupted, retryDelay, safeHome, scopeKey, sendOrder, telHref, updatedWords, whatsappHref,
} from "./core.ts";

const NOW = Date.parse("2026-11-30T05:12:00Z"); // 10:42 in India

test("a scope is one person in one company, and only numeric ids make one", () => {
  assert.equal(scopeKey("7", 12), "t7:u12");
  assert.equal(scopeKey(7, "12"), "t7:u12");
  assert.equal(scopeKey("", "12"), null);
  assert.equal(scopeKey("7", undefined), null);
  assert.equal(scopeKey("7|x", "12"), null);
  assert.equal(scopeKey("7", "1:2"), null);
});

test("record keys start with their scope, so another person's or company's never match", () => {
  const mine = scopeKey(7, 12);
  const key = recordKey(mine, "lead", "55");
  assert.equal(key, "t7:u12|lead|55");
  assert.ok(belongsTo(key, mine));
  assert.ok(!belongsTo(key, scopeKey(7, 1)), "another person in the same company");
  assert.ok(!belongsTo(key, scopeKey(70, 12)), "same person, another company");
  assert.ok(!belongsTo(recordKey(scopeKey(7, 123), "lead", "1"), scopeKey(7, 12)), "a longer user id is not a prefix match");
});

test("only the fields the lists show are kept from an API row", () => {
  const lead = pickLead({ id: 55, contactName: "Priya Nair", phone: "+919811122334", email: null, company: "Nair Exports", requirement: "200 cartons", stage: "contacted", ownerName: "Ravi", lastActivityAt: "2026-11-29T10:00:00Z", recordingUrl: "https://secret", consentSource: "form" });
  assert.equal(lead.id, "55");
  assert.equal(lead.recordingUrl, undefined);
  assert.equal(lead.consentSource, undefined);
  assert.equal(pickLead({}), null);
  const task = pickTask({ id: "9", kind: "call", subject: "Call Priya", dueAt: "2026-11-30T06:00:00Z", contactPhone: "9811122334", ownerId: "3" });
  assert.equal(task.subject, "Call Priya");
  assert.equal(task.ownerId, undefined);
});

test("recent leads: opened first, then own leads by latest activity, at most the limit", () => {
  const lead = (id, last, openedAt) => ({ id, contactName: id, phone: null, email: null, company: "", requirement: "", stage: "new", ownerName: null, lastActivityAt: last, nextFollowUpOn: null, doNotContact: false, openedAt });
  const opened = [lead("a", "2026-11-01T00:00:00Z", 100), lead("b", "2026-11-01T00:00:00Z", 300)];
  const assigned = [lead("c", "2026-11-28T00:00:00Z"), lead("a", "2026-11-29T00:00:00Z"), lead("d", "2026-11-29T00:00:00Z")];
  assert.deepEqual(recentLeads(opened, assigned).map((l) => l.id), ["b", "a", "d", "c"]);
  assert.deepEqual(recentLeads(opened, assigned, 3).map((l) => l.id), ["b", "a", "d"]);
  const merged = mergeLead(lead("a", "x"), { ...lead("a", "y", 5), notes: [{ id: "1", body: "hi", author: null, createdAt: "z" }] });
  assert.equal(merged.openedAt, 5);
  assert.equal(merged.notes.length, 1);
});

test("queued changes carry their idempotency key, scope and the exact request", () => {
  const scope = scopeKey(7, 12);
  const done = makeChange(scope, "k1", NOW, { kind: "complete-task", task: { id: "9", subject: "Call Priya" } });
  assert.equal(done.key, "k1");
  assert.equal(done.status, "waiting");
  assert.deepEqual(done.request, { method: "POST", path: "/activities/9/complete", body: {} });
  const note = makeChange(scope, "k2", NOW, { kind: "add-note", lead: { id: "55", contactName: "Priya" }, body: "  Wants a quote  " });
  assert.deepEqual(note.request, { method: "POST", path: "/leads/55/notes", body: { body: "Wants a quote" } });
  const call = makeChange(scope, "k3", NOW, { kind: "log-call", lead: { id: "55", contactName: "Priya", customerId: "31" }, outcome: "no_answer", note: "" });
  assert.equal(call.request.path, "/activities");
  assert.equal(call.request.body.contactId, "31", "a call is filed against the lead's customer");
  assert.equal(call.request.body.done, true);
  assert.equal(call.request.body.kind, "call");
  const lead = makeChange(scope, "k4", NOW, { kind: "create-lead", lead: { name: "Ramesh", phone: "9811122334", email: "", company: "", requirement: "Steel" } });
  assert.equal(lead.request.body.skipDuplicateCheck, false);
  assert.equal(lead.label, "New lead: Ramesh");
});

test("forms say plainly what is missing", () => {
  assert.deepEqual(changeProblems({ kind: "add-note", body: " a " }), ["Write at least two characters."]);
  assert.deepEqual(changeProblems({ kind: "create-lead", lead: { name: "X", phone: "", email: "", company: "", requirement: "" } }), ["Add a phone number or an email so the lead can be reached."]);
  assert.deepEqual(changeProblems({ kind: "create-lead", lead: { name: "X", phone: "98", email: "", company: "", requirement: "" } }), []);
  assert.equal(changeProblems({ kind: "create-lead", lead: { name: "X", phone: "", email: "nope", company: "", requirement: "" } }).length, 1);
});

test("what each answer means", () => {
  const task = { kind: "complete-task" };
  const note = { kind: "add-note" };
  const lead = { kind: "create-lead" };
  assert.deepEqual(outcomeOf(note, 201), { next: "synced" });
  assert.deepEqual(outcomeOf(task, 409, "already_completed"), { next: "synced" });
  assert.deepEqual(outcomeOf(lead, 0), { next: "retry" }, "a lead is keyed on the server, so a lost answer is resent");
  assert.deepEqual(outcomeOf(note, 0), { next: "unsure" }, "a note has no server key, so it is checked first");
  assert.deepEqual(outcomeOf(note, 503), { next: "retry" });
  assert.deepEqual(outcomeOf(note, 429), { next: "retry" });
  assert.deepEqual(outcomeOf(note, 401), { next: "signed-out" });
  const dup = outcomeOf(lead, 409, "duplicate_lead", "Priya already has an open lead.");
  assert.equal(dup.next, "needs-you");
  assert.equal(dup.message, "Priya already has an open lead.");
  assert.equal(outcomeOf(note, 404).message, "This record is no longer there, or no longer yours.");
  assert.equal(outcomeOf(note, 403).code, "http_403");
});

test("an interrupted send is retried or checked, never left sending", () => {
  const scope = scopeKey(7, 12);
  const sending = (kind) => ({ ...makeChange(scope, "k", NOW, kind === "add-note" ? { kind, lead: { id: "1", contactName: "A" }, body: "hello" } : { kind: "complete-task", task: { id: "1", subject: "x" } }), status: "sending", triedAt: NOW - 600_000 });
  assert.equal(recoverInterrupted(sending("add-note"), NOW).status, "unsure");
  assert.equal(recoverInterrupted(sending("complete-task"), NOW).status, "waiting");
  const fresh = { ...sending("add-note"), triedAt: NOW - 1000 };
  assert.equal(recoverInterrupted(fresh, NOW).status, "sending");
});

test("retry delay grows and is capped", () => {
  assert.equal(retryDelay(1), 2000);
  assert.equal(retryDelay(3), 8000);
  assert.equal(retryDelay(30), 300_000);
});

test("only this scope's waiting or unsure changes are sent, oldest first", () => {
  const a = scopeKey(7, 12);
  const b = scopeKey(8, 12);
  const items = [
    { ...makeChange(a, "2", NOW + 10, { kind: "complete-task", task: { id: "1", subject: "x" } }) },
    { ...makeChange(a, "1", NOW, { kind: "complete-task", task: { id: "2", subject: "y" } }), status: "unsure" },
    { ...makeChange(b, "3", NOW - 10, { kind: "complete-task", task: { id: "3", subject: "z" } }) },
    { ...makeChange(a, "4", NOW - 20, { kind: "complete-task", task: { id: "4", subject: "w" } }), status: "needs-you" },
    { ...makeChange(a, "5", NOW - 30, { kind: "complete-task", task: { id: "5", subject: "v" } }), status: "synced" },
  ];
  assert.deepEqual(sendOrder(items, a).map((item) => item.key), ["1", "2"]);
  assert.deepEqual([...pendingDone(items, a)].sort(), ["1", "2", "5"]);
});

test("a note whose answer was lost is recognised on the server before sending again", () => {
  const item = makeChange(scopeKey(7, 12), "k", NOW, { kind: "add-note", lead: { id: "1", contactName: "A" }, body: "Wants a quote" });
  assert.ok(alreadySaved(item, [{ body: "Wants a quote", createdAt: new Date(NOW + 2000).toISOString() }]));
  assert.ok(!alreadySaved(item, [{ body: "Wants a quote", createdAt: new Date(NOW - 3_600_000).toISOString() }]), "an older identical note is not this one");
  assert.ok(!alreadySaved(item, [{ body: "Something else", createdAt: new Date(NOW).toISOString() }]));
  const call = makeChange(scopeKey(7, 12), "c", NOW, { kind: "log-call", lead: { id: "1", contactName: "A" }, outcome: "busy", note: "Try at 5" });
  assert.ok(alreadySaved(call, [{ kind: "call", subject: "Call with A", description: "Try at 5", createdAt: new Date(NOW).toISOString() }]));
  assert.ok(!alreadySaved(call, [{ kind: "task", subject: "Call with A", description: "Try at 5", createdAt: new Date(NOW).toISOString() }]));
});

test("synced changes are dropped after a day", () => {
  const scope = scopeKey(7, 12);
  const old = { ...makeChange(scope, "a", NOW, { kind: "complete-task", task: { id: "1", subject: "x" } }), status: "synced", syncedAt: NOW - 90_000_000 };
  const recent = { ...old, key: "b", syncedAt: NOW - 1000 };
  const waiting = { ...old, key: "c", status: "waiting" };
  assert.deepEqual(prune([old, recent, waiting], NOW).map((item) => item.key), ["b", "c"]);
});

test("last-updated words in India time", () => {
  assert.equal(updatedWords(NOW, NOW), "10:42");
  assert.equal(updatedWords(NOW - 86_400_000, NOW), "Yesterday 10:42");
  assert.equal(updatedWords(NOW - 3 * 86_400_000, NOW), "27 Nov 10:42");
});

test("tap-to-call and WhatsApp links from Indian numbers", () => {
  assert.equal(dialable("98111 22334"), "+919811122334");
  assert.equal(dialable("098111 22334"), "+919811122334");
  assert.equal(dialable("+91 98111-22334"), "+919811122334");
  assert.equal(dialable("919811122334"), "+919811122334");
  assert.equal(dialable("12"), null);
  assert.equal(telHref("9811122334"), "tel:+919811122334");
  assert.equal(whatsappHref("9811122334"), "https://wa.me/919811122334");
  assert.equal(whatsappHref("011 2345 6789".replace(/^0/, "x")), null);
  assert.equal(telHref(null), null);
});

test("a remembered start page must be a path inside Janus", () => {
  assert.equal(safeHome("/dashboard?workspace=crm-sales"), "/dashboard?workspace=crm-sales");
  assert.equal(safeHome("//evil.example"), "/leads");
  assert.equal(safeHome("https://evil.example"), "/leads");
  assert.equal(safeHome("/\\evil"), "/leads");
  assert.equal(safeHome(null), "/leads");
});

test("only people who read leads keep an offline copy, so nobody else asks for CRM lists", () => {
  assert.equal(keepsOfflineLists(["hr:self", "leads:read_own", "leads:write"]), true);
  assert.equal(keepsOfflineLists(["approvals:manage", "billing:manage", "hr:self", "portfolio:read", "reports:read"]), false);
  assert.equal(keepsOfflineLists(["*"]), true);
});
