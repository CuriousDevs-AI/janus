"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { BookOpen, FileSpreadsheet, FileText, Globe, MoreHorizontal, Plus, RefreshCw, ScrollText, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { KnowledgeArea, KnowledgeSource, KnowledgeSources } from "@/lib/api/knowledge-types";
import { AREA_COPY, areaOf } from "@/lib/knowledge-areas";
import { formatRelativeTime } from "@/lib/utils";
import { AddSourceDialog, type AddTab } from "@/components/knowledge/add-source-dialog";
import { InternalBadge, KindIcon, StatusBadge, formatBytes, kindLabel, sourceHref } from "@/components/knowledge/knowledge-ui";
import { TestBox } from "@/components/knowledge/test-box";
import { SemanticNote } from "@/components/knowledge/semantic-note";
import { formatDateTime } from "@/lib/format";

const STARTER_ICONS = { file: FileSpreadsheet, text: ScrollText, url: Globe, fact: FileText } as const;

function Updated({ source }: { source: KnowledgeSource }) {
  const by = source.updatedBy?.name ?? source.createdBy?.name;
  return <span title={formatDateTime(source.updatedAt, { day: "2-digit", month: "2-digit", year: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" })}>{formatRelativeTime(source.updatedAt)}{by ? ` by ${by}` : ""}</span>;
}

/** Which workspace's AI uses it. */
function AreaBadge({ source }: { source: KnowledgeSource }) {
  return <span className="mt-1 inline-flex w-fit border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground" title="Which workspace's AI uses it">{source.areaLabel}</span>;
}

function Detail({ source }: { source: KnowledgeSource }) {
  const parts = [kindLabel(source)];
  if (source.filename && source.filename !== source.name) parts.push(source.filename);
  if (source.sizeBytes) parts.push(formatBytes(source.sizeBytes));
  if (source.url) parts.push(source.url.replace(/^https?:\/\//, ""));
  return <span className="block truncate text-xs text-muted-foreground">{parts.join(" · ")}</span>;
}

/** Knowledge for the workspace the page was opened from (its own sources and the company-wide),
 * or everything the person may read: each source's state, where it belongs, and a test box. */
export function SourcesPage() {
  const router = useRouter();
  const params = useSearchParams();
  const workspace = params.get("workspace");
  const area = areaOf(workspace);
  const copy = AREA_COPY[area ?? "company"];
  const list = useApi<KnowledgeSources>(`/knowledge/sources${area ? `?area=${area}` : ""}`);
  const [adding, setAdding] = React.useState(false);
  const [tab, setTab] = React.useState<AddTab>("file");
  const [filter, setFilter] = React.useState("");
  const [removing, setRemoving] = React.useState<KnowledgeSource | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);

  const sources = React.useMemo(() => list.data?.sources ?? [], [list.data]);
  const limits = list.data?.limits;
  // Whether new knowledge waits for approval before AI uses it: changed here, where it applies.
  const setReview = async (requireReview: boolean) => {
    try {
      await api("/knowledge/settings", { method: "PUT", body: JSON.stringify({ requireReview }) });
      toast.success(requireReview ? "New sources now wait for review before AI uses them." : "AI now uses new sources as soon as they are ready.");
      list.reload();
    } catch (error) { toast.error(message(error)); }
  };
  // Where the person may add: the page's workspace first, then the company-wide.
  const addable = (list.data?.areas ?? []).filter((a) => a.canManage);
  const manage = addable.length > 0;
  const showArea = !area || sources.some((source) => source.area !== sources[0]?.area);
  const processing = sources.some((source) => source.status === "processing");
  const { reload } = list;

  // While anything is being read, look again every 3 seconds.
  React.useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(reload, 3000);
    return () => window.clearInterval(timer);
  }, [processing, reload]);

  const open = (next: AddTab) => { setTab(next); setAdding(true); };
  const shown = filter.trim() ? sources.filter((source) => `${source.name} ${source.filename ?? ""} ${source.url ?? ""}`.toLowerCase().includes(filter.trim().toLowerCase())) : sources;
  const failed = sources.filter((source) => source.status === "failed").length;
  const waiting = sources.filter((source) => source.status === "needs_review").length;

  const act = async (source: KnowledgeSource, action: "reindex" | "internal" | "approve" | KnowledgeArea) => {
    setBusy(source.id);
    try {
      if (action === "reindex") await api(`/knowledge/sources/${source.id}/reindex`, { method: "POST" });
      else if (action === "approve") await api(`/knowledge/sources/${source.id}/approve`, { method: "POST" });
      else if (action === "internal") await api(`/knowledge/sources/${source.id}`, { method: "PATCH", body: JSON.stringify({ internal: !source.internal }) });
      else await api(`/knowledge/sources/${source.id}`, { method: "PATCH", body: JSON.stringify({ area: action }) });
      const moved = addable.find((a) => a.id === action)?.label;
      toast.success(action === "reindex" ? `Reading “${source.name}” again.` : action === "approve" ? `AI can now use “${source.name}”.` : action === "internal" ? (source.internal ? `“${source.name}” may now be quoted to customers.` : `“${source.name}” is now internal only.`) : `“${source.name}” now belongs to ${moved}.`);
      reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };

  const remove = async () => {
    if (!removing) return;
    setBusy(removing.id);
    try {
      await api(`/knowledge/sources/${removing.id}`, { method: "DELETE" });
      toast.success(`Removed “${removing.name}”. AI no longer uses it.`);
      setRemoving(null);
      reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };

  const menu = (source: KnowledgeSource) => source.canManage && (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Actions for ${source.name}`} disabled={busy === source.id}><MoreHorizontal className="size-4" /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => router.push(sourceHref(source.id, workspace))}>Open</DropdownMenuItem>
        {source.status === "needs_review" && <DropdownMenuItem onSelect={() => void act(source, "approve")}>Approve for AI</DropdownMenuItem>}
        <DropdownMenuItem disabled={source.status === "processing"} onSelect={() => void act(source, "reindex")}><RefreshCw className="size-3.5" />Re-index</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void act(source, "internal")}>{source.internal ? "Allow quoting to customers" : "Make internal only"}</DropdownMenuItem>
        {addable.filter((a) => a.id !== source.area).map((a) => <DropdownMenuItem key={a.id} onSelect={() => void act(source, a.id)}>Move to {a.label}</DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-danger" onSelect={() => setRemoving(source)}><Trash2 className="size-3.5" />Remove</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );

  return (
    <div className="mx-auto flex w-full max-w-[1100px] flex-col pb-10">
      <PageHeader
        title={copy.title}
        description={area ? `${copy.description} Company-wide knowledge is used here too.` : copy.description}
        actions={manage && <Button onClick={() => open("file")}><Plus className="size-4" />Add knowledge</Button>}
      />
      <div className="flex flex-col gap-5 px-4 sm:px-6">
        <TestBox workspace={workspace} area={area} asker={copy.asker} examples={copy.examples} aiConfigured={limits?.aiConfigured ?? false} empty={!sources.length} />

        {list.error && <p role="alert" className="text-sm text-danger">Knowledge could not be read: {list.error}</p>}
        {list.loading && !list.data && <p className="text-sm text-muted-foreground">Reading your knowledge…</p>}

        {list.data && !sources.length && (
          <section className="flex flex-col items-center gap-4 border border-dashed border-border px-4 py-12 text-center">
            <BookOpen className="size-6 text-muted-foreground" aria-hidden />
            <div className="flex flex-col gap-1">
              <h2 className="text-sm font-semibold">Teach AI {copy.teach}</h2>
              <p className="max-w-md text-sm text-muted-foreground">{manage ? copy.empty : "Nothing has been added yet. Ask the person who runs this workspace to add it."}</p>
            </div>
            {manage && <div className="flex flex-wrap justify-center gap-2">
              {copy.starters.map((starter) => { const Icon = STARTER_ICONS[starter.tab]; return <Button key={starter.label} variant="secondary" size="sm" onClick={() => open(starter.tab)}><Icon className="size-3.5" />{starter.label}</Button>; })}
            </div>}
          </section>
        )}

        {sources.length > 0 && <section aria-labelledby="knowledge-sources" className="flex flex-col gap-3">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 id="knowledge-sources" className="text-sm font-semibold">Sources <span className="font-normal text-muted-foreground tabular-nums">{sources.length}</span></h2>
              <p className="text-xs text-muted-foreground">
                {limits && `${formatBytes(limits.usedBytes)} of ${formatBytes(limits.maxCompanyBytes)} of files used`}
                {failed > 0 && ` · ${failed} failed`}
                {waiting > 0 && ` · ${waiting} waiting for review`}
                {limits && limits.canManage && <> · <button type="button" className="hover:underline" onClick={() => void setReview(!limits.requireReview)}>{limits.requireReview ? "New sources wait for review (stop waiting)" : "New sources are used at once (review them first)"}</button></>}
                {limits && !limits.canManage && limits.requireReview && " · New sources wait for review"}
                {!manage && " · Read only: the people who run this workspace change its knowledge"}
              </p>
              <SemanticNote />
            </div>
            {sources.length > 5 && <Input aria-label="Filter sources" placeholder="Filter by name" value={filter} onChange={(event) => setFilter(event.target.value)} className="w-full sm:w-60" />}
          </div>

          {/* Desktop and tablet: a table. */}
          <div className="hidden overflow-x-auto border border-border sm:block">
            <table className="w-full text-sm">
              <thead className="bg-surface-2 text-left text-xs text-muted-foreground">
                <tr>
                  <th scope="col" className="px-3 py-2 font-medium">Name</th>
                  <th scope="col" className="px-3 py-2 font-medium">Status</th>
                  <th scope="col" className="px-3 py-2 text-right font-medium" title="AI answers that used it in the last 30 days">Used</th>
                  <th scope="col" className="px-3 py-2 font-medium">Updated</th>
                  {manage && <th scope="col" className="w-10 px-2 py-2"><span className="sr-only">Actions</span></th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-border bg-surface">
                {shown.map((source) => (
                  <tr key={source.id} className="align-top hover:bg-surface-2/60">
                    <td className="max-w-[360px] px-3 py-2.5">
                      <div className="flex items-start gap-2">
                        <KindIcon source={source} className="mt-0.5" />
                        <div className="min-w-0">
                          <Link href={sourceHref(source.id, workspace)} className="block truncate font-medium hover:underline">{source.name}</Link>
                          <Detail source={source} />
                          {showArea && <AreaBadge source={source} />}
                          {source.status === "failed" && source.error && <p className="mt-1 text-xs text-danger">{source.error}</p>}
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-2.5"><div className="flex flex-col items-start gap-1"><StatusBadge source={source} />{source.internal && <InternalBadge />}</div></td>
                    <td className="px-3 py-2.5 text-right tabular-nums text-muted-foreground">{source.usedIn30Days || "–"}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-xs text-muted-foreground"><Updated source={source} /></td>
                    {manage && <td className="px-2 py-1.5">{menu(source)}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Phone: stacked cards. */}
          <ul className="flex flex-col gap-2 sm:hidden">
            {shown.map((source) => (
              <li key={source.id} className="flex flex-col gap-2 border border-border bg-surface p-3">
                <div className="flex items-start justify-between gap-2">
                  <Link href={sourceHref(source.id, workspace)} className="flex min-w-0 items-start gap-2">
                    <KindIcon source={source} className="mt-0.5" />
                    <span className="min-w-0"><span className="block break-words font-medium">{source.name}</span><Detail source={source} /></span>
                  </Link>
                  {menu(source)}
                </div>
                <div className="flex flex-wrap items-center gap-1.5"><StatusBadge source={source} />{source.internal && <InternalBadge />}{showArea && <AreaBadge source={source} />}</div>
                {source.status === "failed" && source.error && <p className="text-xs text-danger">{source.error}</p>}
                <p className="text-xs text-muted-foreground"><Updated source={source} />{source.usedIn30Days > 0 && ` · used in ${source.usedIn30Days} answer${source.usedIn30Days === 1 ? "" : "s"}`}</p>
              </li>
            ))}
          </ul>
          {shown.length === 0 && <p className="text-sm text-muted-foreground">No source matches “{filter}”.</p>}
        </section>}
      </div>

      {limits && manage && <AddSourceDialog open={adding} onOpenChange={setAdding} tab={tab} onTab={setTab} maxFileBytes={limits.maxFileBytes} areas={addable} defaultArea={area && addable.some((a) => a.id === area) ? area : addable[0].id} onAdded={() => reload()} />}

      <Dialog open={!!removing} onOpenChange={(value) => { if (!value) setRemoving(null); }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove “{removing?.name}”?</DialogTitle>
            <DialogDescription>AI stops using it at once, and its file and passages are deleted. This cannot be undone; add it again if you need it.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setRemoving(null)}>Keep it</Button>
            <Button variant="destructive" disabled={busy === removing?.id} onClick={() => void remove()}>{busy === removing?.id ? "Removing…" : "Remove"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
