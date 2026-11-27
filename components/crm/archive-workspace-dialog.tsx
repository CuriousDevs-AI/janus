"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogDescription,
  DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

export function ArchiveWorkspaceDialog({ open, onOpenChange, crmName, isDefault, leadCount, dealCount, busy, onConfirm }: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  crmName: string;
  isDefault: boolean;
  leadCount: number;
  dealCount: number;
  busy: boolean;
  onConfirm: () => void;
}) {
  const [typed, setTyped] = useState("");
  const confirmed = typed.trim().toLowerCase() === crmName.trim().toLowerCase();

  return (
    <Dialog open={open} onOpenChange={(v) => { setTyped(""); onOpenChange(v); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle className="text-danger">Archive CRM Workspace</DialogTitle>
          <DialogDescription>
            This will archive <strong>&quot;{crmName}&quot;</strong> and hide it from navigation.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="rounded-lg border border-warning/30 bg-warning/10 px-4 py-3 text-xs">
            <p className="font-semibold text-warning">What happens when you archive:</p>
            <ul className="mt-1.5 list-inside list-disc space-y-1 text-muted-foreground">
              <li><strong>{leadCount}</strong> lead{leadCount !== 1 ? "s" : ""} and <strong>{dealCount}</strong> deal{dealCount !== 1 ? "s" : ""} will be hidden from lists</li>
              <li>Data is preserved and can be restored</li>
              <li>Customers are shared and not affected</li>
              <li>This action is logged in audit logs</li>
            </ul>
          </div>
          <div>
            <Label htmlFor="archive-confirm" className="text-xs">
              Type <strong className="text-danger">{crmName}</strong> to confirm
            </Label>
            <Input id="archive-confirm" className="mt-1.5" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={crmName} autoComplete="off" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={() => { setTyped(""); onOpenChange(false); }}>Cancel</Button>
          <Button variant="destructive" disabled={busy || !confirmed || isDefault} onClick={onConfirm}>
            {busy ? "Archiving…" : "I understand, archive this CRM"}
          </Button>
        </DialogFooter>
        {isDefault && <p className="text-xs text-warning">The default CRM cannot be archived.</p>}
      </DialogContent>
    </Dialog>
  );
}
