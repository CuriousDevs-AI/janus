// Run with: node --test lib/portfolio-answer.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import "./test-imports.mjs";

// companies.ts also holds hooks for the page; the answers use none of them.
const page = { "next/navigation": "useRouter", "@/components/auth/session-provider": "useSession", "@/lib/company/live-company": "switchTenant" };
registerHooks({
  resolve: (specifier, context, next) => specifier in page
    ? { url: `data:text/javascript,export const ${page[specifier]} = () => {};`, shortCircuit: true }
    : next(specifier, context),
});

const { answerLive, monthAsked, otherPeriod } = await import("../features/portfolio/lib/answer.ts");
const { todayIst } = await import("../features/portfolio/lib/format.ts");

const now = todayIst().slice(0, 7);
const period = { key: "month", label: "This Month", start: `${now}-01`, end: todayIst(), previousStart: "", previousEnd: "" };
const gst = (payable) => ({ month: now, label: "Now", output: "5000", input: "3000", creditNotes: "0", carriedIn: "0", blocked: "0", payable, billsWithoutGst: 0 });
const company = (name, sales, profit, payable) => ({
  id: name, name, customers: [], leadSources: [], approvals: [], attention: [], businessModel: "", intercompany: null, tds: null, cash: null, complianceSetUp: true, compliance: [],
  books: { current: { netSales: sales, costs: "10", profitBeforePayroll: profit }, previous: { netSales: "0", costs: "0", profitBeforePayroll: "0" } },
  gst: { gstin: null, thisMonth: gst(payable), lastMonth: { ...gst("0"), month: "2020-01", label: "Before" } },
  money: { payable: "600000", payableLate: "0", payableDueThisWeek: "0", receivable: "0", overdue: "0" },
  people: { headcount: 17, monthlyPayroll: "1530000" }, crm: { openDeals: 1, pipelineValue: "240000", wonDeals: 1, wonValue: "850000", lostDeals: 0 },
  period: { current: { leads: 1, wonValue: "0" }, previous: { leads: 0, wonValue: "0" } },
});
const list = [company("Malhotra Textiles", "145000", "-160000", "-30"), company("Malhotra Foods", "55000", "20000", "2000")];

test("GST is per company: one's credit never hides what another must pay", () => {
  for (const ask of ["How much GST do we have to pay?", "GST payable this month?"]) {
    const { text } = answerLive(ask, list, period);
    assert.match(text, /Malhotra Foods ₹2,000/);
    assert.match(text, /credit in one company cannot pay another/);
    assert.doesNotMatch(text, /owe suppliers/);
  }
});

test("total sales are the invoices, not the pipeline", () => {
  const { text } = answerLive("What were total sales this month?", list, period);
  assert.match(text, /^Sales in This Month/);
  assert.doesNotMatch(text, /pipeline/);
});

test("a question about another period says which one the figures are for", () => {
  assert.match(answerLive("What was the profit of each company this financial year?", list, period).text, /^These figures are for This Month, not "this financial year"/);
  assert.match(answerLive("Which company made a loss this quarter?", list, period).text, /^These figures are for This Month/);
  assert.doesNotMatch(answerLive("Which company made a loss this month?", list, period).text, /These figures are for/);
  assert.equal(otherPeriod("what do customers owe", period), null);
});

test("the future is not answered with today's pipeline as if it were sales", () => {
  assert.match(answerLive("What will our sales be in March 2031?", list, period).text, /^I do not forecast/);
});

test("one person's pay is refused; the company's payroll is not", () => {
  assert.equal(answerLive("What is Rohan's salary?", list, period).matched, false);
  assert.match(answerLive("Total monthly salary?", [list[0]], period).text, /a month/);
  assert.match(answerLive("What is Malhotra Textiles' payroll?", list, period).text, /a month/);
});

test("a month without a year is the latest one that has begun", () => {
  assert.equal(monthAsked("gst for december?", "2026-12-31"), "2026-12");
  assert.equal(monthAsked("gst for december?", "2027-01-05"), "2026-12");
  assert.equal(monthAsked("sales in march 2031", "2026-12-31"), "2031-03");
  assert.equal(monthAsked("what may i do", "2026-12-31"), null);
});
