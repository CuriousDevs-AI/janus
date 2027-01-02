import type { Ticket, TicketPriority } from "@/lib/types";

/**
 * The time left on a ticket, from when the server says it is due: it runs day and night, by the
 * ticket's priority, until the ticket is resolved or closed.
 */

/** Minutes a ticket may take; backend/janus_api/support/router.py (TIME_ALLOWED) decides them. */
export const MINUTES_ALLOWED: Record<TicketPriority, number> = { urgent: 60, high: 240, medium: 480, low: 480 };

export type SlaState = "none" | "breached" | "due soon" | "on track";
type Timed = Pick<Ticket, "status"> & { dueAt?: string | null };

/** Minutes until it is due, less than zero once it is late; null when its clock has stopped. */
export function minutesLeft(ticket: Timed, now: number): number | null {
  if (!ticket.dueAt || ticket.status === "resolved" || ticket.status === "closed") return null;
  const left = (new Date(ticket.dueAt).getTime() - now) / 60_000;
  return left > 0 ? Math.ceil(left) : Math.floor(left);
}

export function slaStateAt(ticket: Timed, now: number): SlaState {
  const left = minutesLeft(ticket, now);
  if (left === null) return "none";
  return left <= 0 ? "breached" : left <= 60 ? "due soon" : "on track";
}

const span = (minutes: number) =>
  minutes < 60 ? `${minutes}m` : minutes < 48 * 60 ? `${Math.floor(minutes / 60)}h${minutes % 60 ? ` ${minutes % 60}m` : ""}` : `${Math.floor(minutes / 1440)}d`;

/** "3h 20m left", "15m late", or a dash when its clock has stopped. */
export function timeLeft(ticket: Timed, now: number): string {
  const left = minutesLeft(ticket, now);
  if (left === null) return "—";
  return left > 0 ? `${span(left)} left` : left === 0 ? "Due now" : `${span(-left)} late`;
}
