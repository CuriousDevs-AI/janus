"use client";

import * as React from "react";
import Link from "next/link";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { Button } from "@/components/ui/button";
import { CoIcon } from "@/components/crm/custom-objects/co-icon";
import { RecordFormDialog } from "@/components/crm/custom-objects/record-form";
import { inSentence, type CustomObject, type RelatedGroup } from "@/lib/crm/custom-objects";
import { formatDate } from "@/lib/format";

/**
 * The company's own records (site visits, machines…) that link to this lead, deal, customer or
 * custom record, one list per record type and link field, with "Add" already linked here. Shows
 * nothing when no record type links to this kind of record.
 */
export function RelatedRecords({ kind, id, label, className }: {
  kind: "lead" | "deal" | "customer" | "record";
  id: string;
  /** This record's name, shown in the new record's link. */
  label: string;
  className?: string;
}) {
  const groups = useApi<RelatedGroup[]>(`/custom-records/related/${kind}/${encodeURIComponent(id)}`);
  const [adding, setAdding] = React.useState<{ obj: CustomObject; fieldKey: string } | null>(null);
  if (!groups.data?.length) return null;

  async function add(group: RelatedGroup) {
    try {
      const obj = await api<CustomObject>(`/custom-objects/${group.objectKey}`);
      setAdding({ obj, fieldKey: group.fieldKey });
    } catch (error) {
      toast.error(message(error));
    }
  }

  return (
    <>
      {groups.data.map((group) => {
        const several = groups.data!.filter((g) => g.objectKey === group.objectKey).length > 1;
        return (
          <section key={`${group.objectKey}:${group.fieldKey}`} className={className ?? "border border-border bg-surface p-5 shadow-sm"}>
            <div className="flex items-center justify-between gap-2">
              <h3 className="inline-flex items-center gap-1.5 text-sm font-semibold">
                <CoIcon name={group.icon} className="size-3.5 text-accent" />{group.objectPlural}{several ? ` (${group.fieldLabel})` : ""}
                <span className="text-xs font-normal text-muted-foreground">{group.total}</span>
              </h3>
              {group.canCreate && (
                <Button size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs" onClick={() => void add(group)}>
                  <Plus className="size-3" />Add
                </Button>
              )}
            </div>
            {group.records.length === 0 ? (
              <p className="mt-2 text-xs text-muted-foreground">No {inSentence(group.objectPlural)} linked yet.</p>
            ) : (
              <ul className="mt-2 divide-y divide-border">
                {group.records.map((r) => (
                  <li key={r.id} className="flex items-center justify-between gap-2 py-1.5 text-sm">
                    <Link href={`/records/${group.objectKey}/${r.id}?workspace=crm-sales`} className="truncate hover:underline">{r.title}</Link>
                    <span className="shrink-0 text-[11px] text-muted-foreground">{formatDate(r.updatedAt)}</span>
                  </li>
                ))}
              </ul>
            )}
            {group.total > group.records.length && (
              <Link href={`/records/${group.objectKey}?workspace=crm-sales`} className="mt-2 inline-block text-xs text-accent hover:underline">
                See all {inSentence(group.objectPlural)}
              </Link>
            )}
          </section>
        );
      })}
      {adding && (
        <RecordFormDialog
          obj={adding.obj}
          open
          onOpenChange={(open) => { if (!open) setAdding(null); }}
          preset={{
            values: { [adding.fieldKey]: id },
            links: { [adding.fieldKey]: { type: kind, id, label, visible: true, objectKey: null } },
          }}
          onSaved={() => groups.reload()}
        />
      )}
    </>
  );
}
