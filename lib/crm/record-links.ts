"use client";

import * as React from "react";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { mayOpenWorkspace } from "@/lib/access";
import { customersFromLeads } from "@/lib/crm/customers-from-leads";
import { useAppStore } from "@/lib/stores/app-store";
import { syncSupportTickets } from "@/lib/support/ticket-records";
import type { Lead } from "@/lib/api/types";

/**
 * Shared record links (plan §4.3). A workspace record points at a CRM record by id, and the CRM
 * records are read from here, so every module offers the same choices. Links are optional: a record
 * without one stays valid.
 */

export interface LinkOption { id: string; label: string }

const closedTicket = (status: string) => status === "resolved" || status === "closed";

export function useCrmLinkOptions() {
  const session = useSession();
  const canReadLeads = can(session, "leads:read_own") || can(session, "leads:read_team");
  // Tickets are read by whoever may open Customer Support (the support API's own check).
  const canReadTickets = mayOpenWorkspace("customer-support", session.permissions);
  const tickets = useAppStore((state) => state.tickets);
  const leads = useApi<Lead[]>(canReadLeads ? "/leads?limit=100&after_id=0" : null);
  const deals = useApi<{ id: string; name: string; customerName: string }[]>(canReadLeads ? "/deals?limit=100&after_id=0" : null);
  React.useEffect(() => {
    if (canReadTickets) syncSupportTickets().catch(() => { /* the choices stay as they are */ });
  }, [canReadTickets]);
  const customers = customersFromLeads(leads.data ?? []).map((c): LinkOption => ({ id: c.id, label: c.name }));
  return {
    customers,
    deals: (deals.data ?? []).map((d): LinkOption => ({ id: d.id, label: `${d.name} · ${d.customerName}` })),
    tickets: tickets.map((t): LinkOption => ({ id: t.id, label: `${t.number} · ${t.subject}` })),
    openTickets: tickets.filter((t) => !closedTicket(t.status)).map((t): LinkOption => ({ id: t.id, label: `${t.number} · ${t.subject}` })),
  };
}

/** The CRM record's label for an id, or null when the link is empty or the record is gone. */
export function linkedLabel(options: LinkOption[], id: string | undefined): string | null {
  if (!id) return null;
  return options.find((o) => o.id === id)?.label ?? null;
}
