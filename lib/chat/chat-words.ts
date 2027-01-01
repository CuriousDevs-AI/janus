/** Plain words for chat send failures, and what to do next. Meta codes arrive as "meta_<code>". */
const ERRORS: Record<string, string> = {
  meta_131047: "The 24-hour reply window had closed. Send an approved template instead.",
  meta_131026: "WhatsApp could not deliver this. The number may not be on WhatsApp, or the customer's app is out of date.",
  meta_131062: "WhatsApp cannot send this to a customer who has not shared their number. Ask for their number first.",
  number_not_shared: "The customer has not shared their number, and this provider can only send to a number.",
  phone_required: "The customer has no phone number.",
  meta_131050: "The customer has stopped marketing messages from you on WhatsApp.",
  meta_131049: "Meta held this back to protect the customer's experience (too many business messages). Try again later or call them.",
  meta_131056: "Too many messages to this customer in a short time. Wait a little before sending again.",
  meta_130429: "This number hit Meta's sending limit. It will go through more slowly; try again shortly.",
  meta_131070: "Replies on this number are routed to another provider. In Meta Business Suite, set conversation routing to Janus.",
  meta_131042: "Meta could not charge this message. Check the payment method in WhatsApp Manager.",
  meta_132001: "That template does not exist in this language, or is not approved yet.",
  meta_132000: "The template's values do not match its placeholders.",
  meta_delivery_failed: "WhatsApp reported the message as failed.",
  template_required: "The reply window has closed. Send an approved template instead.",
  opted_out: "The customer sent STOP, so the message was not sent.",
  whatsapp_not_ready: "The WhatsApp number is not connected or verified.",
  sender_forbidden: "You no longer have permission to send messages.",
  sender_inactive: "The sender is no longer in this company.",
  meta_not_configured: "WhatsApp sending is not configured on the server.",
};

export function sendErrorWords(code: string, status: string): string {
  if (status === "unknown") return "Not sure it was sent: the connection dropped mid-send. Check with the customer before sending again.";
  return ERRORS[code] ?? `Not sent (${code.replaceAll("_", " ")}).`;
}

/** Replaces {{name}}, {{first_name}} … with CRM values; unknown or empty ones stay visible. */
export function fillVariables(text: string, values: Record<string, string> | undefined): string {
  if (!values) return text;
  return text.replace(/\{\{\s*([a-z_]+)\s*\}\}/gi, (match, key: string) => values[key.toLowerCase()] || match);
}

export const VARIABLE_LABELS: Record<string, string> = {
  first_name: "First name",
  name: "Full name",
  company: "Company",
  phone: "Phone",
  owner: "Lead owner",
  agent: "Your name",
  agent_first_name: "Your first name",
  business: "Business name",
  deal: "Deal",
  deal_value: "Deal value",
};

/** "3 h 12 min left" for the reply window. */
export function windowLeft(endsAt: string, now: number): { text: string; urgent: boolean; open: boolean } {
  const ms = new Date(endsAt).getTime() - now;
  if (ms <= 0) return { text: "Reply window closed · templates only", urgent: true, open: false };
  const minutes = Math.floor(ms / 60000);
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return { text: `Reply window: ${h ? `${h} h ` : ""}${m} min left`, urgent: ms < 3600_000, open: true };
}
