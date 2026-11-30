/**
 * GST states and GSTIN checks for the browser. The same list and rules as the server
 * (backend/janus_api/crm/gst.py), so a form can say what is wrong before saving.
 */

/** GST state codes (the first two digits of a GSTIN) and their names. */
export const GST_STATES: { code: string; name: string }[] = [
  { code: "01", name: "Jammu and Kashmir" },
  { code: "02", name: "Himachal Pradesh" },
  { code: "03", name: "Punjab" },
  { code: "04", name: "Chandigarh" },
  { code: "05", name: "Uttarakhand" },
  { code: "06", name: "Haryana" },
  { code: "07", name: "Delhi" },
  { code: "08", name: "Rajasthan" },
  { code: "09", name: "Uttar Pradesh" },
  { code: "10", name: "Bihar" },
  { code: "11", name: "Sikkim" },
  { code: "12", name: "Arunachal Pradesh" },
  { code: "13", name: "Nagaland" },
  { code: "14", name: "Manipur" },
  { code: "15", name: "Mizoram" },
  { code: "16", name: "Tripura" },
  { code: "17", name: "Meghalaya" },
  { code: "18", name: "Assam" },
  { code: "19", name: "West Bengal" },
  { code: "20", name: "Jharkhand" },
  { code: "21", name: "Odisha" },
  { code: "22", name: "Chhattisgarh" },
  { code: "23", name: "Madhya Pradesh" },
  { code: "24", name: "Gujarat" },
  { code: "26", name: "Dadra and Nagar Haveli and Daman and Diu" },
  { code: "27", name: "Maharashtra" },
  { code: "29", name: "Karnataka" },
  { code: "30", name: "Goa" },
  { code: "31", name: "Lakshadweep" },
  { code: "32", name: "Kerala" },
  { code: "33", name: "Tamil Nadu" },
  { code: "34", name: "Puducherry" },
  { code: "35", name: "Andaman and Nicobar Islands" },
  { code: "36", name: "Telangana" },
  { code: "37", name: "Andhra Pradesh" },
  { code: "38", name: "Ladakh" },
  { code: "96", name: "Foreign Country" },
  { code: "97", name: "Other Territory" },
];

const BY_CODE = new Map(GST_STATES.map((s) => [s.code, s.name]));
const BY_NAME = new Map(GST_STATES.map((s) => [s.name.toLowerCase(), s.name]));
const ALIASES: Record<string, string> = {
  orissa: "Odisha",
  pondicherry: "Puducherry",
  "j&k": "Jammu and Kashmir",
  "new delhi": "Delhi",
  "nct of delhi": "Delhi",
  "daman and diu": "Dadra and Nagar Haveli and Daman and Diu",
  "dadra and nagar haveli": "Dadra and Nagar Haveli and Daman and Diu",
};

/** The state's name as the list writes it, from a name, an old name or a code; null if none. */
export function gstStateName(value: string | null | undefined): string | null {
  const text = (value ?? "").trim().replace(/\s+/g, " ").toLowerCase();
  if (!text) return null;
  if (/^\d{1,2}$/.test(text)) return BY_CODE.get(text.padStart(2, "0")) ?? null;
  return BY_NAME.get(text) ?? (ALIASES[text] ? ALIASES[text] : null);
}

/** The state a GSTIN is registered in, from its first two digits. */
export function gstinState(gstin: string): string | null {
  const code = gstin.trim().slice(0, 2);
  return code !== "96" ? BY_CODE.get(code) ?? null : null;
}

const SHAPE = /^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;
const BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";

/** The 15th character of a GSTIN, from the first 14 (the published mod-36 checksum). */
export function gstinCheckCharacter(first14: string): string {
  let total = 0;
  for (let i = 0; i < first14.length; i++) {
    const product = BASE36.indexOf(first14[i]) * (i % 2 ? 2 : 1);
    total += Math.floor(product / 36) + (product % 36);
  }
  return BASE36[(36 - (total % 36)) % 36];
}

/** What is wrong with a GSTIN, in words a person can act on; null when it is right or empty. */
export function gstinProblem(value: string): string | null {
  const gstin = value.trim().toUpperCase();
  if (!gstin) return null;
  if (!SHAPE.test(gstin)) {
    return `GSTIN ${gstin} is not in the right format: 15 characters, like 27AAPFU0939F1ZV (state code, PAN, entity number, Z, check character).`;
  }
  if (!gstinState(gstin)) return `GSTIN ${gstin} starts with ${gstin.slice(0, 2)}, which is not an Indian state code.`;
  if (gstinCheckCharacter(gstin.slice(0, 14)) !== gstin[14]) {
    return `GSTIN ${gstin} has a wrong last character — check it against the GST certificate.`;
  }
  return null;
}
