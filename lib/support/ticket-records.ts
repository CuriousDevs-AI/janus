"use client";

import { api, APIError, message } from "@/lib/api/client";
import { companyTimeToIso } from "@/lib/format";
import { useAppStore } from "@/lib/stores/app-store";
import type { Ticket, TicketPriority, TicketStatus } from "@/lib/types";

/**
 * Support ticket number, status, assignee and resolution are recorded on the server, which checks who
 * may change them, gives each ticket its number and writes the audit row. Conversations, handoffs and
 * SLA timers stay on the screen. Each change goes to the server first and reaches the screen only when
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
}

type NewTicket = { customerId: string; customerName?: string; subject: string; description: string; priority: TicketPriority };

const pathFor = (id: string, step?: string) =>
  step ? `/support/tickets/${encodeURIComponent(id)}/${step}` : "/support/tickets";

/** A ticket the server has and this screen does not (opened in another browser, by API or by a workflow):
 * no customer or conversation is recorded with it on the server, so it shows without them. */
function fromServer(row: ServerTicket): Ticket {
  // The server keeps only the day it was raised: the start of that day in the company.
  const raised = companyTimeToIso(row.raised_on, "00:00");
  return {
    id: row.external_key, number: row.number, customerId: "", subject: row.subject, description: row.description ?? "",
    priority: row.priority, status: row.status, assigneeId: row.assignee ?? undefined, closedReason: row.resolution ?? undefined,
    knowledgeUsed: [], actions: [], slaMinutesRemaining: null, createdAt: raised, updatedAt: raised, conversationId: "",
  };
}

/** A server ticket as the screen shows it: the screen's own copy (its conversation and SLA timer) with the
 * server's number, subject, status, assignee, description and resolution, or the server's alone. */
export function withServerState(row: ServerTicket, ticket: Ticket | undefined): Ticket {
  // One that came from the server (it has no conversation here) is taken from it whole.
  if (!ticket || !ticket.conversationId) return fromServer(row);
  return { ...ticket, number: row.number, subject: row.subject, status: row.status, assigneeId: row.assignee ?? undefined, description: row.description ?? ticket.description, closedReason: row.resolution ?? undefined };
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

/** The screen's own copy, once loaded: it arrives whole, so tickets added before it would be lost. */
const screenLoaded = () => new Promise<void>((resolve) => {
  if (useAppStore.persist.hasHydrated()) return resolve();
  const stop = useAppStore.persist.onFinishHydration(() => { stop(); resolve(); });
});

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
  await screenLoaded();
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
  try {
    await api<ServerTicket>(pathFor(id, step), { method: "POST", body: JSON.stringify(data) });
  } catch (error: unknown) {
    return message(error);
  }
  apply();
  return null;
}

export const setSupportTicketStatus = (id: string, status: Exclude<TicketStatus, "resolved">) =>
  record(id, "status", { status }, () => useAppStore.getState().updateTicketStatus(id, status));

export const assignSupportTicket = (id: string, assignee: string, by?: string) =>
  record(id, "assign", { assignee }, () => useAppStore.getState().assignTicket(id, assignee, by));

export const resolveSupportTicket = (id: string, reason?: string) =>
  record(id, "resolve", { reason: reason ?? null }, () => useAppStore.getState().resolveTicket(id, reason));

/** Moves the ticket to in progress and assigns it to the person taking over the conversation. */
export async function takeOverSupportTicket(id: string, userId: string): Promise<string | null> {
  const moved = await record(id, "status", { status: "in_progress" }, () => undefined);
  if (moved) return moved;
  return record(id, "assign", { assignee: userId }, () => useAppStore.getState().takeOverConversation(id));
}
