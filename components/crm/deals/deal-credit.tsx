"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Plus, Trash2, UserCog, Users } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Deal, DealSplit } from "@/lib/api/types";
import { formatCurrencyINR } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

interface Person { user_id: string; name: string }

/**
 * Who owns the deal and who gets credit for it. Changing the owner moves the lead, the deal and
 * their open follow-ups together; credit can be split between people, adding up to 100%.
 */
export function DealCredit({ deal, canAssign, onChanged }: { deal: Deal; canAssign: boolean; onChanged: () => void }) {
  const splits = useApi<DealSplit[]>(`/deals/${deal.id}/splits`);
  const people = useApi<Person[]>(canAssign ? "/members/directory" : null);
  const [owning, setOwning] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const shared = (splits.data?.length ?? 0) > 1;

  return (
    <section className="rounded-lg border border-border bg-surface p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Owner and credit</h2>
        {canAssign && (
          <div className="flex gap-1">
            <Button size="sm" variant="ghost" className="gap-1.5" onClick={() => setOwning(true)}>
              <UserCog className="size-3.5" /> Change owner
            </Button>
            {deal.ownerId && (
              <Button size="sm" variant="ghost" className="gap-1.5" onClick={() => setSplitting(true)}>
                <Users className="size-3.5" /> Split credit
              </Button>
            )}
          </div>
        )}
      </div>
      <p className="text-sm">
        <span className="text-muted-foreground">Owner </span>
        <span className="font-medium">{deal.ownerName ?? "Unassigned"}</span>
      </p>
      {shared && (
        <ul className="mt-2 space-y-1 text-sm">
          {splits.data!.map((s) => (
            <li key={s.userId} className="flex justify-between gap-3">
              <span>{s.name}</span>
              <span className="tabular-nums text-muted-foreground">
                {Number(s.sharePct)}% · {formatCurrencyINR(Number(s.amount), false)}
              </span>
            </li>
          ))}
        </ul>
      )}

      {owning && (
        <OwnerDialog
          deal={deal}
          people={people.data ?? []}
          shared={shared}
          onClose={() => setOwning(false)}
          onSaved={() => { setOwning(false); splits.reload(); onChanged(); }}
        />
      )}
      {splitting && splits.data && (
        <SplitDialog
          deal={deal}
          people={people.data ?? []}
          current={splits.data}
          onClose={() => setSplitting(false)}
          onSaved={() => { setSplitting(false); splits.reload(); }}
        />
      )}
    </section>
  );
}

function OwnerDialog({
  deal, people, shared, onClose, onSaved,
}: { deal: Deal; people: Person[]; shared: boolean; onClose: () => void; onSaved: () => void }) {
  const [owner, setOwner] = useState(deal.ownerId ?? "");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await api(`/deals/${deal.id}/owner`, { method: "PUT", body: JSON.stringify({ ownerId: owner || null }) });
      toast.success("Owner changed");
      onSaved();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Change owner</DialogTitle>
          <DialogDescription>
            The lead, this deal and their open follow-ups move to the new owner.
            {shared && " The credit split is cleared: the new owner gets all of it."}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-1.5">
          <Label htmlFor="deal-owner">Owner</Label>
          <select id="deal-owner" value={owner} onChange={(e) => setOwner(e.target.value)} className="h-8 w-full border border-input bg-surface-2 px-2 text-sm">
            <option value="">Unassigned (shared pool)</option>
            {people.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}
          </select>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || owner === (deal.ownerId ?? "")} onClick={() => void save()}>{busy ? "Saving…" : "Change owner"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SplitDialog({
  deal, people, current, onClose, onSaved,
}: { deal: Deal; people: Person[]; current: DealSplit[]; onClose: () => void; onSaved: () => void }) {
  const [rows, setRows] = useState(current.map((s) => ({ userId: s.userId, share: String(Number(s.sharePct)) })));
  const [busy, setBusy] = useState(false);
  const total = rows.reduce((sum, r) => sum + (Number(r.share) || 0), 0);
  const ownerKept = rows.some((r) => r.userId === deal.ownerId);
  const repeated = new Set(rows.map((r) => r.userId)).size !== rows.length;
  const valid = Math.abs(total - 100) < 0.001 && ownerKept && !repeated && rows.every((r) => r.userId && Number(r.share) > 0);

  async function save() {
    setBusy(true);
    try {
      await api(`/deals/${deal.id}/splits`, {
        method: "PUT",
        body: JSON.stringify({ splits: rows.map((r) => ({ userId: r.userId, sharePct: r.share })) }),
      });
      toast.success("Credit saved");
      onSaved();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Split credit</DialogTitle>
          <DialogDescription>Who gets credit for this deal. The owner keeps a share; shares add up to 100%.</DialogDescription>
        </DialogHeader>
        <ul className="space-y-2">
          {rows.map((row, i) => (
            <li key={i} className="flex items-center gap-2">
              <select
                aria-label="Person"
                value={row.userId}
                onChange={(e) => setRows(rows.map((r, j) => (j === i ? { ...r, userId: e.target.value } : r)))}
                className="h-8 flex-1 border border-input bg-surface-2 px-2 text-sm"
              >
                <option value="">Choose…</option>
                {people.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}
              </select>
              <Input
                aria-label="Share percent"
                type="number"
                min="1"
                max="100"
                step="any"
                className="h-8 w-20"
                value={row.share}
                onChange={(e) => setRows(rows.map((r, j) => (j === i ? { ...r, share: e.target.value } : r)))}
              />
              <span className="text-xs text-muted-foreground">%</span>
              <Button variant="ghost" size="sm" className="size-7 p-0" aria-label="Remove" disabled={rows.length === 1} onClick={() => setRows(rows.filter((_, j) => j !== i))}>
                <Trash2 className="size-3.5" />
              </Button>
            </li>
          ))}
        </ul>
        <div className="flex items-center justify-between text-xs">
          <Button size="sm" variant="outline" className="gap-1" disabled={rows.length >= 10} onClick={() => setRows([...rows, { userId: "", share: "" }])}>
            <Plus className="size-3.5" /> Add person
          </Button>
          <span className={Math.abs(total - 100) < 0.001 ? "text-success" : "text-warning"}>Total {total}%</span>
        </div>
        {!ownerKept && <p className="text-xs text-warning">The owner ({deal.ownerName}) must keep a share.</p>}
        {repeated && <p className="text-xs text-warning">Each person can have one share.</p>}
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !valid} onClick={() => void save()}>{busy ? "Saving…" : "Save credit"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
