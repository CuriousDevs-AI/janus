import type { StatutoryLine } from "./payroll-api";

/** EPFO's monthly return (ECR 2.0): a text file, one member a line, eleven fields split by #~#. Members without a UAN can't be in it. */
export function ecrText(lines: StatutoryLine[]) {
  return lines.filter((line) => line.pf && line.uan).map((line) => {
    const pf = line.pf!;
    return [line.uan, line.name.toUpperCase().replace(/[^A-Z .']/g, " ").replace(/\s+/g, " ").trim(), line.gross, pf.wages, pf.wages, pf.wages, pf.employee, pf.eps, pf.employer, line.unpaidDays, 0].join("#~#");
  }).join("\r\n");
}

/** The columns of ESIC's monthly contribution sheet. People without an insurance number can't be in it. */
export function esiRows(lines: StatutoryLine[]): (string | number)[][] {
  return [
    ["IP Number", "IP Name", "No of Days for which wages paid/payable during the month", "Total Monthly Wages", "Reason Code for Zero workings days", "Last Working Day"],
    ...lines.filter((line) => line.esi && line.esiNumber).map((line) => [line.esiNumber!, line.name, line.paidDays, line.gross, "", ""]),
  ];
}
