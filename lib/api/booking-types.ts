/** Shapes of the booking link API (backend/janus_api/calendars/booking.py). */

export type QuestionMode = "required" | "optional" | "off";
export type LocationKind = "phone" | "meet" | "office";
export type WorkingHours = Record<string, string[][]>;

export interface Person { id: string; name: string }

export interface BookingPage {
  id: string;
  slug: string;
  url: string;
  title: string;
  description: string;
  durations: number[];
  timezone: string;
  workingHours: WorkingHours;
  bufferBefore: number;
  bufferAfter: number;
  minNoticeMinutes: number;
  maxDaysAhead: number;
  questions: { email: QuestionMode; requirement: QuestionMode };
  locationKind: LocationKind;
  locationDetail: string;
  owner: Person;
  teamMembers: Person[];
  crmId: string | null;
  whatsappTemplateId: string | null;
  active: boolean;
  upcoming: number;
  createdAt: string;
}

export interface BookingRow {
  id: string;
  pageId: string;
  pageTitle: string;
  name: string;
  phone: string | null;
  email: string | null;
  requirement: string;
  startsAt: string;
  endsAt: string;
  status: "confirmed" | "cancelled";
  assignedTo: Person;
  leadId: string | null;
  activityId: string | null;
  emailStatus: string;
  whatsappStatus: string;
  createdAt: string;
}

export interface BookingOptions {
  people: Person[];
  whatsappTemplates: Person[];
  companyTimezone: { id: string }[];
}

export interface PublicBookingPage {
  company: string;
  title: string;
  description: string;
  host: string;
  durations: number[];
  timezone: string;
  locationKind: LocationKind;
  locationLabel: string;
  questions: { email: QuestionMode; requirement: QuestionMode };
  maxDaysAhead: number;
  whatsappOffered: boolean;
}

export interface SlotDay { date: string; slots: string[] }
export interface SlotsResponse { timezone: string; duration: number; lastDay: string; days: SlotDay[] }

export interface ManagedBooking {
  company: string;
  title: string;
  slug: string;
  host: string;
  name: string;
  startsAt: string;
  endsAt: string;
  duration: number;
  timezone: string;
  status: "confirmed" | "cancelled";
  location: string;
  canChange: boolean;
  manageUrl?: string;
}

export const DAYS: { key: string; label: string }[] = [
  { key: "mon", label: "Monday" },
  { key: "tue", label: "Tuesday" },
  { key: "wed", label: "Wednesday" },
  { key: "thu", label: "Thursday" },
  { key: "fri", label: "Friday" },
  { key: "sat", label: "Saturday" },
  { key: "sun", label: "Sunday" },
];

export const LOCATION_LABELS: Record<LocationKind, string> = {
  phone: "Phone call",
  meet: "Google Meet",
  office: "At the office",
};

export function zoneLabel(zone: string): string {
  return zone === "Asia/Kolkata" || zone === "Asia/Calcutta" ? "India time (IST)" : zone.replace(/_/g, " ");
}
