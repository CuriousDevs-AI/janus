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

/** A stored number split as Janus shows it: "+91" and "98765 41234". */
export function phoneParts(phone: string | null) {
  if (!phone) return { countryCode: "—", mobile: "—" };
  const digits = phone.replace(/\D/g, "");
  if (digits.length === 10) {
    return { countryCode: "+91", mobile: `${digits.slice(0, 5)} ${digits.slice(5)}` };
  }
  if (digits.length === 12 && digits.startsWith("91")) {
    const mobile = digits.slice(2);
    return { countryCode: "+91", mobile: `${mobile.slice(0, 5)} ${mobile.slice(5)}` };
  }
  if (phone.trim().startsWith("+") && digits.length > 10) {
    const mobile = digits.slice(-10);
    return {
      countryCode: `+${digits.slice(0, -10)}`,
      mobile: `${mobile.slice(0, 5)} ${mobile.slice(5)}`,
    };
  }
  return { countryCode: "—", mobile: phone.trim() };
}

/** A stored number as Janus shows it everywhere ("+91 98765 41234"); empty stays empty. */
export function formatPhone(phone: string | null | undefined): string {
  if (!phone) return "";
  const { countryCode, mobile } = phoneParts(phone);
  return countryCode === "—" ? mobile : `${countryCode} ${mobile}`;
}
