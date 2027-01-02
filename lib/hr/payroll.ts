import type { HrEmployee } from "@/lib/types";
import { activeCompany } from "@/lib/company/company";
import type { PayLine, Payslip } from "@/lib/hr/payroll-api";

/** On the payroll today: not archived and already joined. The same rule as the server's HR figures
 * (backend/janus_api/hr/overview.py, people()), so headcount and monthly payroll agree on every screen. */
export function onPayroll(employee: HrEmployee, today: string) {
  return employee.status !== "archived" && (!employee.joiningDate || employee.joiningDate <= today);
}

/** The full monthly pay, before deductions, of these people: what Business Overview calls payroll a month. */
export function monthlyPayroll(employees: HrEmployee[]) {
  return employees.reduce((sum, item) => sum + (Number(item.salaryMonthly) || 0), 0);
}

/** The last months that are over, newest first: payroll follows India's calendar. */
export function monthsOver(count: number) {
  const [year, month] = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }).split("-").map(Number);
  return Array.from({ length: count }, (_, index) => { const date = new Date(Date.UTC(year, month - 2 - index, 1)); return date.toISOString().slice(0, 7); });
}

type Part = { label: string; amount: number };
const real = (parts: Part[]) => parts.filter((item) => item.amount > 0);
export const earningsOf = (line: PayLine): Part[] => real([{ label: "Basic salary", amount: line.basic }, { label: "House rent allowance", amount: line.hra }, { label: "Special allowance", amount: line.special }]);
export const deductionsOf = (line: PayLine): Part[] => real([
  { label: "Provident fund (12% of basic, up to ₹15,000)", amount: line.pf },
  { label: "Employee state insurance (0.75%)", amount: line.esi },
  { label: "Professional tax", amount: line.pt },
  { label: "Income tax (TDS)", amount: line.tds ?? 0 },
]);
/** Paid or taken with the salary, and neither pay nor a deduction the law makes. */
export const extrasOf = (line: PayLine): Part[] => [...real([{ label: "Expense claims paid", amount: line.claims }]), ...real([{ label: "Loan instalment", amount: line.loan }]).map((item) => ({ ...item, amount: -item.amount }))];
export const deducted = (line: PayLine) => line.gross - line.net;

// A payslip is a statutory pay record: its month label and INR amounts stay in Indian style,
// whatever date and number style the company picks for the app.
export const payslipMonth = (month: string) => new Date(`${month}-01T12:00:00`).toLocaleDateString("en-IN", { month: "long", year: "numeric" });
const inr = (value: number) => `${value < 0 ? "-" : ""}INR ${Math.abs(value).toLocaleString("en-IN")}`;
export function payslipText(slip: Payslip, employee: HrEmployee, published: boolean) {
  const list = (parts: Part[]) => parts.map((item) => `${item.label}: ${inr(item.amount)}`);
  const extras = extrasOf(slip);
  return [
    `${activeCompany().name.toUpperCase()} · PAYSLIP${published ? "" : " · DRAFT"}`, payslipMonth(slip.month), "",
    `${employee.name} · ${employee.id.toUpperCase()}`, `${employee.title} · ${employee.department} · ${employee.branch}`,
    `PAN: ${slip.pan ?? "Not on file"}`, `UAN: ${slip.uan ?? "Not on file"}`, `Bank: ${slip.bank ?? "Not on file"}`,
    `Paid days: ${slip.paidDays}/${slip.totalDays}${slip.unpaidDays ? ` (${slip.unpaidDays} without pay)` : ""}`, "",
    "EARNINGS", ...list(earningsOf(slip)), `Gross: ${inr(slip.gross)}`, "",
    "DEDUCTIONS", ...list(deductionsOf(slip)), `Total deductions: ${inr(deducted(slip))}`, "",
    `Net pay: ${inr(slip.net)}`, ...(extras.length ? [...list(extras), `Paid to you: ${inr(slip.payable)}`] : []),
    ...(slip.note ? ["", slip.note] : []),
  ].join("\n");
}

export function downloadHrFile(name: string, content: string, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const anchor = document.createElement("a"); anchor.href = url; anchor.download = name; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
