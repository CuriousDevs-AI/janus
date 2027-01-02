"use client";

import { api, APIError, message } from "@/lib/api/client";
import { saveOnce } from "@/lib/api/save-once";
import { useAppStore } from "@/lib/stores/app-store";
import { storeOpened } from "@/lib/stores/workspace-storage";
import type { Ticket, TicketPriority, TicketStatus } from "@/lib/types";

/**
 * Support ticket number, status, assignee, due time, resolution, notes and replies are recorded on the
 * server, which checks who may change them, gives each ticket its number and writes its history and
 * the audit row. Conversations and handoffs stay on the screen. Each change goes to the server first and reaches the screen only when
 * the server accepts it.
 */

export interface ServerTicket {
  id: string;
  external_key: string;
  number: string;
  subject: string;
  description: string | null;
  customer: string | null;
  contact_id: string | null;
  priority: TicketPriority;
  status: TicketStatus;
  assignee: string | null;
  resolution: string | null;
  raised_on: string;
  opened_at: string;
  due_at: string;
  resolved_at: string | null;
  updated_at: string;
}

/** One line of a ticket's history. */
export interface TicketEntry {
  id: string;
  kind: "event" | "note" | "reply" | "solution";
  via: ReplyVia | null;
  text: string;
  author: string | null;
  at: string;
}
export type ReplyVia = "email" | "phone" | "whatsapp" | "in_person";

type NewTicket = { customerId: string; customerName?: string; subject: string; description: string; priority: TicketPriority };

const pathFor = (id: string, step?: string) =>
  step ? `/support/tickets/${encodeURIComponent(id)}/${step}` : "/support/tickets";

/** A ticket the server has and this screen does not (opened in another browser, by API or by a workflow):
 * no conversation is recorded with it on the server, so it shows without one. */
const clock = (row: ServerTicket) => ({ customerName: row.customer ?? undefined, dueAt: row.due_at, createdAt: row.opened_at, updatedAt: row.updated_at, resolvedAt: row.resolved_at ?? undefined });

function fromServer(row: ServerTicket): Ticket {
  return {
    id: row.external_key, number: row.number, customerId: row.contact_id ?? "", subject: row.subject, description: row.description ?? "",
    priority: row.priority, status: row.status, assigneeId: row.assignee ?? undefined, closedReason: row.resolution ?? undefined,
    knowledgeUsed: [], actions: [], ...clock(row), conversationId: "",
  };
}

/** A server ticket as the screen shows it: the screen's own copy (its conversation) with the
 * server's number, subject, times, status, assignee, description and resolution, or the server's alone. */
export function withServerState(row: ServerTicket, ticket: Ticket | undefined): Ticket {
  // One that came from the server (it has no conversation here) is taken from it whole.
  if (!ticket || !ticket.conversationId) return fromServer(row);
  return { ...ticket, ...clock(row), number: row.number, subject: row.subject, status: row.status, assigneeId: row.assignee ?? undefined, description: row.description ?? ticket.description, closedReason: row.resolution ?? undefined };
}

/** Copies the server's state onto the screen's tickets, and adds those the screen does not have. */
function applyServerState(rows: ServerTicket[]) {
  useAppStore.setState((state) => {
    const byKey = new Map(rows.map((row) => [row.external_key, row]));
    const tickets = state.tickets.map((ticket) => {
      const row = byKey.get(ticket.id);
      return row ? withServerState(row, ticket) : ticket;
    });
    const known = new Set(state.tickets.map((ticket) => ticket.id));
    return { tickets: [...tickets, ...rows.filter((row) => !known.has(row.external_key)).map(fromServer)] };
  });
}

function bookTicket(ticket: Ticket, customer?: string): Promise<ServerTicket> {
  return api<ServerTicket>(pathFor(ticket.id), {
    method: "POST",
    body: JSON.stringify({
      external_key: ticket.id,
      subject: ticket.subject,
      description: ticket.description || null,
      customer: customer || null,
      // The CRM customer's id links the ticket, so their erasure finds it; sample ids are not sent.
      contact_id: /^\d{1,18}$/.test(ticket.customerId) ? ticket.customerId : null,
      priority: ticket.priority,
      status: ticket.status,
    }),
  });
}

/** The customer's details were erased on their request: the ticket cannot be booked, and what this screen
 * still holds of it goes too. */
const customerErased = (error: unknown) => error instanceof APIError && error.code === "customer_erased";

function dropTicket({ id, conversationId }: Ticket) {
  useAppStore.setState((state) => ({
    tickets: state.tickets.filter((ticket) => ticket.id !== id),
    conversations: state.conversations.filter((conversation) => conversation.id !== conversationId),
    messages: state.messages.filter((item) => item.conversationId !== conversationId),
    activities: state.activities.filter((activity) => activity.relatedId !== id),
  }));
}

