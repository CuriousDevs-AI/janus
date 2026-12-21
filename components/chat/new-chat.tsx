"use client";
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { MessageSquarePlus } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace, WhatsAppConnection, WhatsAppConversation } from "@/lib/api/types";
import { selectClass } from "@/components/lead-sources/connection-form";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useSession } from "@/components/auth/session-provider";
import { mayOpenPlugins } from "@/lib/access";

interface Started {
  chat: WhatsAppConversation;
  leadCreated: boolean;
}

/** Numbers and inboxes that can send now (connected, callback verified). */
function ready(n: WhatsAppConnection) {
  return n.status === "connected" && !!n.webhookVerifiedAt;
}

/**
 * Start a chat from a mobile number (or an email address for an email inbox) without opening a
 * lead first. The server finds or creates the customer and their lead in the chosen workspace,
 * as the number's Chat routing is set up, and gives the chat to the person who started it.
 */
export function NewChatButton({ onStarted }: { onStarted: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="ghost" size="icon" aria-label="New chat" title="New chat" onClick={() => setOpen(true)}>
        <MessageSquarePlus className="size-3.5" />
      </Button>
      {open && <NewChatDialog onClose={() => setOpen(false)} onStarted={onStarted} />}
    </>
  );
}

function NewChatDialog({ onClose, onStarted }: { onClose: () => void; onStarted: () => void }) {
  const router = useRouter();
  const session = useSession();
  const numbers = useApi<WhatsAppConnection[]>("/whatsapp/numbers");
  const usable = (numbers.data ?? []).filter(ready);
  const [picked, setNumberId] = useState("");
  const numberId = picked || usable.find((n) => n.isDefault)?.id || usable[0]?.id || "";
  const chosen = usable.find((n) => n.id === numberId);
  const isEmail = chosen?.channel === "email";
  const routing = useApi<{ crmId: string | null; crmName: string | null }>(numberId ? `/whatsapp/routing?number_id=${numberId}` : null);
  const workspaces = useApi<CrmWorkspace[]>("/crm-workspaces");
  const active = (workspaces.data ?? []).filter((w) => w.active);
  const [workspace, setWorkspace] = useState("");
  // The number's workspace when this person may use it, else one of theirs.
  const fallback = (active.find((w) => w.id === routing.data?.crmId) ?? active.find((w) => w.isDefault) ?? active[0])?.id ?? "";
  const crmId = workspace || fallback;
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [requirement, setRequirement] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!chosen) return;
    setBusy(true);
    setProblem("");
    try {
      const started = await api<Started>("/whatsapp/conversations/start", {
        method: "POST",
        body: JSON.stringify({
          numberId: Number(chosen.id),
          ...(isEmail ? { email: email.trim() } : { phone: phone.trim() }),
          name: name.trim(),
          crmId: crmId ? Number(crmId) : null,
          requirement: requirement.trim(),
        }),
      });
      toast.success(started.leadCreated ? "Chat started and a new lead created." : "Chat opened with their existing lead.");
      onStarted();
      onClose();
      router.replace(`/inbox?c=${started.chat.id}`, { scroll: false });
    } catch (error) {
      setProblem(message(error));
    } finally {
      setBusy(false);
    }
  }

  const loading = numbers.loading && !numbers.data;
  return (
    <Dialog open onOpenChange={(next) => (next ? null : onClose())}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <form onSubmit={submit} className="flex flex-col gap-4">
          <DialogHeader>
            <DialogTitle>New chat</DialogTitle>
            <DialogDescription>
              Message someone who isn&apos;t a lead yet. Janus finds or creates the customer and their lead, and the chat is yours.
            </DialogDescription>
          </DialogHeader>

          {loading ? (
            <p className="text-sm text-muted-foreground">Loading your numbers…</p>
          ) : usable.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No number or email inbox is ready to send yet.{" "}
              {mayOpenPlugins(session.permissions)
                ? <>An owner or admin connects numbers in Business Management → Plugins (<Link href="/plugins?workspace=business&plugin=whatsapp" className="text-accent hover:underline">Open Plugins in Business Management</Link>), then start chats from here.</>
                : "Ask an owner or admin to connect the company's WhatsApp number or inbox, then start chats from here."}
            </p>
          ) : (
            <>
              {usable.length > 1 && (
                <div className="grid gap-1.5">
                  <Label htmlFor="new-chat-from">Send from</Label>
                  <select id="new-chat-from" className={selectClass} value={numberId} onChange={(e) => { setNumberId(e.target.value); setWorkspace(""); }}>
                    {usable.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.channel === "email" ? "Email" : "WhatsApp"} · {n.label || n.displayPhone || n.verifiedName}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              {isEmail ? (
                <div className="grid gap-1.5">
                  <Label htmlFor="new-chat-email">Email address</Label>
                  <Input id="new-chat-email" type="email" autoComplete="off" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" />
                </div>
              ) : (
                <div className="grid gap-1.5">
                  <Label htmlFor="new-chat-phone">Mobile number</Label>
                  <Input id="new-chat-phone" type="tel" inputMode="tel" autoComplete="off" required autoFocus value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91 98111 22334" />
                  <p className="text-[11px] text-muted-foreground">Indian numbers can be typed without +91.</p>
                </div>
              )}
              <div className="grid gap-1.5">
                <Label htmlFor="new-chat-name">Name <span className="font-normal text-muted-foreground">(optional)</span></Label>
                <Input id="new-chat-name" autoComplete="off" maxLength={160} value={name} onChange={(e) => setName(e.target.value)} placeholder="Customer's name" />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="new-chat-crm">Pipeline</Label>
                <select id="new-chat-crm" className={selectClass} value={crmId} onChange={(e) => setWorkspace(e.target.value)}>
                  {active.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.name}{w.id === routing.data?.crmId ? " (this number's)" : ""}
                    </option>
                  ))}
                </select>
                <p className="text-[11px] text-muted-foreground">A new lead goes here. An open lead they already have here is used instead.</p>
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="new-chat-need">What they want <span className="font-normal text-muted-foreground">(optional)</span></Label>
                <Textarea id="new-chat-need" rows={2} maxLength={1000} value={requirement} onChange={(e) => setRequirement(e.target.value)} placeholder="e.g. 20 office chairs for Pune" />
              </div>
              {!isEmail && (
                <p className="border border-border bg-surface-2 px-3 py-2 text-[12px] text-muted-foreground">
                  WhatsApp lets a business write first only with an approved template. You&apos;ll pick one in the chat; normal messages open once the customer replies.
                </p>
              )}
              {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}
            </>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={busy || !chosen}>{busy ? "Starting…" : "Start chat"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
