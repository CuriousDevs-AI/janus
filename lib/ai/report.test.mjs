// Run with: node --test lib/ai/report.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { actedText, chartScale, csvCell, keepable, niceMax, reportActionIn, reportCsv, reportFileName, reportTsv, shownTable } from "./report.ts";

const report = {
  kind: "sales_by_rep",
  title: "Sales by person, this month",
  period: { label: "this month", start: "2026-11-01", end: "2026-11-30" },
  columns: [
    { key: "name", label: "Person", type: "text" },
    { key: "won", label: "Deals won", type: "number" },
    { key: "won_value", label: "Won value", type: "money" },
    { key: "attainment", label: "Of target", type: "percent" },
  ],
  rows: [
    { _key: "7", name: "Priya Nair", won: 3, won_value: 612920.5, attainment: 102.2 },
    { _key: "6", name: "Mehta, Arjun \"AJ\"", won: 0, won_value: 0, attainment: null },
  ],
  totals: { name: "Total", won: 3, won_value: 612920.5 },
  chart: { type: "bar", x: "name", y: "won_value" },
  source: "rules",
  asOf: "2026-11-30T10:00:00Z",
  compare: {
    period: { label: "Oct 2026, same days", start: "2026-10-01", end: "2026-10-30" },
    columns: [
      { key: "prev_won_value", label: "Won value, before", type: "money" },
      { key: "chg_won_value", label: "Won value, change", type: "percent" },
    ],
    rows: [{ _key: "7", prev_won_value: 300000, chg_won_value: 104.3 }, { _key: "6", prev_won_value: 0, chg_won_value: null }],
    totals: { prev_won_value: 300000, chg_won_value: 104.3 },
  },
};

test("the CSV has a header, the rows, plain rupee figures and the totals", () => {
  assert.equal(reportCsv(report), [
    "Person,Deals won,Won value (₹),Of target (%)",
    "Priya Nair,3,612920.5,102.2",
    '"Mehta, Arjun ""AJ""",0,0,',
    "Total,3,612920.5,",
    "",
  ].join("\r\n"));
});

test("with the comparison on, each compared measure gains its figure before and the change", () => {
  const { columns, rows, totals } = shownTable(report, true);
  assert.deepEqual(columns.map((c) => c.key), ["name", "won", "won_value", "prev_won_value", "chg_won_value", "attainment"]);
  assert.equal(rows[0].prev_won_value, 300000);
  assert.equal(totals.chg_won_value, 104.3);
  assert.equal(reportCsv(report, { compare: true }).split("\r\n")[1], "Priya Nair,3,612920.5,300000,104.3,102.2");
  // Off: the table as it came.
  assert.deepEqual(shownTable(report, false).columns, report.columns);
});

test("a cell a spreadsheet would run as a formula is kept as text", () => {
  assert.equal(csvCell("=HYPERLINK(\"x\")"), "\"'=HYPERLINK(\"\"x\"\")\"");
  assert.equal(csvCell("+91 98110"), "'+91 98110");
  assert.equal(csvCell(-1500), "-1500");
  assert.equal(csvCell(null), "");
  assert.equal(csvCell("line\nbreak"), '"line\nbreak"');
});

test("the copied table is tab separated, under the title and period", () => {
  const lines = reportTsv(report).split("\n");
  assert.equal(lines[0], "Sales by person, this month (2026-11-01 to 2026-11-30)");
  assert.equal(lines[1], "Person\tDeals won\tWon value (₹)\tOf target (%)");
  assert.equal(lines[3], 'Mehta, Arjun "AJ"\t0\t0\t');
});

test("a file name from the title and the day", () => {
  assert.equal(reportFileName(report), "janus-sales-by-person-this-month-2026-11-30.csv");
});

test("the chart's axis rounds up, starts at zero and places values from the top", () => {
  assert.equal(niceMax(0), 1);
  assert.equal(niceMax(7), 10);
  assert.equal(niceMax(612920.5), 1000000);
  assert.equal(niceMax(180000), 200000);
  assert.equal(niceMax(240000), 250000);
  const scale = chartScale([0, 50000, 180000], 100);
  assert.deepEqual([scale.min, scale.max], [0, 200000]);
  assert.deepEqual(scale.ticks, [0, 50000, 100000, 150000, 200000]);
  assert.equal(scale.y(0), 100);
  assert.equal(scale.y(200000), 0);
  assert.equal(scale.y(50000), 75);
  // A fall goes below zero; nothing at all still draws an axis.
  const down = chartScale([-30, 70], 100);
  assert.deepEqual([down.min, down.max], [-50, 100]);
  assert.equal(down.y(0), 100 - (50 / 150) * 100);
  assert.deepEqual(chartScale([], 50).ticks, [0, 0.25, 0.5, 0.75, 1]);
});

test("export, Excel, chart and copy are read from the question", () => {
  assert.equal(reportActionIn("export this"), "csv");
  assert.equal(reportActionIn("Download it as CSV"), "csv");
  assert.equal(reportActionIn("as Excel"), "excel");
  assert.equal(reportActionIn("make a chart"), "chart");
  assert.equal(reportActionIn("copy this table"), "copy");
  assert.equal(reportActionIn("how much did we collect?"), null);
  assert.match(actedText(report, "excel"), /can't make \.xlsx files yet/);
  assert.match(actedText({ ...report, chart: null }, "chart"), /has no chart/);
});

test("a big report is trimmed to fit a kept chat turn, the comparison first", () => {
  const rows = Array.from({ length: 400 }, (_, i) => ({ _key: String(i), name: `Customer number ${i}`, won: i, won_value: i * 1000 }));
  const kept = keepable({ ...report, rows });
  assert.equal(kept.compare, null);
  assert.ok(JSON.stringify(kept).length <= 18000 && kept.rows.length > 10);
  assert.equal(keepable(report), report);
});
