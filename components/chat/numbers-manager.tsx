"use client";
import { useState } from "react";
import { AlertTriangle, Activity, Mail, MessageCircle, MoreHorizontal, Star } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { WhatsAppConnection } from "@/lib/api/types";
import { ChatRouting } from "@/components/chat/chat-routing";
import { ForwardingHelp } from "@/components/chat/connect-number";
import { SecretValue } from "@/components/lead-sources/secret-value";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn, formatDateTime } from "@/lib/utils";

const CAN = {
  session: "Replies",
  templates: "Templates",
  media: "Files",
  inbound: "Incoming chats",
} as const;

function statusBadge(n: WhatsAppConnection) {
  if (n.status === "disconnected") return <Badge variant="neutral">Disconnected</Badge>;
  if (n.attention) return <Badge variant="warning">Needs attention</Badge>;
  if (n.status !== "connected") return <Badge variant="neutral">Verify callback</Badge>;
  return <Badge variant="success">Connected</Badge>;
}

/** Where the chats already on the phone are, for a number that stays on the WhatsApp Business app. */
function pastChats(n: WhatsAppConnection): string {
  switch (n.pastChats) {
    case "asking":
      return "Asking WhatsApp for your past chats…";
    case "importing":
      return `Past chats are coming in${n.pastChatsProgress ? ` (${n.pastChatsProgress}%)` : ""}. Only customers already in your CRM are added.`;
    case "done":
      return "Past chats with customers in your CRM are in Chats.";
    case "off":
      return "Past chats were not shared from the phone. New chats appear here as usual.";
    default:
      return "";
  }
}

/** The company's numbers: which provider each is on, what Janus can do with it, its health,
 * and its routing. Fixes and next steps are written next to the problem. */
export function NumbersManager({
  numbers,
  onChanged,
}: {
  numbers: WhatsAppConnection[];
  onChanged: () => void;
}) {
  const [open, setOpen] = useState<string | null>(numbers[0]?.id ?? null);

  async function act(n: WhatsAppConnection, what: "default" | "health" | "disconnect" | "rename") {
    try {
      if (what === "default") {
        await api(`/whatsapp/numbers/${n.id}`, { method: "PATCH", body: JSON.stringify({ isDefault: true }) });
        toast.success(`${n.label || n.displayPhone} is now the default number.`);
      } else if (what === "rename") {
        const label = window.prompt("Name this number (e.g. Sales, Support)", n.label);
        if (label === null) return;
        await api(`/whatsapp/numbers/${n.id}`, { method: "PATCH", body: JSON.stringify({ label }) });
      } else if (what === "health") {
        await api(`/whatsapp/numbers/${n.id}/health`, { method: "POST" });
        toast.success("Checked with the provider.");
      } else {
        if (!window.confirm(`Disconnect ${n.label || n.displayPhone}? Chats stay; sending and receiving stop.`)) return;
        await api(`/whatsapp/numbers/${n.id}`, { method: "DELETE" });
        toast.success("Number disconnected.");
      }
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-semibold">Your numbers and inboxes</h2>
      {numbers.map((n) => {
        const expanded = open === n.id;
        // Email has no templates by nature; only WhatsApp gaps are worth saying.
        const missing =
          n.channel === "email" ? [] : (Object.keys(CAN) as (keyof typeof CAN)[]).filter((k) => !n.capabilities.includes(k));
        return (
          <div key={n.id} className={cn("border border-border", n.status === "disconnected" && "opacity-70")}>
            <div className="flex flex-wrap items-center gap-3 p-4">
              <button type="button" className="min-w-0 flex-1 text-left" onClick={() => setOpen(expanded ? null : n.id)} aria-expanded={expanded}>
                <p className="flex items-center gap-2 text-sm font-semibold">
                  {n.channel === "email" ? <Mail className="size-3.5 text-info" /> : <MessageCircle className="size-3.5 text-success" />}
                  {n.label || n.verifiedName || (n.channel === "email" ? "Email inbox" : "WhatsApp number")}
                  {n.isDefault && (
                    <span className="inline-flex items-center gap-0.5 bg-accent-muted px-1.5 py-0.5 text-[10px] font-medium text-accent">
                      <Star className="size-2.5" /> Default
                    </span>
                  )}
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {n.displayPhone} · {n.providerLabel}
                  {n.qualityRating && <> · quality {n.qualityRating.toLowerCase()}</>}
                  {n.messagingLimit && <> · {n.messagingLimit.replaceAll("_", " ").toLowerCase()}</>}
                </p>
              </button>
              {statusBadge(n)}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="icon" variant="ghost" aria-label={`Actions for ${n.label || n.displayPhone}`}>
                    <MoreHorizontal className="size-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => void act(n, "rename")}>Rename</DropdownMenuItem>
                  {!n.isDefault && n.status === "connected" && (
                    <DropdownMenuItem onSelect={() => void act(n, "default")}>Make default</DropdownMenuItem>
                  )}
                  <DropdownMenuItem onSelect={() => void act(n, "health")}>
                    <Activity className="size-3.5" /> Check health
                  </DropdownMenuItem>
                  {n.status !== "disconnected" && (
                    <>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem className="text-danger" onSelect={() => void act(n, "disconnect")}>
                        Disconnect
                      </DropdownMenuItem>
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
            {n.status === "connected" && pastChats(n) && (
              <p className="mx-4 mb-3 text-xs text-muted-foreground">{pastChats(n)}</p>
            )}
            {n.routingStatus === "not_routed" && (
              <div className="mx-4 mb-3 flex gap-2 border border-warning/40 bg-warning/5 p-3 text-xs">
                <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" />
                <p>
                  <span className="font-medium">Replies from Janus are being refused (Meta error 131070).</span>{" "}
                  This number&apos;s chats are routed to another provider. In Meta Business Suite open WhatsApp
                  accounts → this number → <span className="font-medium">Conversation routing</span> and choose Janus.
                  Templates still send meanwhile.
                </p>
              </div>
            )}
            {missing.length > 0 && n.status === "connected" && (
              <p className="mx-4 mb-3 text-xs text-muted-foreground">
                Through {n.providerLabel}, Janus cannot do: {missing.map((k) => CAN[k].toLowerCase()).join(", ")}.
                {!n.capabilities.includes("session") && " Reply to these customers from the provider's own inbox."}
              </p>
            )}
            {expanded && (
              <div className="flex flex-col gap-4 border-t border-border p-4">
                {n.channel === "email" && n.status !== "disconnected" && <ForwardingHelp address={n.callbackUrl} />}
                {n.channel !== "email" && n.provider !== "meta_es" && n.status !== "disconnected" && (
                  <div className="flex flex-col gap-2">
                    <SecretValue title="Webhook address for this number" value={n.callbackUrl} />
                    <p className="text-xs text-muted-foreground">
                      {n.provider === "meta"
                        ? "In your Meta app, add this callback and subscribe to messages."
                        : n.webhookVerifiedAt
                          ? `Ready since ${formatDateTime(n.webhookVerifiedAt)}. If ${n.providerLabel} asks for a webhook, use this address.`
                          : "Add this address in the provider's webhook settings."}
                    </p>
                  </div>
                )}
                {n.healthCheckedAt && (
                  <p className="text-xs text-muted-foreground">Health checked {formatDateTime(n.healthCheckedAt)}.</p>
                )}
                {n.status === "connected" && <ChatRouting numberId={n.id} />}
              </div>
            )}
          </div>
        );
      })}
    </section>
  );
}
