// Run with: node --test lib/finance/invoice-standing.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { invoiceStanding } from "./invoice-standing.ts";

const money = (paise) => `₹${paise / 100}`;
const note = (kind, amount_paise, status = "approved") => ({ kind, status, amount_paise });
const invoice = (figures) => ({ total_paise: 11800, paid_paise: 0, credited_paise: 0, due_paise: 0, credit_notes: [], ...figures });

test("a paid, a written-off and an unpaid invoice read differently", () => {
  assert.equal(invoiceStanding(invoice({ paid_paise: 11800 }), money), "paid");
  assert.equal(invoiceStanding(invoice({ credited_paise: 11800, credit_notes: [note("write-off", 11800)] }), money), "₹118 written off");
  assert.equal(invoiceStanding(invoice({ due_paise: 11800 }), money), "₹118 due");
});

test("a part-settled invoice says each part", () => {
  const notes = [note("credit", 1800), note("write-off", 5000)];
  assert.equal(invoiceStanding(invoice({ paid_paise: 5000, credited_paise: 6800, credit_notes: notes }), money), "₹50 paid, ₹18 credited, ₹50 written off");
  assert.equal(invoiceStanding(invoice({ paid_paise: 5000, due_paise: 6800 }), money), "₹50 paid, ₹68 due");
});

test("a write-off still waiting for approval, or rejected, is not written off", () => {
  const notes = [note("write-off", 11800, "pending"), note("write-off", 11800, "rejected")];
  assert.equal(invoiceStanding(invoice({ due_paise: 11800, credit_notes: notes }), money), "₹118 due");
});
