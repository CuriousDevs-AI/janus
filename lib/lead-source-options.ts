import { ClipboardList, Globe, Key, Megaphone, MessageCircle, Phone, ShoppingBag, Webhook, type LucideIcon } from "lucide-react";

/** The kinds of lead source Janus connects today, each with where it is set up. */
export const sourceOptions: readonly (readonly [name: string, description: string, icon: LucideIcon, href: string])[] = [
  ["Website Form & Chat Widget", "Add a form to your website and capture enquiries automatically.", Globe, "/lead-sources/new?kind=embed"],
  ["Custom Webhook", "Receive leads from forms, ads, Zapier, Make or your own tools.", Webhook, "/lead-sources/new?kind=webhook&preset=custom"],
  ["Phone Calls & Missed Calls", "Turn new caller numbers into leads with recordings attached.", Phone, "/lead-sources/new?kind=webhook&preset=exotel&calls=1"],
  ["REST API", "Create leads from your own product with a scoped API key.", Key, "/lead-sources/new?kind=api_key"],
  ["Web Forms", "Embeddable lead capture forms with field config and embed code.", ClipboardList, "/web-forms"],
  ["WhatsApp & Email", "Connect WhatsApp Business numbers and email inboxes: every new chat becomes a lead with an owner.", MessageCircle, "/lead-sources/whatsapp"],
];

/** Sources Janus does not connect yet: shown as such, never as connectable. */
export const comingSoonSources: readonly (readonly [name: string, description: string, icon: LucideIcon])[] = [
  ["Google Sheets", "Sync leads from a Google Sheet automatically on a schedule.", Globe],
  ["Meta Lead Ads", "Facebook and Instagram Instant Forms in one connection.", Megaphone],
  ["IndiaMART", "Pull enquiries using the seller's CRM API key.", ShoppingBag],
];

const PROVIDERS: Record<string, string> = {
  exotel: "Exotel calls",
  knowlarity: "Knowlarity calls",
  myoperator: "MyOperator calls",
  tata_tele: "Tata Tele calls",
  google_ads_lead_form: "Google Ads lead form",
  zapier: "Zapier",
  make: "Make",
};

/** What a connected source is, in words: "Website form", "Exotel calls", "Custom webhook". */
export function sourceKindLabel(source: { connectionKind: string; preset: string }): string {
  if (source.connectionKind === "oauth") return "WhatsApp Cloud API";
  if (source.connectionKind === "embed") return "Website form";
  if (source.connectionKind === "api_key") return "REST API";
  if (source.connectionKind === "csv") return "CSV import";
  return PROVIDERS[source.preset] ?? "Custom webhook";
}
