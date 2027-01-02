import assert from "node:assert/strict";
import test from "node:test";
import { fyOf } from "./filings.ts";
import { ecrText, esiRows } from "./statutory-files.ts";

const line = { employeeId: "emp-1", name: "Asha Rao-Iyer", paidDays: 28, totalDays: 31, unpaidDays: 3, gross: 20000, uan: "100000000001", esiNumber: "3100000001", pan: null, pf: { wages: 10000, employee: 1200, employer: 367, eps: 833, edli: 50, admin: 50 }, esi: 150, esiEmployer: 650, pt: 0, branch: "Pune", ptState: "Maharashtra", tds: 0, grossThisYear: 20000, tdsThisYear: 0 };

test("the ECR has EPFO's eleven fields and only members with a UAN", () => {
  assert.equal(ecrText([line, { ...line, uan: null }, { ...line, pf: null }]), "100000000001#~#ASHA RAO IYER#~#20000#~#10000#~#10000#~#10000#~#1200#~#833#~#367#~#3#~#0");
});

test("the ESI sheet leaves out people with no insurance number", () => {
  const rows = esiRows([line, { ...line, esiNumber: null }, { ...line, esi: 0 }]);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[1], ["3100000001", "Asha Rao-Iyer", 28, 20000, "", ""]);
});

test("the financial year turns on 1 April", () => {
  assert.equal(fyOf("2027-03-31"), "FY 2026–27");
  assert.equal(fyOf("2027-04-01"), "FY 2027–28");
});
