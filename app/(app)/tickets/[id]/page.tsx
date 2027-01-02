"use client";

import * as React from "react";
import { useCrmAccess } from "@/lib/crm/use-crm-access";
import { use } from "react";
import Link from "next/link";
import { toast } from "sonner";
import {
  UserRoundCog,
  CheckCircle2,
  ArrowUpCircle,
  XCircle,
  RotateCcw,
  UserRound,
  Send,
  ArrowUpRight,
  Clock,
  MessageSquare,
} from "lucide-react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { useAppStore, useCompany } from "@/lib/stores/app-store";
import { useApi } from "@/lib/api/use-api";
import type { Lead } from "@/lib/api/types";
import { customersFromLeads } from "@/lib/crm/customers-from-leads";
import { message } from "@/lib/api/client";
import {
  assignSupportTicket,
  closeSupportTicket,
  reopenSupportTicket,
  syncSupportTickets,
  takeOverSupportTicket,
} from "@/lib/support/ticket-records";
import { TicketHistory } from "@/components/support/ticket-history";
import { TicketStepDialog, type TicketStep } from "@/components/support/ticket-step-dialog";
import { slaStateAt, timeLeft } from "@/lib/support/sla";
import { useNow } from "@/lib/support/use-sla";
import { useSession } from "@/components/auth/session-provider";
import { CustomerAvatar } from "@/components/shared/customer-avatar";
import { TicketStatusBadge, TicketPriorityBadge } from "@/components/shared/status-badge";
import { AIConfidence } from "@/components/shared/ai-indicator";
import { ConversationPanel } from "@/components/inbox/conversation-panel";
import { formatRelativeTime, formatDateTime, cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { TicketsNotAvailable, useCanWorkTickets } from "@/components/support/tickets-access";

function TicketDetailPageContent({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const session = useSession();
  const now = useNow();
  const [step, setStep] = React.useState<TicketStep | null>(null);
  const access = useCrmAccess();
  const found = useAppStore((s) => s.tickets.find((t) => t.id === id));
  const ticket = found && access.ticketVisible(found) ? found : undefined;
  const leadsApi = useApi<Lead[]>("/leads?limit=100&after_id=0");
  const customer = customersFromLeads(leadsApi.data ?? []).find((c) => c.id === ticket?.customerId);
  const messages = useAppStore((s) => s.messages);
  const ticketsStore = useAppStore((s) => s.tickets);
  const otherTickets = ticket?.customerId ? ticketsStore.filter((t) => t.customerId === ticket.customerId && t.id !== ticket.id) : [];
  const company = useCompany(customer?.companyId);
  // Everyone in the company, names only: any member may assign, not only those who manage members.
  const membersApi = useApi<{ id: number; name: string }[]>("/team/people");

  React.useEffect(() => {
    syncSupportTickets().catch((error: unknown) => toast.error(message(error)));
  }, []);

  if (!ticket) {
    return (
      <div className="mx-auto flex max-w-[1200px] flex-col items-center gap-2 px-6 py-16 text-center">
        <p className="text-[14px] font-medium text-foreground">Ticket not found</p>
        <Button size="sm" variant="secondary" asChild>
          <Link href="/workspace/customer-support?view=tickets">Back to tickets</Link>
        </Button>
      </div>
    );
  }

  const people = (membersApi.data ?? []).map((m) => ({ id: String(m.id), name: m.name }));
  const assignee = people.find((p) => p.id === ticket.assigneeId);
  const showHandoff = !!ticket.handoff && !["resolved", "closed"].includes(ticket.status);
  const showAiSupport = !showHandoff && ["open", "ai_handling", "waiting_customer"].includes(ticket.status) && ticket.aiConfidence !== undefined;

  const done = ticket.status === "resolved" || ticket.status === "closed";
  const late = slaStateAt(ticket, now);
  // A chat nobody has written in is not shown: the ticket's own replies and history are below.
  const hasChat = messages.some((item) => item.conversationId === ticket.conversationId);

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-5 px-6 py-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-[22px] font-semibold tracking-tight text-foreground">
              Ticket {ticket.number}
            </h1>
            <TicketStatusBadge status={ticket.status} />
          </div>
          <p className="text-[13px] text-muted-foreground">{ticket.subject}</p>
          {ticket.description && <p className="mt-1 text-[13px] text-foreground">{ticket.description}</p>}
          {customer && <Link href={`/customers/${customer.id}`} className="text-[12px] text-muted-foreground hover:text-accent">
            {[customer.name, company?.name].filter(Boolean).join(" · ")}
          </Link>}
        </div>
        <div className="flex items-center gap-2">
          <TicketPriorityBadge priority={ticket.priority} />
          {!done && (
            <span className={cn("flex items-center gap-1 text-[12px]", late === "breached" ? "font-medium text-danger" : late === "due soon" ? "text-warning" : "text-muted-foreground")} title={ticket.dueAt ? `Due ${formatDateTime(ticket.dueAt)}` : undefined}>
              <Clock className="size-3.5" />
              {timeLeft(ticket, now)}
            </span>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant="secondary"
          disabled={done}
          onClick={() => setStep("resolve")}
        >
          <CheckCircle2 className="size-3.5" />
          Resolve
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={done}
          onClick={() => setStep("escalate")}
        >
          <ArrowUpCircle className="size-3.5" />
          Escalate
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="sm" variant="secondary">
              <UserRoundCog className="size-3.5" />
              Assign
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {people.length === 0 ? <DropdownMenuItem disabled>No teammates to assign</DropdownMenuItem> : null}
            {people.map((u) => (
              <DropdownMenuItem key={u.id} onSelect={() => { void assignSupportTicket(ticket.id, u.id).then((error) => (error ? toast.error(error) : toast.success(`Assigned to ${u.name}`))); }}>
                {u.name}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button
          size="sm"
          variant="ghost"
          disabled={ticket.status === "closed"}
          onClick={() => {
            // A resolved one already says how it was solved.
            if (ticket.status !== "resolved") setStep("close");
            else void closeSupportTicket(ticket.id).then((error) => (error ? toast.error(error) : toast.success("Ticket closed")));
          }}
        >
          <XCircle className="size-3.5" />
          Close
        </Button>
        {done && (
          <Button size="sm" variant="ghost" onClick={() => { void reopenSupportTicket(ticket.id).then((error) => (error ? toast.error(error) : toast.success("Ticket opened again"))); }}>
            <RotateCcw className="size-3.5" />
            Reopen
          </Button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[1fr_320px]">
        <div className="flex flex-col gap-4">
          {showHandoff && ticket.handoff && (
            <div className="rounded-lg border border-warning/40 bg-warning-muted p-4">
              <div className="mb-2 flex items-center gap-1.5">
                <UserRound className="size-4 text-warning" />
                <span className="text-[13px] font-semibold text-foreground">Human assistance requested</span>
              </div>
              <p className="mb-3 text-[12.5px] text-muted-foreground">
                Reason: <span className="text-foreground">{ticket.handoff.reason}</span>
              </p>
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">AI summary</p>
              <p className="mb-3 text-[13px] text-foreground">{ticket.handoff.summary}</p>
              <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Previous actions</p>
              <ol className="mb-3 flex flex-col gap-1">
                {ticket.handoff.previousActions.map((a, i) => (
                  <li key={i} className="text-[12.5px] text-muted-foreground">
                    {i + 1}. {a}
                  </li>
                ))}
              </ol>
              <p className="mb-3 text-[12.5px]">
                <span className="font-semibold text-foreground">Suggested next action: </span>
                <span className="text-muted-foreground">{ticket.handoff.suggestedNextAction}</span>
              </p>
              {ticket.handoff.takenOverBy ? (
                <Badge variant="info">
                  Taken over by {people.find((p) => p.id === ticket.handoff!.takenOverBy)?.name ?? "a teammate"} · {formatRelativeTime(ticket.handoff.takenOverAt!)}
                </Badge>
              ) : (
                <Button
                  size="sm"
                  onClick={() => {
                    void takeOverSupportTicket(ticket.id, session.user.id).then((error) =>
                      error
                        ? toast.error(error)
                        : toast.success("You're now handling this conversation", { description: "AI has stopped sending automated messages." }),
                    );
                  }}
                >
                  <UserRound className="size-3.5" />
                  Take Over Conversation
                </Button>
              )}
            </div>
          )}

          {showAiSupport && (
            <div className="rounded-lg border border-accent-border bg-accent-muted p-4">
              <div className="mb-2 flex items-center gap-1.5">
                <CuriousdevsLogo className="size-3.5 text-accent" />
                <span className="text-[11px] font-semibold uppercase tracking-wide text-accent">AI Support</span>
              </div>
              <p className="mb-1 text-[11px] font-medium text-muted-foreground">Current understanding</p>
              <p className="mb-3 text-[13px] text-foreground">{ticket.description}</p>
              {ticket.knowledgeUsed.length > 0 && (
                <>
                  <p className="mb-1 text-[11px] font-medium text-muted-foreground">Knowledge retrieved</p>
                  <div className="mb-3 flex flex-wrap gap-1.5">
                    {ticket.knowledgeUsed.map((k) => (
                      <Badge key={k} variant="neutral">
                        {k}
                      </Badge>
                    ))}
                  </div>
                </>
              )}
              <div className="flex items-center justify-between">
                <p className="text-[12px] text-muted-foreground">Confidence</p>
                {ticket.aiConfidence !== undefined && <AIConfidence value={ticket.aiConfidence} />}
              </div>
              <div className="mt-3 flex items-center gap-2">
                <Button size="sm" variant="secondary" onClick={() => document.getElementById("ticket-message")?.focus()}>
                  <Send className="size-3.5" />
                  Reply
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setStep("escalate")}
                >
                  <ArrowUpCircle className="size-3.5" />
                  Escalate
                </Button>
              </div>
            </div>
          )}

          <TicketHistory key={ticket.id} ticket={ticket} />

          {ticket.conversationId && hasChat ? (
            <div className="h-[360px] overflow-hidden rounded-lg border border-border sm:h-[560px]">
              <ConversationPanel conversationId={ticket.conversationId} readOnly />
            </div>
          ) : (
            <div className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border p-8 text-center">
              <MessageSquare className="size-5 text-muted-foreground" />
              <p className="text-sm font-medium">No chat behind this ticket</p>
              <p className="max-w-sm text-xs text-muted-foreground">It was opened by hand, so there is no conversation to show. Its replies, notes and steps are in the history above.</p>
            </div>
          )}
        </div>

        <div className="flex flex-col gap-4">
          <div className="rounded-lg border border-border bg-surface p-4">
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Customer</p>
            {customer ? <div className="flex items-center gap-2">
              <CustomerAvatar name={customer.name} color={customer.avatarColor} />
              <div>
                <Link href={`/customers/${customer.id}`} className="text-[13px] font-medium text-foreground hover:text-accent">
                  {customer.name}
                </Link>
                <p className="text-[11px] text-muted-foreground">{company?.name}</p>
              </div>
            </div> : <p className="text-[13px] text-muted-foreground">{ticket.customerName ?? "Not recorded with this ticket."}</p>}
            <div className="mt-3 flex flex-col gap-1.5 text-[12px]">
              <div className="flex justify-between"><span className="text-muted-foreground">Assignee</span><span className="text-foreground">{assignee?.name ?? "Unassigned"}</span></div>
              <div className="flex justify-between"><span className="text-muted-foreground">Created</span><span className="text-foreground">{formatDateTime(ticket.createdAt)}</span></div>
              <div className="flex justify-between"><span className="text-muted-foreground">Updated</span><span className="text-foreground">{formatRelativeTime(ticket.updatedAt)}</span></div>
              {ticket.resolvedAt && <div className="flex justify-between"><span className="text-muted-foreground">Resolved</span><span className="text-foreground">{formatDateTime(ticket.resolvedAt)}</span></div>}
            </div>
          </div>

          {ticket.actions.length > 0 && (
            <div className="rounded-lg border border-border bg-surface p-4">
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Actions taken</p>
              <div className="flex flex-col gap-2">
                {ticket.actions.map((a) => (
                  <div key={a.id} className="text-[12px]">
                    <p className="text-foreground">{a.label}</p>
                    <p className="text-[11px] text-muted-foreground">
                      {a.actor.type === "ai" ? a.actor.agentName : a.actor.type === "human" ? a.actor.userName : "Customer"} · {formatRelativeTime(a.createdAt)}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {otherTickets.length > 0 && (
            <div className="rounded-lg border border-border bg-surface p-4">
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Previous tickets</p>
              <div className="flex flex-col gap-1.5">
                {otherTickets.map((t) => (
                  <Link key={t.id} href={`/tickets/${t.id}`} className="flex items-center justify-between gap-2 rounded-md px-1.5 py-1 hover:bg-surface-2">
                    <span className="truncate text-[12px] text-foreground">{t.number} {t.subject}</span>
                    <ArrowUpRight className="size-3 shrink-0 text-muted-foreground" />
                  </Link>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
      {step && <TicketStepDialog ticket={ticket} step={step} onClose={() => setStep(null)} />}
    </div>
  );
}

export default function TicketDetailPage({ params }: { params: Promise<{ id: string }> }) {
  // Only people who can work tickets open them; others get a plain message, not a refused request.
  const allowed = useCanWorkTickets();
  return allowed ? <TicketDetailPageContent params={params} /> : <TicketsNotAvailable />;
}
