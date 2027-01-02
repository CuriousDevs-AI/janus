"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useApi } from "@/lib/api/use-api";
import { assignSupportTicket, closeSupportTicket, escalateSupportTicket, resolveSupportTicket } from "@/lib/support/ticket-records";
import type { Ticket } from "@/lib/types";

export type TicketStep = "resolve" | "escalate" | "close";

const WORDS: Record<TicketStep, { title: string; about: string; label: string; placeholder: string; button: string; done: string }> = {
  resolve: { title: "Resolve ticket", about: "Write what solved it, so the next person with this problem finds it.", label: "Solution", placeholder: "What was done for the customer?", button: "Resolve ticket", done: "Ticket resolved" },
  escalate: { title: "Escalate ticket", about: "The person you choose takes the ticket over and is told why.", label: "Reason", placeholder: "Why does it need them?", button: "Escalate ticket", done: "Ticket escalated" },
  close: { title: "Close without a solution", about: "Use Resolve when the problem is solved. Closing keeps the reason in the history.", label: "Reason", placeholder: "For example: a duplicate, or the customer withdrew it", button: "Close ticket", done: "Ticket closed" },
};

/** Asks for what a step needs (the solution, or to whom and why) before it is taken. */
export function TicketStepDialog({ ticket, step, onClose }: { ticket: Ticket; step: TicketStep; onClose: () => void }) {
  const words = WORDS[step];
  const team = useApi<{ id: string; name: string }[]>("/support/people");
  const [person, setPerson] = React.useState("");
  const [text, setText] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  // A resolved ticket has an owner: who solved it is asked when nobody holds it.
  const needsOwner = step === "resolve" && !ticket.assigneeId;
  const needsPerson = step === "escalate" || needsOwner;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    let error = needsOwner ? await assignSupportTicket(ticket.id, person) : null;
    error ??= step === "resolve" ? await resolveSupportTicket(ticket.id, text) : step === "escalate" ? await escalateSupportTicket(ticket.id, person, text) : await closeSupportTicket(ticket.id, text);
    setSaving(false);
    if (error) {
      toast.error(error);
      return;
    }
    toast.success(words.done);
    onClose();
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{words.title}</DialogTitle>
          <DialogDescription>{words.about}</DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void submit(event)} className="flex flex-col gap-3">
          {needsPerson && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="ticket-step-person">{step === "escalate" ? "Escalate to" : "Solved by"}</Label>
              <Select value={person} onValueChange={setPerson}>
                <SelectTrigger id="ticket-step-person"><SelectValue placeholder="Choose a person" /></SelectTrigger>
                <SelectContent>{(team.data ?? []).map((one) => <SelectItem key={one.id} value={one.id}>{one.name}</SelectItem>)}</SelectContent>
              </Select>
              {team.error && <p className="text-[11px] text-danger">{team.error}</p>}
            </div>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ticket-step-text">{words.label}</Label>
            <Textarea id="ticket-step-text" maxLength={300} placeholder={words.placeholder} value={text} onChange={(event) => setText(event.target.value)} />
          </div>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={saving || text.trim().length < 3 || (needsPerson && !person)}>{saving ? "Saving…" : words.button}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
