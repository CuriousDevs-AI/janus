/**
 * The company sizes Janus offers, in the words they are saved in: sign-up, the Portfolio's company
 * editor, the setup checklist and the Company profile all choose from this one list.
 */
export const COMPANY_SIZES = ["1–10 employees", "11–50 employees", "51–200 employees", "201–500 employees", "501–1000 employees", "1001–5000 employees", "5001+ employees"];

/**
 * A size saved in an older form's words ("51-200", "51-200 employees") as the list has it
 * ("51–200 employees"), so it is not offered twice; anything else is returned as it is.
 */
export function listedSize(saved: string): string {
  const range = saved.trim().replace(/(\d)\s*-\s*(\d)/, "$1–$2").replace(/\s*employees$/i, "");
  const listed = `${range} employees`;
  return COMPANY_SIZES.includes(listed) ? listed : saved;
}
