/** Country codes offered next to a mobile number field; India first. */
export const COUNTRY_CODES = [
  { code: "+91", label: "IN +91" },
  { code: "+1", label: "US +1" },
  { code: "+44", label: "UK +44" },
  { code: "+971", label: "AE +971" },
  { code: "+65", label: "SG +65" },
  { code: "+61", label: "AU +61" },
  { code: "+49", label: "DE +49" },
  { code: "+81", label: "JP +81" },
  { code: "+86", label: "CN +86" },
  { code: "+33", label: "FR +33" },
];

/**
 * The number as typed with its country code in front, unless it already has one. The server
 * checks it and keeps it in E.164 (+919811122334); empty stays empty.
 */
export function withCountryCode(phone: string, countryCode: string): string {
  const typed = phone.trim();
  if (!typed) return "";
  return typed.startsWith("+") ? typed : `${countryCode}${typed}`;
}
