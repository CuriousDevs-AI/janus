// Run with: node --test lib/stores/quotation-status.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { isExpired, useFinanceStore } = await import("./finance-store.ts");
const { getState, setState } = useFinanceStore;
const put = (more) => setState({ trail: [], quotations: [{ id: "q-1", number: "QT-2026-0101", customer: "Asha", customerCompany: "", date: "2026-01-01", validUntil: "2999-01-01", lines: [], status: "draft", createdBy: "Ann", notes: "", ...more }] });
const status = () => getState().quotations[0].status;

test("a quotation is marked with what the customer said, and an answer can be corrected", () => {
  put({});
  for (const answer of ["sent", "rejected", "accepted"]) {
    assert.equal(getState().setQuotationStatus("q-1", answer, "Ann"), null);
    assert.equal(status(), answer);
  }
  assert.equal(getState().trail[0].text, "Marked quotation QT-2026-0101 accepted");
});

test("an expired quotation is accepted only when that is said, and the trail keeps it", () => {
  put({ status: "sent", validUntil: "2026-01-31" });
  assert.equal(isExpired(getState().quotations[0]), true);
  assert.match(getState().setQuotationStatus("q-1", "accepted", "Ann"), /was valid until/);
  assert.equal(status(), "sent");
  assert.equal(getState().setQuotationStatus("q-1", "accepted", "Ann", true), null);
  assert.equal(status(), "accepted");
  assert.match(getState().trail[0].text, /after it expired on/);
});

test("an invoiced quotation is not marked again", () => {
  put({ status: "invoiced" });
  assert.match(getState().setQuotationStatus("q-1", "rejected", "Ann"), /already invoiced/);
  assert.equal(status(), "invoiced");
});
