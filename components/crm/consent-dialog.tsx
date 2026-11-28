"use client";

import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { Contact } from "@/lib/api/types";
import { formatDateTime } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const SOURCES = ["Website form", "Signed order or contract", "WhatsApp message from the customer", "Recorded call", "In person"];

/**
 * What this customer has agreed to be contacted on. Granting an opt-in needs where the permission
 * came from, so it can be shown later (DPDP); every change is kept on the customer's timeline.
 */
export function ConsentDialog({
  contact,
  open,
  onOpenChange,
  onSaved,
}: {
  contact: Contact;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [whatsapp, setWhatsapp] = useState(contact.whatsappOptIn);
  const [email, setEmail] = useState(Boolean(contact.emailOptIn));
  const [dnc, setDnc] = useState(contact.doNotContact);
  const [source, setSource] = useState(contact.consentSource ?? "");
  const [busy, setBusy] = useState(false);
  const granting = (whatsapp && !contact.whatsappOptIn) || (email && !contact.emailOptIn);
  const needsSource = granting && !source.trim();

  async function save() {
    setBusy(true);
    try {
      await api(`/contacts/${contact.id}/consent`, {
        method: "PATCH",
        body: JSON.stringify({ whatsappOptIn: whatsapp, emailOptIn: email, doNotContact: dnc, consentSource: source.trim() || null }),
      });
      toast.success("Consent saved");
      onSaved();
      onOpenChange(false);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  function setDoNotContact(on: boolean) {
    setDnc(on);
    if (on) {
      setWhatsapp(false);
      setEmail(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Contact consent</DialogTitle>
          <DialogDescription>
            What {contact.name || "this customer"} has agreed to. Marketing messages need permission; order
            updates and replies do not.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4 text-sm">
          <label className="flex items-center justify-between gap-3">
            <span>
              <span className="font-medium">WhatsApp marketing</span>
              <span className="block text-xs text-muted-foreground">Offers and updates sent as WhatsApp templates</span>
            </span>
            <Switch checked={whatsapp} disabled={dnc} onCheckedChange={setWhatsapp} />
          </label>
          <label className="flex items-center justify-between gap-3">
            <span>
              <span className="font-medium">Email marketing</span>
              <span className="block text-xs text-muted-foreground">Newsletters and promotional email</span>
            </span>
            <Switch checked={email} disabled={dnc} onCheckedChange={setEmail} />
          </label>
          <label className="flex items-center justify-between gap-3 border-t border-border pt-3">
            <span>
              <span className="font-medium text-danger">Do not contact</span>
              <span className="block text-xs text-muted-foreground">Asked not to be contacted for marketing at all</span>
            </span>
            <Switch checked={dnc} onCheckedChange={setDoNotContact} />
          </label>
          <div className="space-y-1.5">
            <Label htmlFor="consent-source">Where the permission came from</Label>
            <Input
              id="consent-source"
              list="consent-sources"
              value={source}
              maxLength={80}
              placeholder="e.g. Website form"
              onChange={(e) => setSource(e.target.value)}
            />
            <datalist id="consent-sources">{SOURCES.map((s) => <option key={s} value={s} />)}</datalist>
            {needsSource && <p className="text-xs text-warning">Needed when you turn an opt-in on.</p>}
          </div>
          {contact.consentUpdatedAt && (
            <p className="text-xs text-muted-foreground">Last changed {formatDateTime(contact.consentUpdatedAt)}. Every change is on the timeline.</p>
          )}
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button disabled={busy || needsSource} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
