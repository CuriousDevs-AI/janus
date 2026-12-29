"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Shopify and Cashfree make the key they sign with: it is pasted here, and never shown again. */
export function SigningKey({ connectionId, name, saved, onSaved }: { connectionId: string; name: string; saved: boolean; onSaved: () => void }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const id = `signing-key-${connectionId}`;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api(`/plugins/connections/${connectionId}/signing-key`, { method: "PUT", body: JSON.stringify({ key: key.trim() }) });
      setKey("");
      toast.success("Key saved. Janus accepts what is signed with it from now on.");
      onSaved();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="grid gap-1.5">
      <Label htmlFor={id}>{saved ? `Replace the key from ${name}` : `Key from ${name}`}</Label>
      <div className="flex flex-wrap gap-2">
        <Input id={id} type="password" autoComplete="off" required minLength={16} maxLength={300} value={key} onChange={(e) => setKey(e.target.value)} className="max-w-xs" />
        <Button size="sm" disabled={busy}>{busy ? "Saving…" : "Save key"}</Button>
      </div>
      <p className="text-[11px] text-muted-foreground">
        {saved ? "A key is saved. A new one replaces it at once." : "Nothing is accepted until the key is saved."} It is kept encrypted and never shown again.
      </p>
    </form>
  );
}
