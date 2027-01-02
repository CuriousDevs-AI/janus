/** India's financial year a day falls in: "FY 2026–27". */
export function fyOf(day: string) {
  const start = Number(day.slice(0, 4)) - (Number(day.slice(5, 7)) < 4 ? 1 : 0);
  return `FY ${start}–${String(start + 1).slice(2)}`;
}