/**
 * Loads the company's tickets and books any screen ticket the server does not have yet, so a ticket is
 * never kept only in this browser, and every ticket the server has is on the screen.
 */
export function syncSupportTickets(): Promise<void> {
  // A second caller while a sync runs waits for it, so the same tickets are not sent twice.
  if (!syncing) {
    syncing = loadSupportTickets().finally(() => {
      syncing = null;
    });
  }
  return syncing;
}

let syncing: Promise<void> | null = null;

async function loadSupportTickets(): Promise<void> {
  // Fetch all pages so every server ticket is known locally.
  const all: ServerTicket[] = [];
  let afterId: number | undefined;
  for (;;) {
    const page = await api<ServerTicket[]>(
      `${pathFor("")}?limit=100${afterId !== undefined ? `&after_id=${afterId}` : ""}`,
    );
    all.push(...page);
    if (page.length < 100) break;
    afterId = Number(page[page.length - 1].id);
  }
  await storeOpened(useAppStore);
  const known = new Set(all.map((row) => row.external_key));
  const missing = useAppStore.getState().tickets.filter((ticket) => !known.has(ticket.id));
  const booked: ServerTicket[] = [];
  for (const ticket of missing) {
    try {
      booked.push(await bookTicket(ticket));
    } catch (error: unknown) {
      if (!customerErased(error)) throw error;
      dropTicket(ticket);
    }
  }
  applyServerState([...all, ...booked]);
}

/**
 * Opens a ticket on the screen and books it on the server. If the server refuses, the ticket stays on
 * screen and the next sync books it, and the returned message says so.
 */
export async function createSupportTicket(input: NewTicket): Promise<{ id: string; error: string | null }> {
  const id = useAppStore.getState().createTicket(input);
  const ticket = useAppStore.getState().tickets.find((item) => item.id === id);
  if (!ticket) return { id, error: null };
  try {
    applyServerState([await bookTicket(ticket, input.customerName)]);
    return { id, error: null };
  } catch (error: unknown) {
    if (customerErased(error)) {
      dropTicket(ticket);
      return { id, error: message(error) };
    }
    return { id, error: `${message(error)} It is kept here and sent with the next sync.` };
  }
}

/** Sends one change to the server, then applies it on the screen. Returns the refusal message, or null. */
async function record(id: string, step: string, data: unknown, apply: () => void): Promise<string | null> {
  let row: ServerTicket;
  try {
    row = await api<ServerTicket>(pathFor(id, step), { method: "POST", body: JSON.stringify(data) });
  } catch (error: unknown) {
    return message(error);
  }
  apply();
  applyServerState([row]);
  return null;
}

const setStatus = (id: string, status: TicketStatus, more: Record<string, string | undefined> = {}) =>
  record(id, "status", { status, ...more }, () => useAppStore.getState().updateTicketStatus(id, status));

/** Hands a ticket to someone who works tickets, saying why. */
export const escalateSupportTicket = (id: string, to: string, reason: string) => setStatus(id, "escalated", { to, reason });
/** Closes a ticket; one that was not resolved needs the reason. */
export const closeSupportTicket = (id: string, reason?: string) => setStatus(id, "closed", { reason });
/** Opens a solved ticket again: it gets its time afresh. */
export const reopenSupportTicket = (id: string) => setStatus(id, "open");

export const assignSupportTicket = (id: string, assignee: string, by?: string) =>
  record(id, "assign", { assignee }, () => useAppStore.getState().assignTicket(id, assignee, by));

export const resolveSupportTicket = (id: string, solution: string) =>
  record(id, "resolve", { reason: solution }, () => useAppStore.getState().resolveTicket(id, solution));

/** Writes a note only the team reads. Returns the refusal message, or null. */
export const addTicketNote = (id: string, text: string) =>
  saveOnce<TicketEntry>(pathFor(id, "notes"), { text }, () => undefined).then(() => null, message);

/** Answers the customer: by email it is sent, otherwise it records an answer already given. */
export const replyToTicket = (id: string, text: string, via: ReplyVia): Promise<{ error: string } | { error: null; delivered: boolean }> =>
  saveOnce<{ entry: TicketEntry; delivered: boolean }>(pathFor(id, "replies"), { text, via }, () => undefined).then(
    (row) => ({ error: null, delivered: row.delivered }),
    (error: unknown) => ({ error: message(error) }),
  );

/** Moves the ticket to in progress and assigns it to the person taking over the conversation. */
export async function takeOverSupportTicket(id: string, userId: string): Promise<string | null> {
  const moved = await record(id, "status", { status: "in_progress" }, () => undefined);
  if (moved) return moved;
  return record(id, "assign", { assignee: userId }, () => useAppStore.getState().takeOverConversation(id));
}
