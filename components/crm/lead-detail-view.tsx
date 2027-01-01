"use client";

import React, { cloneElement, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  ArrowLeft, Building2, CalendarClock, CheckCircle2, ChevronDown, ChevronRight, ClipboardList,
  Clock3, ExternalLink, FileText, IndianRupee, Loader2, Mail, MessageCircle, MessageSquareText,
  Pencil, Phone, Plus, Send, StickyNote, Video,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { can } from "@/lib/permissions";
import { useApi } from "@/lib/api/use-api";
import { rememberOpenedLead } from "@/lib/offline/sync";
import { LeadScoreBadge } from "@/components/crm/leads/lead-score-badge";
import { FieldLock } from "@/components/crm/field-lock";
import { useFieldAccess } from "@/lib/crm/field-access";
import type { Activity, Contact, CrmTag, Deal, DealEvent, DealItem, Lead, LeadEvent, LeadNote, LeadScore } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { ActivityForm } from "@/components/crm/activity-form";
import { AIRecordPanel } from "@/components/crm/ai-record-panel";
import { CrmDocuments } from "@/components/crm/crm-documents";
import { CustomFieldsCard } from "@/components/crm/custom-fields-card";
import { LayoutFormSections, leadBuiltins, usePageArrangement } from "@/components/crm/layout-details";
import { RelatedRecords } from "@/components/crm/custom-objects/related-records";
import { lastActivity, trackingDetail, trackingLine, useTrackedEmails } from "@/components/crm/email-tracking";
import { DealItemsEditor } from "@/components/crm/deal-items";
import { FollowUpBox, followUpWords } from "@/components/crm/follow-up";
import { TagsManager } from "@/components/crm/tags-manager";
import { ContactConversation } from "@/components/chat/contact-conversation";
import { CustomerCalls } from "@/components/calls/customer-call";
import { CallRecordings } from "@/components/calls/call-recordings";
import { LeadDeal } from "@/components/crm/deals/deal-form";
import { dealChanges } from "@/components/crm/deals/deal-changes";
import { WhatsAppButton } from "@/components/inbox/whatsapp-button";
import { SourceBadge } from "@/components/shared/source-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { lostWords } from "@/lib/crm/lost-reasons";
import { LEAD_STAGES as stages, TERMINAL_LEAD_STAGES, stageLabel as label, stageBadgeVariant as stageVariant } from "@/lib/crm/lead-stages";
import { cn, formatDateTime } from "@/lib/utils";
import { formatDate, formatNumber } from "@/lib/format";
import { notesCursor, useOlderNotes } from "@/lib/hooks/use-older-notes";
import { LoadOlderNotes } from "@/components/crm/load-older-notes";
import { formatPhone } from "@/lib/phone";

/** Links inside CRM & Sales keep the workspace. */
const IN_CRM = "workspace=crm-sales";

function initials(value: string) {
  return value.split(" ").filter(Boolean).slice(0, 2).map((part) => part[0]?.toUpperCase()).join("") || "L";
}

function leadChangeDetail(event: LeadEvent): string {
  const d = event.details;
  const lines: string[] = [];
  if (d.from_stage && d.to_stage && d.from_stage !== d.to_stage) lines.push(`Stage: ${label(String(d.from_stage))} → ${label(String(d.to_stage))}`);
  if (d.from_name && d.to_name && d.from_name !== d.to_name) lines.push(`Name: "${d.from_name}" → "${d.to_name}"`);
  if (d.from_phone !== undefined && d.to_phone !== undefined && d.from_phone !== d.to_phone) lines.push(`Phone: ${d.from_phone || "none"} → ${d.to_phone || "none"}`);
  if (d.from_email !== undefined && d.to_email !== undefined && d.from_email !== d.to_email) lines.push(`Email: ${d.from_email || "none"} → ${d.to_email || "none"}`);
  if (d.from_company !== undefined && d.to_company !== undefined && d.from_company !== d.to_company) lines.push(`Company: ${d.from_company || "none"} → ${d.to_company || "none"}`);
  if (d.from_requirement !== undefined && d.to_requirement !== undefined && d.from_requirement !== d.to_requirement) lines.push("Requirement updated");
  if (d.lost_category) lines.push(`Lost: ${lostWords(String(d.lost_category), "")}`);
  if (event.userName) lines.push(`by ${event.userName}`);
  return lines.join(" · ") || "Lead details updated.";
}

/** How long ago the lead came in: "Today", "3 days", "2 months". */
function leadAge(createdAt: string) {
  const days = Math.floor((Date.now() - Date.parse(createdAt)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "1 day";
  if (days < 30) return `${days} days`;
  const months = Math.floor(days / 30);
  return months === 1 ? "1 month" : `${months} months`;
}

const NOTE_TITLE: Record<string, string> = { lead: "Follow-up", deal: "Note on the deal", customer: "Note on the customer" };

function TimelineItem({ icon, title, detail, time, tone = "accent", isLast = false }: {
  icon: ReactNode; title: string; detail: string; time: string;
  tone?: "accent" | "success" | "info" | "warning"; isLast?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const dotColor = { accent: "bg-accent", success: "bg-success", info: "bg-info", warning: "bg-warning" };
  const iconColor = { accent: "text-accent", success: "text-success", info: "text-info", warning: "text-warning" };
  return (
    <div className="relative flex gap-3.5 pb-5 last:pb-0">
      {!isLast && <div className="absolute bottom-0 left-[13px] top-7 w-px bg-border" />}
      <div className={`relative z-10 mt-0.5 flex size-[26px] shrink-0 items-center justify-center rounded-full border-2 border-background ${dotColor[tone]}/15`}>
        <div className={`shrink-0 ${iconColor[tone]}`}>{icon}</div>
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-[13px] font-medium text-foreground">{title}</p>
          <time className="text-[11px] text-muted-foreground">{time}</time>
        </div>
        <button type="button" onClick={() => setOpen(!open)} className="mt-0.5 flex items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
          <ChevronDown className={`size-3 transition-transform ${open ? "rotate-180" : ""}`} />
          {open ? "Hide details" : "Show details"}
        </button>
        {open && (
          <div className="mt-1.5 border border-border bg-surface-2 px-3 py-2">
            <p className="whitespace-pre-wrap text-xs leading-5 text-muted-foreground">{detail}</p>
          </div>
        )}
      </div>
    </div>
  );
}

/** Reaching the customer: WhatsApp opens the conversation in Chats; the rest open device apps. */
function FollowUpActions({ contact }: { contact: Contact }) {
  const phone = contact.phone?.replace(/[^\d+]/g, "") || "";
  const email = contact.email?.trim() || "";
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="sm"><Send className="size-3.5" /> Follow up</Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 bg-surface p-0 shadow-2xl">
        <div className="border-b border-border px-3 py-3">
          <p className="text-sm font-semibold">Choose a channel</p>
          <p className="mt-0.5 text-xs text-muted-foreground">Start the next conversation from this lead.</p>
        </div>
        <div className="space-y-1.5 p-3">
          {contact.doNotContact && (
            <p className="border border-amber-300/60 bg-amber-50 p-3 text-xs text-amber-800">Outbound communication is suppressed for this customer.</p>
          )}
          {phone && !contact.doNotContact && (
            <WhatsAppButton contactId={contact.id} label="Open WhatsApp conversation" className="w-full justify-start bg-[#128C7E] text-white hover:bg-[#0f7b6f]" />
          )}
          {phone && !contact.doNotContact && !contact.whatsappOptIn && (
            <p className="px-1 text-[11px] text-muted-foreground">WhatsApp templates stay blocked until opt-in is recorded on the customer record.</p>
          )}
          {email && !contact.doNotContact && (
            <Button asChild size="sm" variant="secondary" className="w-full justify-start">
              <a href={`mailto:${encodeURIComponent(email)}`}><Mail className="size-3.5" /> Email externally · {email}</a>
            </Button>
          )}
          {phone && !contact.doNotContact && (
            <Button asChild size="sm" variant="secondary" className="w-full justify-start">
              <a href={`tel:${phone}`}><Phone className="size-3.5" /> Call externally · {formatPhone(contact.phone)}</a>
            </Button>
          )}
          {phone && !contact.doNotContact && (
            <Button asChild size="sm" variant="secondary" className="w-full justify-start">
              <a href={`sms:${phone}`}><MessageSquareText className="size-3.5" /> SMS externally · {formatPhone(contact.phone)}</a>
            </Button>
          )}
          {!phone && !email && (
            <p className="border border-dashed border-border p-3 text-xs text-muted-foreground">Add a phone number or email to this contact before starting a follow-up.</p>
          )}
        </div>
        <div className="flex items-center gap-2 border-t border-border px-3 py-2.5 text-[11px] text-muted-foreground">
          <MessageCircle className="size-3.5" />
          WhatsApp opens the conversation in Chats. Email, call and SMS open your device apps and are not tracked by Janus yet.
        </div>
      </PopoverContent>
    </Popover>
  );
}

const ACTIVITY_ICON: Record<string, typeof Phone> = { call: Phone, meeting: Video, email: Mail, task: ClipboardList, note: StickyNote };

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="border border-border bg-surface p-5 shadow-sm">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function DealPricing({ dealId, closed, readOnly }: { dealId: string; closed: boolean; readOnly: boolean }) {
  const [open, setOpen] = useState(false);
  const items = useApi<DealItem[]>(open ? `/deals/${encodeURIComponent(dealId)}/items` : null);
  return (
    <div className="mt-4 border-t border-border pt-3">
      <button type="button" onClick={() => setOpen(!open)} className="flex w-full items-center justify-between text-xs font-medium text-muted-foreground hover:text-foreground">
        Pricing <ChevronDown className={cn("size-3.5 transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div className="mt-3">
          {items.error && <p role="alert" className="text-xs text-danger">{items.error}</p>}
          {!items.data && !items.error && <p className="text-xs text-muted-foreground">Loading…</p>}
          {items.data && <DealItemsEditor dealId={dealId} items={items.data} onChanged={() => items.reload()} readOnly={readOnly} closed={closed} />}
        </div>
      )}
    </div>
  );
}

interface TeamMember { id: string; user_id: string; name: string; role: string; status: string }

/**
 * One lead, everything about it: the full page (/leads/[id]) and the drawer on the Leads list both
 * render this, so the two never drift apart. `variant` only changes the layout: two columns on the
 * page, one in the drawer.
 */
export function LeadDetailView({ leadId, variant = "page", onUpdated }: {
  leadId: string;
  variant?: "page" | "drawer";
  /** Called after anything on the lead changed, so a list behind the drawer can refresh. */
  onUpdated?: () => void;
}) {
  const id = encodeURIComponent(leadId);
  const session = useSession();
  const writable = can(session, "leads:write");
  const fields = useFieldAccess();
  // CRM Management → Page Layouts: built-in fields moved into sections or left off the page.
  const arrange = usePageArrangement("lead");
  const lead = useApi<Lead>(`/leads/${id}`);
  const deal = useApi<Deal>(lead.data?.dealId ? `/deals/${encodeURIComponent(lead.data.dealId)}` : null);
  const dealEvents = useApi<DealEvent[]>(deal.data ? `/deals/${encodeURIComponent(deal.data.id)}/events?limit=50` : null);
  // The lead's notes, its deal's and its customer's: one store, shown on every record they concern.
  const notes = useApi<LeadNote[]>(`/leads/${id}/notes`);
  const olderNotes = useOlderNotes<LeadNote>(`/leads/${id}/notes`, notesCursor(notes.data));
  // Everyone's tasks on this lead that this person may see (a manager sees the reps'), not only theirs.
  const leadActivities = useApi<Activity[]>(`/activities?lead_id=${id}&scope=all&limit=20`);
  const leadEvents = useApi<LeadEvent[]>(`/leads/${id}/events?limit=50`);
  // Emails sent to this customer with open and click tracking (its deal's included).
  const trackedEmails = useTrackedEmails("lead", leadId);
  const tags = useApi<CrmTag[]>(`/leads/${id}/tags`);
  const score = useApi<LeadScore>(`/leads/${id}/score`);
  // The people a lead can be handed to: only loaded for those who may assign leads.
  const directory = useApi<{ user_id: string; name: string }[]>(can(session, "leads:assign") ? "/crm/people" : null);
  // Opened here: kept (name, phone, requirement, stage, latest notes) in this person's offline lists.
  React.useEffect(() => { if (lead.data) void rememberOpenedLead(lead.data, notes.data); }, [lead.data, notes.data]);
  const team: TeamMember[] = (directory.data ?? []).map((m) => ({ id: m.user_id, user_id: String(m.user_id), name: m.name, role: "", status: "active" }));
  const [editOpen, setEditOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  // Goes up with each activity logged here, so the Calls card shows a new call at once.
  const [activitiesSaved, setActivitiesSaved] = useState(0);
  const [busy, setBusy] = useState(false);
  const drawer = variant === "drawer";

  function changed() {
    lead.reload();
    leadEvents.reload();
    onUpdated?.();
  }

  async function patchLead(body: Record<string, unknown>) {
    setBusy(true);
    try {
      await api(`/leads/${id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast.success("Lead updated");
      changed();
      return true;
    } catch (e) { toast.error(message(e)); return false; } finally { setBusy(false); }
  }

  async function claim() {
    try {
      await api(`/leads/${id}/claim`, { method: "POST" });
      toast.success("This lead is yours now");
      changed();
    } catch (e) { toast.error(message(e)); }
  }

  async function assignOwner(ownerId: string | null) {
    setBusy(true);
    try {
      await api("/leads/assign", { method: "POST", body: JSON.stringify({ leadIds: [leadId], ownerId }) });
      toast.success("Owner updated");
      changed();
      return true;
    } catch (e) { toast.error(message(e)); return false; } finally { setBusy(false); }
  }

  if (!lead.data) {
    return (
      <div className={drawer ? "p-5" : "mx-auto max-w-6xl p-6"}>
        {!drawer && (
          <Link href={`/leads?${IN_CRM}`} className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground">
            <ArrowLeft className="size-3.5" /> Leads
          </Link>
        )}
        <p role="status" className="mt-8 text-sm">
          {lead.error || <span className="inline-flex items-center gap-2"><Loader2 className="size-4 animate-spin" /> Loading lead…</span>}
        </p>
      </div>
    );
  }

  const leadData = lead.data;
  const contactData: Contact = {
    id: leadData.customerId,
    name: leadData.contactName,
    phone: leadData.phone,
    email: leadData.email,
    company: leadData.company,
    whatsappOptIn: leadData.whatsappOptIn,
    doNotContact: leadData.doNotContact,
    consentSource: leadData.consentSource,
    consentUpdatedAt: leadData.consentUpdatedAt,
    paymentTerms: null,
    creditLimit: null,
    gstin: null,
    placeOfSupply: null,
    archivedAt: null,
  };
  const displayName = contactData.name || contactData.phone || contactData.email || `Lead #${leadData.id}`;
  const owner = leadData.ownerId === session.user.id
    ? session.user.name
    : leadData.ownerId ? leadData.ownerName || `Member #${leadData.ownerId}` : "Unassigned";
  const currentStage = stages.indexOf(leadData.stage as (typeof stages)[number]);
  const isTerminal = TERMINAL_LEAD_STAGES.includes(leadData.stage);
  const sourceLabel = label(leadData.source);
  const scoreValue = score.data?.score;
  // Notes are shown in the timeline; the activity list is calls, meetings, emails and tasks.
  const tasks = (leadActivities.data ?? []).filter((a) => a.kind !== "note");
  // A follow-up note already explains its own activity; the generic line is for anything else.
  const explained = (notes.data ?? []).some((note) => Math.abs(Date.parse(note.createdAt) - Date.parse(leadData.lastActivityAt)) < 5000);
  const hasRecentActivity = leadData.lastActivityAt !== leadData.createdAt && !explained;
  // What the last activity was, when it is one of the calls, meetings or tasks here.
  const near = (at: string | null | undefined) => Boolean(at) && Math.abs(Date.parse(at!) - Date.parse(leadData.lastActivityAt)) < 5000;
  const lastTask = tasks.find((task) => near(task.completedAt) || near(task.createdAt));
  const lastTitle = !lastTask ? "Last activity" : near(lastTask.completedAt) ? `Done: ${lastTask.subject}` : `Planned: ${lastTask.subject}`;
  const lastDetail = !lastTask ? "The latest message or change on this lead."
    : lastTask.dueAt && !lastTask.completedAt ? `A ${lastTask.kind}, due ${formatDateTime(lastTask.dueAt)}.` : `A ${lastTask.kind}.`;
  const timeline = [
    ...[...(notes.data ?? []), ...olderNotes.older].map((note) => ({
      key: `note-${note.id}`,
      at: note.createdAt,
      node: (
        <TimelineItem
          key={`note-${note.id}`}
          icon={<MessageSquareText className="size-4" />}
          title={`${NOTE_TITLE[note.about ?? "lead"]}${note.author ? ` · ${note.author}` : ""}`}
          detail={`${note.body}${note.nextFollowUpOn ? ` Next follow-up ${followUpWords(note.nextFollowUpOn)}.` : ""}`}
          time={formatDateTime(note.createdAt)}
          tone="info"
        />
      ),
    })),
    {
      key: "captured",
      at: leadData.createdAt,
      node: (
        <TimelineItem key="captured" icon={<CheckCircle2 className="size-4" />} title="Lead captured"
          detail={`Captured from ${sourceLabel}${leadData.campaign ? ` · Campaign ${leadData.campaign}` : ""}.`}
          time={formatDateTime(leadData.createdAt)} tone="success" />
      ),
    },
    ...(hasRecentActivity
      ? [{
          key: "activity",
          at: leadData.lastActivityAt,
          node: (
            <TimelineItem key="activity" icon={<MessageCircle className="size-4" />} title={lastTitle}
              detail={lastDetail} time={formatDateTime(leadData.lastActivityAt)} tone="accent" />
          ),
        }]
      : []),
    ...dealChanges(dealEvents.data ?? []).map((change) => ({
      key: `deal-${change.id}`,
      at: change.createdAt,
      node: (
        <TimelineItem key={`deal-${change.id}`} icon={<CalendarClock className="size-4" />} title={change.title}
          detail={[...change.lines, ...(change.userName ? [`by ${change.userName}`] : [])].join(" · ") || "Deal details changed."}
          time={formatDateTime(change.createdAt)} tone="accent" />
      ),
    })),
    // A typed lead that renamed the customer the team already had shows what it changed.
    ...(leadEvents.data ?? []).filter((e) => e.action === "lead.updated" || (e.action === "lead.captured" && (e.details.from_name !== undefined || e.details.from_company !== undefined))).map((event) => ({
      key: `lead-event-${event.id}`,
      at: event.createdAt,
      node: (
        <TimelineItem key={`lead-event-${event.id}`} icon={<ChevronRight className="size-4" />}
          title={event.action === "lead.captured" ? "Customer details changed" : event.details.from_stage !== event.details.to_stage ? "Stage changed" : "Lead updated"}
          detail={leadChangeDetail(event)} time={formatDateTime(event.createdAt)} tone="info" />
      ),
    })),
    // Follow-ups closed when the lead was lost; a deal's own say so in its history above.
    ...(leadEvents.data ?? []).filter((e) => e.action === "activity.withdrawn" && !e.details.deal_id).map((event) => ({
      key: `lead-event-${event.id}`,
      at: event.createdAt,
      node: (
        <TimelineItem key={`lead-event-${event.id}`} icon={<ChevronRight className="size-4" />} title="Follow-ups closed"
          detail={`${event.details.subjects ?? ""} (${String(event.details.why ?? "").replace(/\.$/, "")}) · reopen from Activities, Show withdrawn`}
          time={formatDateTime(event.createdAt)} tone="info" />
      ),
    })),
    ...(leadEvents.data ?? []).filter((e) => e.action === "lead.assigned").map((event) => ({
      key: `lead-event-${event.id}`,
      at: event.createdAt,
      node: (
        <TimelineItem key={`lead-event-${event.id}`} icon={<ChevronRight className="size-4" />} title="Lead assigned"
          detail={`${event.summary ?? ""}${event.userName ? ` · by ${event.userName}` : ""}`} time={formatDateTime(event.createdAt)} tone="info" />
      ),
    })),
    ...(leadData.recordingUrl && /^https?:\/\//.test(leadData.recordingUrl)
      ? [{
          key: "recording",
          at: leadData.lastActivityAt || leadData.createdAt,
          node: (
            <TimelineItem key="recording" icon={<Phone className="size-4" />} title="Call recording available"
              detail="The recording was attached to this lead by the call provider."
              time={formatDateTime(leadData.lastActivityAt || leadData.createdAt)} tone="warning" />
          ),
        }]
      : []),
    ...(trackedEmails.data ?? []).map((email) => ({
      key: `email-${email.id}`,
      at: lastActivity(email),
      node: (
        <TimelineItem key={`email-${email.id}`} icon={<Mail className="size-4" />}
          title={trackingLine(email)}
          detail={trackingDetail(email)} time={formatDateTime(lastActivity(email))}
          tone={email.opens > 0 && !email.mayBeAutomatic ? "success" : "info"} />
      ),
    })),
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));

  const header = (
    <header className="border border-border bg-surface p-5 shadow-sm">
      <div className={cn("flex flex-col gap-4", !drawer && "lg:flex-row lg:items-start lg:justify-between")}>
        <div className="flex min-w-0 items-start gap-3">
          <div className="flex size-12 shrink-0 items-center justify-center border border-accent-border bg-accent-muted text-sm font-semibold text-accent">
            {initials(displayName)}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Lead #{leadData.id}</p>
              <Badge variant={stageVariant(leadData.stage)} className="text-[10px]">{label(leadData.stage)}</Badge>
              {scoreValue !== undefined && score.data && <LeadScoreBadge leadId={leadData.id} detail={score.data} variant="badge" />}
              {drawer && (
                <Link href={`/leads/${leadData.id}?${IN_CRM}`} className="ml-auto inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline">
                  <ExternalLink className="size-3" /> Full page
                </Link>
              )}
            </div>
            <h1 className={cn("mt-1 break-words font-semibold tracking-tight text-foreground", drawer ? "text-lg" : "text-xl sm:text-2xl")}>{displayName}</h1>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              {contactData.company && !arrange.off("company") && <span className="inline-flex items-center gap-1"><Building2 className="size-3" />{contactData.company}</span>}
              {contactData.phone && !arrange.off("phone") && <span className="inline-flex items-center gap-1"><Phone className="size-3" />{formatPhone(contactData.phone)}</span>}
              {contactData.email && !arrange.off("email") && <span className="inline-flex items-center gap-1 break-all"><Mail className="size-3" />{contactData.email}</span>}
            </div>
          </div>
        </div>
        <div className={cn("flex flex-wrap items-center gap-2", !drawer && "lg:justify-end")}>
          {!isTerminal && writable && (
            <Button size="sm" variant="secondary" onClick={() => setEditOpen(true)}><Pencil className="size-3.5" /> Edit</Button>
          )}
          {!isTerminal && <FollowUpActions contact={contactData} />}
          {(!isTerminal || leadData.dealId) && <LeadDeal lead={leadData} customerName={displayName} />}
        </div>
      </div>
    </header>
  );

  const pipeline = (
    <Section
      title="Pipeline"
      action={!isTerminal && writable ? (
        <Select value={leadData.stage} onValueChange={(v) => void patchLead({ stage: v })} disabled={busy}>
          <SelectTrigger className="h-7 w-auto min-w-[120px] text-xs"><SelectValue /></SelectTrigger>
          <SelectContent>
            {stages.filter((s) => s !== "converted").map((s) => (
              <SelectItem key={s} value={s}><Badge variant={stageVariant(s)} className="pointer-events-none">{label(s)}</Badge></SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : <Badge variant={stageVariant(leadData.stage)}>{label(leadData.stage)}</Badge>}
    >
      {leadData.stage === "converted" && (
        <div className="mt-3 flex items-center gap-3 border border-success/20 bg-success/5 px-4 py-3">
          <CheckCircle2 className="size-5 text-success" />
          <div className="flex-1">
            <p className="text-sm font-medium">Converted to deal</p>
            <p className="text-xs text-muted-foreground">This lead is now tracked as a deal. All follow-ups and pipeline stages are on the deal.</p>
          </div>
        </div>
      )}
      {leadData.stage === "lost" && (
        <div className="mt-3 border border-danger/20 bg-danger/5 px-4 py-3">
          <p className="text-sm"><span className="font-medium">Lost</span>{(leadData.lostCategory || leadData.lostReason) ? `: ${lostWords(leadData.lostCategory, leadData.lostReason)}` : ""}</p>
        </div>
      )}
      <div className="mt-4 flex gap-1">
        {stages.map((stage, index) => {
          const complete = leadData.stage !== "lost" && currentStage >= index;
          const active = leadData.stage === stage;
          return (
            <div key={stage} className="min-w-0 flex-1">
              <div className={`h-1.5 transition-colors ${complete ? "bg-accent" : leadData.stage === "lost" && stage === "lost" ? "bg-danger" : "bg-surface-3"}`} />
              <p className={`mt-1.5 hidden truncate text-[10px] sm:block ${active ? (stage === "lost" ? "font-semibold text-danger" : "font-semibold text-accent") : "text-muted-foreground"}`} title={label(stage)}>{label(stage)}</p>
            </div>
          );
        })}
      </div>
    </Section>
  );

  const activities = (
    <Section
      title="Activities"
      action={
        <div className="flex items-center gap-3">
          {writable && (
            <Button size="sm" variant="ghost" className="h-7 gap-1 text-xs" onClick={() => setActivityOpen(true)}>
              <Plus className="size-3" /> Log activity
            </Button>
          )}
          <Link href={`/activities?${IN_CRM}`} className="text-[11px] font-medium text-accent hover:underline">View all</Link>
        </div>
      }
    >
      {leadActivities.error && <p role="alert" className="mt-3 text-xs text-danger">{leadActivities.error}</p>}
      {leadActivities.data && tasks.length === 0 && <p className="mt-3 text-xs text-muted-foreground">No calls, meetings or tasks on this lead yet.</p>}
      <div className="mt-3 space-y-1.5">
        {tasks.map((a) => {
          const Icon = ACTIVITY_ICON[a.kind] ?? FileText;
          return (
            <div key={a.id} className={cn("flex items-center gap-2.5 border border-border p-2.5 text-xs", a.completedAt && "opacity-60")}>
              <span className="inline-flex size-6 shrink-0 items-center justify-center bg-surface-2 text-muted-foreground"><Icon className="size-3" /></span>
              <div className="min-w-0 flex-1">
                <span className="font-medium">{a.subject}</span>
                {a.dueAt && <span className="ml-2 text-muted-foreground">{formatDate(a.dueAt, { day: "numeric", month: "short" })}</span>}
                {(a.assigneeName || a.ownerName) && <span className="ml-2 text-muted-foreground">· {a.assigneeName || a.ownerName}</span>}
              </div>
              {a.completedAt ? <Badge variant="success" className="text-[9px]">Done</Badge> : a.priority === "high" ? <Badge variant="danger" className="text-[9px]">High</Badge> : null}
            </div>
          );
        })}
      </div>
    </Section>
  );

  const timelineSection = (
    <Section title="Timeline" action={<span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground"><Clock3 className="size-3" />Newest first</span>}>
      {notes.error && <p role="alert" className="mt-3 text-xs text-danger">Unable to load notes: {notes.error}</p>}
      <div className="mt-4 flex flex-col">
        {timeline.map((item, i) => (
          <div key={item.key}>{cloneElement(item.node as React.ReactElement<{ isLast?: boolean }>, { isLast: i === timeline.length - 1 })}</div>
        ))}
        <LoadOlderNotes notes={olderNotes} />
        {dealEvents.loading && <p className="pl-11 text-xs text-muted-foreground">Loading deal history…</p>}
        {dealEvents.error && <p role="alert" className="pl-11 text-xs text-danger">Unable to load deal history: {dealEvents.error}</p>}
      </div>
    </Section>
  );

  const customer = (
    <Section title="Customer">
      <div className="mt-3 space-y-2.5 text-sm">
        <div className="flex items-start justify-between gap-2"><span className="text-xs text-muted-foreground">Name</span><span className="text-right text-xs font-medium">{displayName}</span></div>
        {!fields.hidden("phone") && arrange.home("phone") && <div className="flex items-start justify-between gap-2">
          <span className="flex items-center gap-1 text-xs text-muted-foreground">Mobile{fields.readOnly("phone") && <FieldLock label="Phone number" />}</span>
          {contactData.phone ? <a href={`tel:${contactData.phone.replace(/[^\d+]/g, "")}`} className="text-xs font-medium text-accent hover:underline">{formatPhone(contactData.phone)}</a> : <span className="text-xs text-muted-foreground">—</span>}
        </div>}
        {!fields.hidden("email") && arrange.home("email") && <div className="flex items-start justify-between gap-2">
          <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground">Email{fields.readOnly("email") && <FieldLock label="Email address" />}</span>
          {contactData.email ? <a href={`mailto:${encodeURIComponent(contactData.email)}`} className="break-all text-right text-xs font-medium text-accent hover:underline">{contactData.email}</a> : <span className="text-xs text-muted-foreground">—</span>}
        </div>}
        {contactData.company && arrange.home("company") && <div className="flex items-start justify-between gap-2"><span className="text-xs text-muted-foreground">Company</span><span className="text-right text-xs font-medium">{contactData.company}</span></div>}
      </div>
      <Button size="sm" variant="secondary" asChild className="mt-4 w-full">
        <Link href={`/customers/${contactData.id}?${IN_CRM}`}>Open customer record<ChevronRight className="ml-auto size-3.5" /></Link>
      </Button>
    </Section>
  );

  // Claim, reassign or just the owner's name: in Lead details, or in a layout section it was moved to.
  const ownerControl = !can(session, "leads:assign") || fields.readOnly("owner") ? (
    leadData.ownerId ? <span className="font-medium">{owner}</span>
      // Claiming sets the owner: not offered when the role may not change it (server refuses too).
      : writable && !fields.readOnly("owner") ? <button type="button" disabled={busy} onClick={() => void claim()} className="border border-accent/40 px-2 py-0.5 text-[11px] font-medium text-accent hover:bg-accent/10 disabled:opacity-50">Claim</button>
      : <span className="text-muted-foreground">Unassigned</span>
  ) : (
    <Select value={leadData.ownerId ?? "unassigned"} onValueChange={(v) => void assignOwner(v === "unassigned" ? null : v)} disabled={busy}>
      <SelectTrigger className="h-6 w-auto min-w-[100px] text-xs font-medium"><SelectValue /></SelectTrigger>
      <SelectContent>
        <SelectItem value="unassigned">Unassigned</SelectItem>
        {leadData.ownerId && !team.some((t) => t.user_id === leadData.ownerId) && <SelectItem value={leadData.ownerId}>{owner}</SelectItem>}
        {team.map((t) => <SelectItem key={t.user_id} value={t.user_id}>{t.name}</SelectItem>)}
      </SelectContent>
    </Select>
  );
  // Built-in fields as a layout section shows them, when the layout moved them into one.
  const leadBuiltinValues = { ...leadBuiltins(leadData), owner: { label: "Owner", value: ownerControl, access: "owner" as const } };

  const details = (
    <Section title="Lead details">
      <dl className="mt-3 space-y-2.5 text-xs">
        {arrange.home("source") && <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Source</dt><dd><SourceBadge source={leadData.source} /></dd></div>}
        {!fields.hidden("owner") && arrange.home("owner") && <div className="flex items-start justify-between gap-3">
          <dt className="flex items-center gap-1 text-muted-foreground">Owner{fields.readOnly("owner") && <FieldLock label="Owner" />}</dt>
          <dd>{ownerControl}</dd>
        </div>}
        <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Created</dt><dd className="text-right font-medium">{formatDateTime(leadData.createdAt)}</dd></div>
        <div className="flex items-start justify-between gap-3">
          <dt className="text-muted-foreground">Lead age</dt>
          <dd className="text-right font-medium">{leadAge(leadData.createdAt)}</dd>
        </div>
        {arrange.home("next_follow_up") && <div className="flex items-start justify-between gap-3">
          <dt className="text-muted-foreground">Next follow-up</dt>
          <dd className={`text-right font-medium ${leadData.nextFollowUpOn && followUpWords(leadData.nextFollowUpOn).includes("overdue") ? "text-warning" : ""}`}>
            {leadData.nextFollowUpOn ? followUpWords(leadData.nextFollowUpOn) : <span className="text-muted-foreground">Not set</span>}
          </dd>
        </div>}
        {leadData.lastActivityAt && leadData.lastActivityAt !== leadData.createdAt && (
          <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Last activity</dt><dd className="text-right font-medium">{formatDateTime(leadData.lastActivityAt)}</dd></div>
        )}
        {leadData.campaign && arrange.home("campaign") && <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Campaign</dt><dd className="text-right font-medium">{leadData.campaign}</dd></div>}
      </dl>
      {leadData.recordingUrl && /^https?:\/\//.test(leadData.recordingUrl) && (
        <Button size="sm" variant="secondary" asChild className="mt-4 w-full">
          <a href={leadData.recordingUrl} target="_blank" rel="noreferrer">Open call recording<ExternalLink className="ml-auto size-3.5" /></a>
        </Button>
      )}
      {leadData.recordingReference && <p className="mt-3 break-all text-[11px] text-muted-foreground">Recording reference: {leadData.recordingReference}</p>}
    </Section>
  );

  const dealCard = deal.data && (
    <Section title="Deal">
      <dl className="mt-3 space-y-2.5 text-xs">
        <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Name</dt><dd className="text-right font-medium">{deal.data.name}</dd></div>
        {deal.data.amount != null && (
          <div className="flex items-start justify-between gap-3">
            <dt className="text-muted-foreground">Value</dt>
            <dd className="inline-flex items-center gap-0.5 text-right font-semibold text-accent"><IndianRupee className="size-3" />{formatNumber(Number(deal.data.amount))}</dd>
          </div>
        )}
        <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Stage</dt><dd><Badge variant={stageVariant(deal.data.stage)} className="text-[10px]">{label(deal.data.stage)}</Badge></dd></div>
        {deal.data.expectedCloseAt && (
          <div className="flex items-start justify-between gap-3"><dt className="text-muted-foreground">Expected close</dt><dd className="text-right font-medium">{formatDateTime(deal.data.expectedCloseAt)}</dd></div>
        )}
      </dl>
      <DealPricing dealId={deal.data.id} closed={deal.data.stage === "won" || deal.data.stage === "lost"} readOnly={!writable} />
      <Button size="sm" variant="secondary" asChild className="mt-4 w-full">
        <Link href={`/deals/${deal.data.id}?${IN_CRM}`}>Open deal<ChevronRight className="ml-auto size-3.5" /></Link>
      </Button>
    </Section>
  );

  const tagsCard = (
    <Section title="Tags">
      <div className="mt-3">
        {writable ? (
          <TagsManager entityType="leads" entityId={leadData.id} tags={tags.data ?? []} onChanged={() => tags.reload()} />
        ) : (tags.data ?? []).length === 0 ? (
          <p className="text-xs text-muted-foreground">No tags.</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {(tags.data ?? []).map((t) => <span key={t.id} className="border px-2 py-0.5 text-[11px]" style={{ borderColor: t.color, color: t.color }}>{t.name}</span>)}
          </div>
        )}
      </div>
    </Section>
  );

  const requirement = arrange.home("requirement") && (
    <Section title="Requirement">
      <p className="mt-3 whitespace-pre-wrap text-sm leading-6 text-muted-foreground">{leadData.requirement || "No requirement recorded yet."}</p>
    </Section>
  );

  const documents = (
    <section className="border border-border bg-surface p-5 shadow-sm">
      <CrmDocuments entity="lead" id={leadData.id} />
    </section>
  );

  const followUp = !isTerminal && writable && (
    <FollowUpBox leadId={leadData.id} onSaved={() => { notes.reload(); leadActivities.reload(); changed(); }} />
  );

  const editDialog = editOpen && (
    <LeadEditDialog
      open
      onOpenChange={setEditOpen}
      lead={leadData}
      busy={busy}
      onSave={async (body) => {
        const ownerChanged = body._ownerId !== undefined;
        const ownerId = body._ownerId as string | null | undefined;
        const patchBody = { ...body };
        delete patchBody._ownerId;
        const ok = await patchLead(patchBody);
        if (ok && ownerChanged) await assignOwner(ownerId ?? null);
        if (ok) setEditOpen(false);
      }}
      team={team}
      canAssign={can(session, "leads:assign")}
    />
  );

  const activityForm = (
    <ActivityForm
      open={activityOpen}
      onOpenChange={setActivityOpen}
      leadId={leadData.id}
      dealId={leadData.dealId}
      contactId={leadData.customerId}
      onSaved={() => { leadActivities.reload(); setActivitiesSaved((n) => n + 1); changed(); }}
    />
  );

  if (drawer) {
    return (
      <div className="flex flex-col gap-4 p-4">
        {header}
        <AIRecordPanel key={leadData.stage} kind="lead" id={String(leadData.id)} variant="drawer" />
        {pipeline}
        {followUp}
        {details}
        {activities}
        <CallRecordings leadId={String(leadData.id)} />
        {timelineSection}
        <ContactConversation contactId={leadData.customerId} />
        <CustomerCalls contactId={leadData.customerId} refreshKey={activitiesSaved} />
        {dealCard}
        {requirement}
        {tagsCard}
        {documents}
        <CustomFieldsCard entity="lead" id={String(leadData.id)} builtins={leadBuiltinValues} />
        <RelatedRecords kind="lead" id={String(leadData.id)} label={displayName} />
        {customer}
        {editDialog}
        {activityForm}
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-5 p-4 sm:p-6">
      <Link href={`/leads?${IN_CRM}`} className="inline-flex w-fit items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-3.5" /> Back to leads
      </Link>
      {header}
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-5">
          {pipeline}
          {followUp}
          {activities}
          <CallRecordings leadId={String(leadData.id)} />
          {timelineSection}
          <ContactConversation contactId={leadData.customerId} />
          <CustomerCalls contactId={leadData.customerId} refreshKey={activitiesSaved} />
          {requirement}
          {documents}
          <CustomFieldsCard entity="lead" id={String(leadData.id)} builtins={leadBuiltinValues} />
          <RelatedRecords kind="lead" id={String(leadData.id)} label={displayName} />
        </div>
        <aside className="flex min-w-0 flex-col gap-5">
          <AIRecordPanel key={leadData.stage} kind="lead" id={String(leadData.id)} />
          {customer}
          {details}
          {dealCard}
          {tagsCard}
        </aside>
      </div>
      {editDialog}
      {activityForm}
    </div>
  );
}

function LeadEditDialog({ open, onOpenChange, lead, busy, onSave, team, canAssign }: {
  open: boolean; onOpenChange: (v: boolean) => void; lead: Lead; busy: boolean;
  onSave: (body: Record<string, unknown>) => void; team: TeamMember[];
  /** Only people who may assign leads see or change the owner. */
  canAssign: boolean;
}) {
  const [name, setName] = useState(lead.contactName);
  const [phone, setPhone] = useState(lead.phone || "");
  const [email, setEmail] = useState(lead.email || "");
  const [company, setCompany] = useState(lead.company);
  const [requirement, setRequirement] = useState(lead.requirement);
  const [ownerId, setOwnerId] = useState(lead.ownerId ?? "unassigned");
  const fields = useFieldAccess();
  // The page layout can move these into named sections or leave some off; left off, a field's
  // value is not sent, so it stays as it is.
  const arrange = usePageArrangement("lead");
  const mayChange = (key: "phone" | "email") => !fields.hidden(key) && !fields.readOnly(key) && !arrange.off(key);
  const mayAssign = canAssign && !fields.hidden("owner") && !fields.readOnly("owner") && !arrange.off("owner");
  const { home } = arrange;
  const controls: Record<string, React.ReactNode> = {
    name: <div className="flex flex-col gap-1.5">
      <Label htmlFor="le-name">Name</Label>
      <Input id="le-name" value={name} onChange={(e) => setName(e.target.value)} required />
    </div>,
    phone: !fields.hidden("phone") && !arrange.off("phone") && <div className="flex flex-col gap-1.5">
      <Label htmlFor="le-phone" className="flex items-center gap-1">Phone{fields.readOnly("phone") && <FieldLock label="Phone number" />}</Label>
      <Input id="le-phone" type="tel" value={phone} disabled={fields.readOnly("phone")} onChange={(e) => setPhone(e.target.value)} />
    </div>,
    email: !fields.hidden("email") && !arrange.off("email") && <div className="flex flex-col gap-1.5">
      <Label htmlFor="le-email" className="flex items-center gap-1">Email{fields.readOnly("email") && <FieldLock label="Email address" />}</Label>
      <Input id="le-email" type="email" value={email} disabled={fields.readOnly("email")} onChange={(e) => setEmail(e.target.value)} />
    </div>,
    company: !arrange.off("company") && <div className="flex flex-col gap-1.5">
      <Label htmlFor="le-company">Company</Label>
      <Input id="le-company" value={company} onChange={(e) => setCompany(e.target.value)} />
    </div>,
    owner: mayAssign && (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="le-owner">Owner</Label>
        <Select value={ownerId} onValueChange={setOwnerId}>
          <SelectTrigger id="le-owner"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="unassigned">Unassigned</SelectItem>
            {team.map((t) => <SelectItem key={t.user_id} value={t.user_id}>{t.name}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
    ),
    requirement: !arrange.off("requirement") && <div className="flex flex-col gap-1.5">
      <Label htmlFor="le-req">Requirement</Label>
      <Textarea id="le-req" value={requirement} onChange={(e) => setRequirement(e.target.value)} rows={3} />
    </div>,
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>Edit lead</DialogTitle></DialogHeader>
        <form className="flex flex-col gap-3" onSubmit={(e) => {
          e.preventDefault();
          onSave({
            name: name.trim(),
            ...(mayChange("phone") ? { phone: phone.trim() || null } : {}),
            ...(mayChange("email") ? { email: email.trim() || null } : {}),
            ...(arrange.off("company") ? {} : { company: company.trim() }),
            ...(arrange.off("requirement") ? {} : { requirement: requirement.trim() }),
            // The owner is sent only when someone who may assign changed it.
            ...(mayAssign && ownerId !== (lead.ownerId ?? "unassigned") ? { _ownerId: ownerId === "unassigned" ? null : ownerId } : {}),
          });
        }}>
          {home("name") && controls.name}
          {(home("phone") || home("email")) && <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {home("phone") && controls.phone}
            {home("email") && controls.email}
          </div>}
          {home("company") && controls.company}
          {home("owner") && controls.owner}
          {home("requirement") && controls.requirement}
          <LayoutFormSections arrangement={arrange} controls={controls} />
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy || !name.trim()}>{busy ? "Saving…" : "Save"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
