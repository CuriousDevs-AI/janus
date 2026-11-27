import type { TemplateChannel, TemplateStatus } from "@/lib/api/types";

export const CHANNELS: { value: TemplateChannel; label: string; description: string }[] = [
  { value: "email", label: "Email", description: "Rich HTML emails with subject lines, personalization and responsive layouts" },
  { value: "whatsapp", label: "WhatsApp", description: "Structured templates with headers, buttons and Meta approval workflow" },
  { value: "instagram", label: "Instagram", description: "Reusable message content for Instagram direct conversations" },
];

export const WHATSAPP_CATEGORIES = [
  { value: "marketing", label: "Marketing", description: "Promotions, offers, re-engagement" },
  { value: "utility", label: "Utility", description: "Order updates, shipping, appointment reminders" },
  { value: "authentication", label: "Authentication", description: "One-time passcodes, verification" },
];

export const EMAIL_CATEGORIES = [
  { value: "follow_up", label: "Follow-up" },
  { value: "introduction", label: "Introduction" },
  { value: "proposal", label: "Proposal" },
  { value: "thank_you", label: "Thank You" },
  { value: "reminder", label: "Reminder" },
  { value: "welcome", label: "Welcome" },
  { value: "onboarding", label: "Onboarding" },
  { value: "invoice", label: "Invoice & Payment" },
  { value: "meeting", label: "Meeting" },
  { value: "support", label: "Support" },
  { value: "general", label: "General" },
];

export const INSTAGRAM_CATEGORIES = [
  { value: "quick_reply", label: "Quick Reply" },
  { value: "greeting", label: "Greeting" },
  { value: "follow_up", label: "Follow-up" },
  { value: "general", label: "General" },
];

export function channelCategories(channel: TemplateChannel) {
  if (channel === "whatsapp") return WHATSAPP_CATEGORIES;
  if (channel === "instagram") return INSTAGRAM_CATEGORIES;
  return EMAIL_CATEGORIES;
}

export const STATUS_CONFIG: Record<TemplateStatus, { label: string; color: string }> = {
  draft: { label: "Draft", color: "bg-muted-foreground" },
  active: { label: "Active", color: "bg-success" },
  ready: { label: "Ready", color: "bg-info" },
  submitted: { label: "Submitted", color: "bg-info" },
  pending_review: { label: "Pending Review", color: "bg-warning" },
  approved: { label: "Approved", color: "bg-success" },
  rejected: { label: "Rejected", color: "bg-danger" },
  paused: { label: "Paused", color: "bg-warning" },
  disabled: { label: "Disabled", color: "bg-danger" },
  archived: { label: "Archived", color: "bg-muted-foreground" },
};

export const CRM_VARIABLES = [
  { key: "contact.first_name", label: "First Name", group: "Contact" },
  { key: "contact.last_name", label: "Last Name", group: "Contact" },
  { key: "contact.full_name", label: "Full Name", group: "Contact" },
  { key: "contact.email", label: "Email", group: "Contact" },
  { key: "contact.phone", label: "Phone", group: "Contact" },
  { key: "contact.company", label: "Company", group: "Contact" },
  { key: "company.name", label: "Company Name", group: "Company" },
  { key: "deal.name", label: "Deal Name", group: "Deal" },
  { key: "deal.value", label: "Deal Value", group: "Deal" },
  { key: "deal.expected_close", label: "Expected Close", group: "Deal" },
  { key: "deal.stage", label: "Deal Stage", group: "Deal" },
  { key: "lead.stage", label: "Lead Stage", group: "Lead" },
  { key: "lead.source", label: "Lead Source", group: "Lead" },
  { key: "owner.name", label: "Owner Name", group: "Team" },
  { key: "owner.email", label: "Owner Email", group: "Team" },
  { key: "owner.phone", label: "Owner Phone", group: "Team" },
];

export const SAMPLE_DATA: Record<string, string> = {
  "contact.first_name": "Rahul",
  "contact.last_name": "Sharma",
  "contact.full_name": "Rahul Sharma",
  "contact.email": "rahul@example.com",
  "contact.phone": "+91 98765 43210",
  "contact.company": "Acme Technologies",
  "company.name": "Acme Technologies",
  "deal.name": "Enterprise License",
  "deal.value": "₹5,00,000",
  "deal.expected_close": "15 Dec 2026",
  "deal.stage": "Negotiation",
  "lead.stage": "Qualified",
  "lead.source": "Website",
  "owner.name": "Priya Patel",
  "owner.email": "priya@company.com",
  "owner.phone": "+91 99887 76655",
};

export function resolveVariables(text: string, data: Record<string, string> = SAMPLE_DATA): string {
  return text.replace(/\{\{([^}]+)\}\}/g, (match, key) => data[key.trim()] ?? match);
}
