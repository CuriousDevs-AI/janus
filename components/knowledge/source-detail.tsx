"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, ExternalLink, FileUp, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { api, APIError, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { KnowledgeSourceDetail } from "@/lib/api/knowledge-types";
import { formatDateTime } from "@/lib/utils";
import { InternalBadge, KindIcon, StatusBadge, formatBytes, kindLabel } from "@/components/knowledge/knowledge-ui";

const ACCEPT = ".pdf,.docx,.xlsx,.csv,.txt,.md";

/** One knowledge source: what was read from it, its passages, and (for managers) rename,
 * replace, re-index, internal-only and remove. */
export function SourceDetail({ id }: { id: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const workspace = params.get("workspace");
  const back = workspace ? `/knowledge?workspace=${encodeURIComponent(workspace)}` : "/knowledge";
  const found = useApi<KnowledgeSourceDetail>(/^\d+$/.test(id) ? `/knowledge/sources/${id}` : null);
  const source = found.data;
  // The people who run the source's workspace manage it (knowledge:manage manages them all).
  const manage = source?.canManage ?? false;
  const { reload } = found;
  const [editing, setEditing] = React.useState(false);
  const [name, setName] = React.useState("");
  const [body, setBody] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [removing, setRemoving] = React.useState(false);
  const [hash, setHash] = React.useState("");
  const picker = React.useRef<HTMLInputElement>(null);

  React.useEffect(() => {
    if (source?.status !== "processing") return;
    const timer = window.setInterval(reload, 3000);
    return () => window.clearInterval(timer);
  }, [source?.status, reload]);

  // A citation links to #p<passage>: show that passage.
  React.useEffect(() => {
    const read = () => setHash(window.location.hash.slice(1));
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  React.useEffect(() => {
    if (hash && source) document.getElementById(hash)?.scrollIntoView({ block: "center" });
  }, [hash, source]);

  const run = async (work: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await work(); toast.success(done); reload(); return true; } catch (error) { toast.error(message(error)); return false; } finally { setBusy(false); }
  };

  if (!/^\d+$/.test(id) || (found.error && !source)) {
    const missing = !/^\d+$/.test(id) || found.error?.toLowerCase().includes("not found");
    return <div className="mx-auto flex max-w-[900px] flex-col items-center gap-3 px-6 py-16 text-center">
      <p className="text-sm font-medium">{missing ? "This knowledge source was not found." : `It could not be read: ${found.error}`}</p>
      <Button size="sm" variant="secondary" asChild><Link href={back}><ArrowLeft className="size-3.5" />Back to Knowledge</Link></Button>
    </div>;
  }
  if (!source) return <p className="px-6 py-10 text-sm text-muted-foreground">Reading this source…</p>;

  const editable = source.type === "text" || source.type === "fact";
  const startEdit = () => { setName(source.name); setBody(source.content ?? ""); setEditing(true); };
  const save = async () => {
    const ok = await run(() => api(`/knowledge/sources/${source.id}`, { method: "PATCH", body: JSON.stringify(editable && body.trim() !== (source.content ?? "") ? { name: name.trim(), body } : { name: name.trim() }) }), "Saved. AI uses the new words now.");
    if (ok) setEditing(false);
  };
  const replace = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) { toast.error(`This file is ${formatBytes(file.size)}; the most is 5 MB.`); return; }
    const form = new FormData();
    form.append("file", file);
    await run(() => api(`/knowledge/sources/${source.id}/file`, { method: "PUT", body: form }), `Reading ${file.name}. The old version is used until it is ready.`);
  };
  const remove = async () => {
    setBusy(true);
    try {
      await api(`/knowledge/sources/${source.id}`, { method: "DELETE" });
      toast.success(`Removed “${source.name}”.`);
      router.push(back);
    } catch (error) {
      toast.error(error instanceof APIError ? error.message : message(error));
      setBusy(false);
    }
  };

  const facts: [string, React.ReactNode][] = [
    ["Kind", kindLabel(source)],
    ...(source.filename ? [["File", `${source.filename}${source.sizeBytes ? ` · ${formatBytes(source.sizeBytes)}` : ""}`] as [string, React.ReactNode]] : []),
    ...(source.url ? [["Page", <a key="url" href={source.url} target="_blank" rel="noopener noreferrer nofollow" className="inline-flex items-center gap-1 break-all text-accent hover:underline">{source.url}<ExternalLink className="size-3 shrink-0" aria-hidden /></a>] as [string, React.ReactNode]] : []),
    ["Version", String(source.version)],
    ["Added", `${formatDateTime(source.createdAt)}${source.createdBy ? ` by ${source.createdBy.name}` : ""}`],
    ["Last read", source.refreshedAt ? formatDateTime(source.refreshedAt) : "Not yet"],
    ["Used by AI", source.usedIn30Days ? `${source.usedIn30Days} answer${source.usedIn30Days === 1 ? "" : "s"} in the last 30 days` : "Not in the last 30 days"],
  ];

  return (
    <div className="mx-auto flex w-full max-w-[900px] flex-col gap-5 px-4 pb-10 pt-6 sm:px-6">
      <Link href={back} className="inline-flex w-fit items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" />Knowledge</Link>
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2">
          <KindIcon source={source} className="mt-1.5 size-5" />
          <div className="min-w-0">
            <h1 className="break-words text-[22px] font-semibold leading-7">{source.name}</h1>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5"><StatusBadge source={source} />{source.internal && <InternalBadge />}<span className="border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground" title="Which workspace's AI uses it">Used by {source.area === "company" ? "every workspace" : source.areaLabel}</span></div>
          </div>
        </div>
        {manage && <div className="flex flex-wrap gap-2">
          {source.status === "needs_review" && <Button size="sm" disabled={busy} onClick={() => void run(() => api(`/knowledge/sources/${source.id}/approve`, { method: "POST" }), "Approved. AI can use it now.")}>Approve for AI</Button>}
          <Button size="sm" variant="secondary" onClick={startEdit}><Pencil className="size-3.5" />{editable ? "Edit" : "Rename"}</Button>
          {source.type === "file" && <><Button size="sm" variant="secondary" disabled={busy} onClick={() => picker.current?.click()}><FileUp className="size-3.5" />Replace file</Button><input ref={picker} type="file" accept={ACCEPT} className="hidden" onChange={(event) => { void replace(event.target.files?.[0]); event.target.value = ""; }} /></>}
          {!editable && <Button size="sm" variant="secondary" disabled={busy || source.status === "processing"} onClick={() => void run(() => api(`/knowledge/sources/${source.id}/reindex`, { method: "POST" }), source.type === "url" ? "Fetching the page again." : "Reading the file again.")}><RefreshCw className="size-3.5" />Re-index</Button>}
          <Button size="sm" variant="destructive" onClick={() => setRemoving(true)}><Trash2 className="size-3.5" />Remove</Button>
        </div>}
      </header>

      {source.status === "failed" && <div role="alert" className="border border-danger/30 bg-danger-muted px-3 py-2 text-sm text-danger">{source.error ?? "It could not be read."}{manage && source.type !== "fact" && source.type !== "text" && " Fix it, then replace the file or re-index."}</div>}
      {source.status === "needs_review" && <p className="border border-warning/30 bg-warning-muted px-3 py-2 text-sm">AI does not use this until someone with knowledge rights approves it.</p>}
      {source.status === "processing" && <p className="border border-info/30 bg-info-muted px-3 py-2 text-sm">Janus is reading this now; it is ready in a few seconds.{source.version > 1 && " The passages below are from the previous version until then."}</p>}

      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 border border-border bg-surface p-4 text-sm sm:grid-cols-[140px_1fr]">
        {facts.map(([label, value]) => <React.Fragment key={label}><dt className="text-muted-foreground">{label}</dt><dd className="min-w-0 break-words max-sm:mb-1">{value}</dd></React.Fragment>)}
        <dt className="text-muted-foreground">Internal only</dt>
        <dd className="flex items-center gap-2">
          {manage ? <Switch checked={source.internal} disabled={busy} aria-label="Internal only" onCheckedChange={(value) => void run(() => api(`/knowledge/sources/${source.id}`, { method: "PATCH", body: JSON.stringify({ internal: value }) }), value ? "Internal only: never quoted to customers." : "May now be quoted to customers.")} /> : null}
          <span className="text-muted-foreground">{source.internal ? "Never quoted to customers; used by the team" : "May be quoted in chat suggestions"}</span>
        </dd>
      </dl>

      <section aria-labelledby="passages" className="flex flex-col gap-2">
        <h2 id="passages" className="text-sm font-semibold">Passages <span className="font-normal text-muted-foreground tabular-nums">{source.passages}</span></h2>
        <p className="text-xs text-muted-foreground">AI is given the passages that match a question, never the whole source.{source.passages > source.passagesShown && ` The first ${source.passagesShown} are shown.`}</p>
        {source.passageList.length === 0
          ? <p className="text-sm text-muted-foreground">{source.status === "processing" ? "Not read yet." : "No passages."}</p>
          : <ol className="flex flex-col divide-y divide-border border border-border bg-surface">
            {source.passageList.map((passage) => (
              <li key={passage.id} id={`p${passage.id}`} className={`flex flex-col gap-1 p-3 ${hash === `p${passage.id}` ? "bg-accent-muted/50 outline outline-1 outline-accent" : ""}`}>
                <span className="text-xs text-muted-foreground tabular-nums">#{passage.index + 1}{passage.where ? ` · ${passage.where}` : ""}</span>
                <p className="whitespace-pre-line break-words text-[13px] leading-5">{passage.text}</p>
              </li>
            ))}
          </ol>}
      </section>

      <Dialog open={editing} onOpenChange={setEditing}>
        <DialogContent className="max-w-xl max-sm:inset-0 max-sm:h-dvh max-sm:max-w-none max-sm:translate-x-0 max-sm:translate-y-0 max-sm:overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editable ? "Edit" : "Rename"} “{source.name}”</DialogTitle>
            <DialogDescription>{editable ? "AI uses the new words as soon as you save." : "To change what it says, replace the file or re-index the page."}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-3">
            <label className="flex flex-col gap-1.5 text-sm font-medium">Name<Input value={name} maxLength={200} onChange={(event) => setName(event.target.value)} /></label>
            {editable && <label className="flex flex-col gap-1.5 text-sm font-medium">{source.type === "fact" ? "Fact" : "Text"}<Textarea rows={source.type === "fact" ? 4 : 12} value={body} maxLength={100000} onChange={(event) => setBody(event.target.value)} /></label>}
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
            <Button disabled={busy || !name.trim() || (editable && body.trim().length < 2)} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={removing} onOpenChange={setRemoving}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove “{source.name}”?</DialogTitle>
            <DialogDescription>AI stops using it at once, and its file and passages are deleted. This cannot be undone.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setRemoving(false)}>Keep it</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void remove()}>{busy ? "Removing…" : "Remove"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
