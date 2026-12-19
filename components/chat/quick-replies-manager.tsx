"use client";
import { useState } from "react";
import { Pencil, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { QuickReply } from "@/lib/api/types";
import { VARIABLE_LABELS } from "@/lib/chat/chat-words";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";

/**
 * Saved answers: type /title in a reply to use one. {{first_name}} and the other CRM values are
 * filled in for the customer. Shared ones are for the whole team; only their author edits them.
 */
export function QuickRepliesManager({
  open,
  onOpenChange,
  onChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChanged: () => void;
}) {
  const replies = useApi<QuickReply[]>(open ? "/whatsapp/quick-replies" : null);
  const [editing, setEditing] = useState<QuickReply | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [shared, setShared] = useState(false);
  const [busy, setBusy] = useState(false);

  function edit(reply: QuickReply | null) {
    setEditing(reply);
    setTitle(reply?.title ?? "");
    setBody(reply?.body ?? "");
    setShared(reply?.shared ?? false);
  }
  function changed() {
    replies.reload();
    onChanged();
  }
  async function save() {
    setBusy(true);
    try {
      await api(editing ? `/whatsapp/quick-replies/${editing.id}` : "/whatsapp/quick-replies", {
        method: editing ? "PUT" : "POST",
        body: JSON.stringify({ title: title.trim().replace(/^\//, ""), body, shared }),
      });
      toast.success(editing ? "Quick reply saved." : "Quick reply added.");
      edit(null);
      changed();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function remove(reply: QuickReply) {
    try {
      await api(`/whatsapp/quick-replies/${reply.id}`, { method: "DELETE" });
      if (editing?.id === reply.id) edit(null);
      changed();
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { onOpenChange(next); if (!next) edit(null); }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>Quick replies</DialogTitle>
          <DialogDescription>Type / and the title in a reply to use one. CRM values in double braces are filled in.</DialogDescription>
        </DialogHeader>
        <div className="flex max-h-56 flex-col overflow-y-auto border border-border">
          {replies.loading && !replies.data && <p className="p-3 text-xs text-muted-foreground">Loading…</p>}
          {replies.data?.length === 0 && <p className="p-3 text-xs text-muted-foreground">None yet. Add your most-typed answers below.</p>}
          {replies.data?.map((r) => (
            <div key={r.id} className="flex items-start gap-2 border-b border-border/60 px-3 py-2 last:border-b-0">
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium">
                  /{r.title} {r.shared && <span className="ml-1 bg-surface-2 px-1 text-[10px] font-normal text-muted-foreground">Team</span>}
                </p>
                <p className="truncate text-[11px] text-muted-foreground">{r.body}</p>
              </div>
              {r.mine && (
                <>
                  <Button size="icon" variant="ghost" className="size-7" aria-label={`Edit ${r.title}`} onClick={() => edit(r)}>
                    <Pencil className="size-3.5" />
                  </Button>
                  <Button size="icon" variant="ghost" className="size-7" aria-label={`Delete ${r.title}`} onClick={() => void remove(r)}>
                    <Trash2 className="size-3.5" />
                  </Button>
                </>
              )}
            </div>
          ))}
        </div>
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => { e.preventDefault(); void save(); }}
        >
          <p className="text-xs font-medium">{editing ? `Edit /${editing.title}` : "New quick reply"}</p>
          <div className="grid gap-1">
            <Label htmlFor="qr-title" className="text-xs">Title (what you type after /)</Label>
            <Input id="qr-title" value={title} maxLength={100} required placeholder="price" onChange={(e) => setTitle(e.target.value)} />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="qr-body" className="text-xs">Message</Label>
            <Textarea id="qr-body" value={body} maxLength={4096} required className="min-h-20 text-[13px]" placeholder="Hi {{first_name}}, here is our latest price list…" onChange={(e) => setBody(e.target.value)} />
            <p className="text-[11px] text-muted-foreground">
              You can use {Object.keys(VARIABLE_LABELS).map((k) => `{{${k}}}`).join(", ")}.
            </p>
          </div>
          <label className="flex items-center gap-2 text-xs">
            <Switch checked={shared} onCheckedChange={setShared} aria-label="Share with the team" />
            Share with the team
          </label>
          <div className="flex justify-end gap-2">
            {editing && <Button type="button" variant="ghost" size="sm" onClick={() => edit(null)}>Cancel</Button>}
            <Button type="submit" size="sm" disabled={busy || !title.trim() || !body.trim()}>
              {editing ? "Save" : "Add"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
