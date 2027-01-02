"use client";

import * as React from "react";
import { toast } from "sonner";
import { CheckCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { acknowledgeITPolicy, type ITPolicy } from "@/lib/it/it-records";
import { formatDate, formatDateTime } from "@/lib/format";

/** IT policies to read, each acknowledged by the person signed in and nobody else. */
export function ITPolicyList({ policies, onChange, showPeople = false }: { policies: ITPolicy[]; onChange: () => void; showPeople?: boolean }) {
  const [saving, setSaving] = React.useState<string | null>(null);

  async function acknowledge(policy: ITPolicy) {
    setSaving(policy.id);
    const problem = await acknowledgeITPolicy(policy.id);
    setSaving(null);
    if (problem) toast.error(problem);
    else {
      toast.success(`You acknowledged ${policy.name}`);
      onChange();
    }
  }

  return (
    <ul className="grid gap-3">
      {policies.map((policy) => (
        <li key={policy.id} className="grid gap-2 border border-border bg-surface p-4 text-sm">
          <h2 className="text-base font-semibold">{policy.name} <span className="text-sm font-normal text-muted-foreground">· v{policy.version} · effective {formatDate(policy.effective_on)}{showPeople ? ` · ${policy.acknowledged.length} acknowledged` : ""}</span></h2>
          <p className="whitespace-pre-wrap text-sm text-muted-foreground">{policy.body}</p>
          {showPeople && policy.acknowledged.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {policy.acknowledged.map((one, index) => <Badge key={index} variant={one.at ? "success" : "neutral"}>{one.name} · {one.at ? formatDateTime(one.at) : "recorded earlier, not confirmed"}</Badge>)}
            </div>
          )}
          {policy.mine
            ? <p className="flex items-center gap-1.5 text-xs text-success"><CheckCheck className="size-3.5" />You acknowledged this on {formatDateTime(policy.mine)}</p>
            : <div className="flex flex-wrap items-center gap-3"><Button size="sm" disabled={saving !== null} onClick={() => void acknowledge(policy)}>{saving === policy.id ? "Saving…" : "I have read this"}</Button><span className="text-xs text-warning">Needs your acknowledgement</span></div>}
        </li>
      ))}
    </ul>
  );
}
