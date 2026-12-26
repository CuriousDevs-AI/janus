"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { message } from "@/lib/api/client";
import { addOlderRecords, useOlderRecords, type OlderRecords } from "@/lib/stores/hr-server-sync";

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
/** Never whose: they may be another company's staff. */
function amount({ employees, others }: OlderRecords) {
  return [employees > 0 && count(employees, "employee", "employees"), others > 0 && count(others, employees ? "other record" : "HR record", employees ? "other records" : "HR records")].filter(Boolean).join(" and ");
}

/** Asks HR, once per page load, about HR records this browser kept before they said which company they belong to. */
export function OlderRecordsDialog({ company }: { company: string }) {
  const found = useOlderRecords((state) => state.found);
  const [busy, setBusy] = React.useState(false);
  const close = () => useOlderRecords.setState({ found: null });
  async function add() {
    setBusy(true);
    try {
      const left = await addOlderRecords();
      close();
      if (left) toast.warning(`Not everything was added to ${company}: ${amount(left)} stayed in this browser only.`, { duration: Infinity, closeButton: true });
      else toast.success(`The older HR records are now in ${company}.`);
    } catch (error) {
      toast.error(`The records were not added: ${message(error)}`);
    } finally {
      setBusy(false);
    }
  }
  if (!found) return null;
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && close()}>
      <DialogContent className="max-w-lg rounded-none">
        <DialogHeader>
          <DialogTitle>Older HR records in this browser</DialogTitle>
          <DialogDescription>
            This browser holds {amount(found)} that {company} does not have. They do not say which company they belong to, and may be from another of your companies.
          </DialogDescription>
        </DialogHeader>
        <p className="text-[13px] text-muted-foreground">
          {found.canAdd
            ? `Add them only if you know they belong to ${company}. Kinds of records ${company} already has are not added, and stay in this browser.`
            : `They cannot be added here, as ${company} already has its own records of these kinds. They stay in this browser.`}
        </p>
        <DialogFooter className="flex-wrap">
          <Button variant="outline" disabled={busy} onClick={close}>Not now</Button>
          {found.canAdd && <Button className="max-w-full" disabled={busy} onClick={() => void add()}><span className="truncate">{busy ? "Adding…" : `Add them to ${company}`}</span></Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
