"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, ArrowLeft, Pencil, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { Button } from "@/components/ui/button";
import { CoIcon } from "@/components/crm/custom-objects/co-icon";
import { RecordFormDialog, useLayoutSections } from "@/components/crm/custom-objects/record-form";
import { RelatedRecords } from "@/components/crm/custom-objects/related-records";
import { inSentence, linkHref, shownValue, type CoRecord, type CustomObject } from "@/lib/crm/custom-objects";
import { formatDateTime } from "@/lib/format";

/** One custom record: its fields in the page layout's sections, who added and changed it, and
 * the other custom records that link to it. */
export function RecordDetail({ objectKey, recordId }: { objectKey: string; recordId: string }) {
  const router = useRouter();
  const object = useApi<CustomObject>(`/custom-objects/${objectKey}`);
  const rec = useApi<CoRecord>(`/custom-objects/${objectKey}/records/${encodeURIComponent(recordId)}`);
  const obj = object.data;
  const sections = useLayoutSections(obj);
  const [editing, setEditing] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  const error = object.error || rec.error;
  if (error) {
    return (
      <div className="mx-auto max-w-4xl p-4 sm:p-6">
        <Link href={`/records/${objectKey}?workspace=crm-sales`} className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" />Back</Link>
        <p role="alert" className="mt-4 text-sm text-danger">{error}</p>
      </div>
    );
  }
  if (!obj || !rec.data) return <div className="p-6 text-sm text-muted-foreground">Loading…</div>;
  const record = rec.data;

  async function remove() {
    if (!window.confirm(`Delete this ${inSentence(obj!.name)}? This cannot be undone.`)) return;
    setBusy(true);
    try {
      await api(`/custom-objects/${objectKey}/records/${record.id}`, { method: "DELETE" });
      toast.success(`${obj!.name} deleted`);
      router.push(`/records/${objectKey}?workspace=crm-sales`);
    } catch (e) {
      toast.error(message(e));
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5 p-4 sm:p-6">
      <Link href={`/records/${objectKey}?workspace=crm-sales`} className="inline-flex w-fit items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-3.5" /> Back to {inSentence(obj.plural)}
      </Link>
      <header className="flex flex-wrap items-start justify-between gap-3 border border-border bg-surface p-5 shadow-sm">
        <div className="min-w-0">
          <p className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"><CoIcon name={obj.icon} className="size-3.5 text-accent" />{obj.name}</p>
          <h1 className="mt-1 break-words text-xl font-semibold">{record.title || `${obj.name} ${record.id}`}</h1>
          <p className="mt-1 text-[11px] text-muted-foreground">
            Added {formatDateTime(record.createdAt)}{record.createdBy ? ` by ${record.createdBy}` : ""}
            {record.updatedAt !== record.createdAt && <> · Changed {formatDateTime(record.updatedAt)}{record.updatedBy ? ` by ${record.updatedBy}` : ""}</>}
          </p>
        </div>
        <div className="flex gap-2">
          {obj.access.includes("edit") && <Button size="sm" variant="secondary" onClick={() => setEditing(true)}><Pencil className="size-3.5" />Edit</Button>}
          {obj.access.includes("delete") && <Button size="sm" variant="destructive" disabled={busy} onClick={() => void remove()}><Trash2 className="size-3.5" />Delete</Button>}
        </div>
      </header>
      {record.attention && (
        <div role="status" className="flex flex-wrap items-start gap-2 border border-warning/30 bg-warning-muted px-4 py-3 text-sm">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <p className="min-w-0 flex-1">{record.attention}</p>
          {obj.access.includes("edit") && <Button size="sm" variant="secondary" onClick={() => setEditing(true)}>Fix it</Button>}
        </div>
      )}
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-5">
          {sections.map((section) => (
            <section key={section.title} className="border border-border bg-surface shadow-sm">
              <h2 className="border-b border-border px-5 py-2.5 text-sm font-semibold">{section.title}</h2>
              <dl className="grid gap-x-6 gap-y-3 px-5 py-4 sm:grid-cols-2">
                {section.fields.map((field) => {
                  const link = record.links[field.key];
                  const href = link ? linkHref(link) : null;
                  const text = shownValue(field, record.values[field.key], link);
                  return (
                    <div key={field.key} className={field.type === "longtext" ? "sm:col-span-2" : undefined}>
                      <dt className="text-[11px] font-medium text-muted-foreground">{field.label}</dt>
                      <dd className={`mt-0.5 break-words text-sm ${field.type === "longtext" ? "whitespace-pre-wrap" : ""}`}>
                        {href ? <Link href={href} className="text-accent hover:underline">{text}</Link>
                          : field.type === "url" && text ? <a href={text} target="_blank" rel="noreferrer" className="text-accent hover:underline">{text}</a>
                          : field.type === "phone" && text ? <a href={`tel:${text.replace(/[^\d+]/g, "")}`} className="text-accent hover:underline">{text}</a>
                          : field.type === "email" && text ? <a href={`mailto:${text}`} className="text-accent hover:underline">{text}</a>
                          : text || <span className="text-muted-foreground">—</span>}
                      </dd>
                    </div>
                  );
                })}
              </dl>
            </section>
          ))}
        </div>
        <aside className="flex min-w-0 flex-col gap-5">
          <RelatedRecords kind="record" id={record.id} label={record.title} />
        </aside>
      </div>
      {editing && (
        <RecordFormDialog key={record.updatedAt} obj={obj} record={record} open onOpenChange={setEditing} onSaved={() => rec.reload()} />
      )}
    </div>
  );
}
