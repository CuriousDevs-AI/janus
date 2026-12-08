/**
 * GST state codes and the GSTIN check, the same as the server's (backend janus_api/org/gstin.py),
 * so a mistyped GSTIN is caught as it is typed. The server decides; this only warns early.
 */

/** States and union territories a business registers in, by their GST code. */
export const GST_STATES: Record<string, string> = {
  "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
  "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
  "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
  "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
  "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
  "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman and Nicobar Islands",
  "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
};

/** The same states by the two letters professional tax (and a vehicle number) writes them in. */
export const STATE_CODES: Record<string, string> = {
  AN: "Andaman and Nicobar Islands", AP: "Andhra Pradesh", AR: "Arunachal Pradesh", AS: "Assam", BR: "Bihar",
  CG: "Chhattisgarh", CH: "Chandigarh", DD: "Dadra and Nagar Haveli and Daman and Diu", DL: "Delhi", GA: "Goa",
  GJ: "Gujarat", HP: "Himachal Pradesh", HR: "Haryana", JH: "Jharkhand", JK: "Jammu and Kashmir", KA: "Karnataka",
  KL: "Kerala", LA: "Ladakh", LD: "Lakshadweep", MH: "Maharashtra", ML: "Meghalaya", MN: "Manipur",
  MP: "Madhya Pradesh", MZ: "Mizoram", NL: "Nagaland", OD: "Odisha", PB: "Punjab", PY: "Puducherry",
  RJ: "Rajasthan", SK: "Sikkim", TN: "Tamil Nadu", TR: "Tripura", TS: "Telangana", UK: "Uttarakhand",
  UP: "Uttar Pradesh", WB: "West Bengal",
};

/** A list of states as [code, name] pairs in A–Z order of name, for a dropdown. */
export function statesByName(states: Record<string, string>): [string, string][] {
  return Object.entries(states).sort(([, a], [, b]) => a.localeCompare(b));
}

const CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const SHAPE = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;

function checkCharacter(first14: string) {
  let total = 0;
  for (let index = 0; index < first14.length; index += 1) {
    const product = CHARSET.indexOf(first14[index]) * (index % 2 === 0 ? 1 : 2);
    total += Math.floor(product / 36) + (product % 36);
  }
  return CHARSET[(36 - (total % 36)) % 36];
}

/** Why this GSTIN is not valid, in words, or null when it is (or nothing is typed). */
export function gstinProblem(value: string, stateCode?: string | null): string | null {
  const gstin = value.trim().toUpperCase();
  if (!gstin) return null;
  if (gstin.length !== 15) return "A GSTIN has 15 characters.";
  if (!SHAPE.test(gstin)) return "This is not the shape of a GSTIN: state code, PAN, entity number, Z, check.";
  if (!GST_STATES[gstin.slice(0, 2)]) return `${gstin.slice(0, 2)} is not a GST state code.`;
  if (stateCode && gstin.slice(0, 2) !== stateCode) return `This GSTIN is registered in ${GST_STATES[gstin.slice(0, 2)]}, not ${GST_STATES[stateCode] ?? stateCode}.`;
  if (checkCharacter(gstin.slice(0, 14)) !== gstin[14]) return "The last character does not match: check the GSTIN for a typing mistake.";
  return null;
}
