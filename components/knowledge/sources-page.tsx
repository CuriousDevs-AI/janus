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
import type { KnowledgeSource, KnowledgeSources } from "@/lib/api/knowledge-types";
import { formatRelativeTime } from "@/lib/utils";
import { AddSourceDialog, type AddTab } from "@/components/knowledge/add-source-dialog";
import { InternalBadge, KindIcon, StatusBadge, formatBytes, kindLabel, sourceHref } from "@/components/knowledge/knowledge-ui";
import { TestBox } from "@/components/knowledge/test-box";

const STARTERS: { tab: AddTab; label: string; icon: typeof FileText }[] = [
  { tab: "file", label: "Price list (Excel)", icon: FileSpreadsheet },
  { tab: "file", label: "Catalogue (PDF)", icon: FileText },
  { tab: "text", label: "FAQ or policy (text)", icon: ScrollText },
  { tab: "url", label: "Website page", icon: Globe },
];

function Updated({ source }: { source: KnowledgeSource }) {
  const by = source.updatedBy?.name ?? source.createdBy?.name;
  return <span title={new Date(source.updatedAt).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}>{formatRelativeTime(source.updatedAt)}{by ? ` by ${by}` : ""}</span>;
}

function Detail({ source }: { source: KnowledgeSource }) {
  const parts = [kindLabel(source)];
  if (source.filename && source.filename !== source.name) parts.push(source.filename);
  if (source.sizeBytes) parts.push(formatBytes(source.sizeBytes));
  if (source.url) parts.push(source.url.replace(/^https?:\/\//, ""));
  return <span className="block truncate text-xs text-muted-foreground">{parts.join(" · ")}</span>;
}

/** The company's knowledge: every source AI may answer from, its state, and a test box. */
export function SourcesPage() {
  const router = useRouter();
  const params = useSearchParams();
  const workspace = params.get("workspace");
  const list = useApi<KnowledgeSources>("/knowledge/sources");
  const [adding, setAdding] = React.useState(false);
  const [tab, setTab] = React.useState<AddTab>("file");
  const [filter, setFilter] = React.useState("");
  const [removing, setRemoving] = React.useState<KnowledgeSource | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);

  const sources = React.useMemo(() => list.data?.sources ?? [], [list.data]);
  const limits = list.data?.limits;
  const manage = limits?.canManage ?? false;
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

  const act = async (source: KnowledgeSource, action: "reindex" | "internal" | "approve") => {
    setBusy(source.id);
    try {
      if (action === "reindex") await api(`/knowledge/sources/${source.id}/reindex`, { method: "POST" });
      else if (action === "approve") await api(`/knowledge/sources/${source.id}/approve`, { method: "POST" });
      else await api(`/knowledge/sources/${source.id}`, { method: "PATCH", body: JSON.stringify({ internal: !source.internal }) });
      toast.success(action === "reindex" ? `Reading “${source.name}” again.` : action === "approve" ? `AI can now use “${source.name}”.` : source.internal ? `“${source.name}” may now be quoted to customers.` : `“${source.name}” is now internal only.`);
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

  const menu = (source: KnowledgeSource) => manage && (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Actions for ${source.name}`} disabled={busy === source.id}><MoreHorizontal className="size-4" /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => router.push(sourceHref(source.id, workspace))}>Open</DropdownMenuItem>
        {source.status === "needs_review" && <DropdownMenuItem onSelect={() => void act(source, "approve")}>Approve for AI</DropdownMenuItem>}
        <DropdownMenuItem disabled={source.status === "processing"} onSelect={() => void act(source, "reindex")}><RefreshCw className="size-3.5" />Re-index</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void act(source, "internal")}>{source.internal ? "Allow quoting to customers" : "Make internal only"}</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-danger" onSelect={() => setRemoving(source)}><Trash2 className="size-3.5" />Remove</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );

  return (
    <div className="mx-auto flex w-full max-w-[1100px] flex-col pb-10">
      <PageHeader
        title="Knowledge"
        description="Your price lists, policies, FAQs and website pages. Chat suggestions and Janus Intelligence answer from these and show which ones they used; nothing is sent to a customer without you."
        actions={manage && <Button onClick={() => open("file")}><Plus className="size-4" />Add knowledge</Button>}
      />
      <div className="flex flex-col gap-5 px-4 sm:px-6">
        <TestBox workspace={workspace} aiConfigured={limits?.aiConfigured ?? false} empty={!sources.length} />

        {list.error && <p role="alert" className="text-sm text-danger">Knowledge could not be read: {list.error}</p>}
        {list.loading && !list.data && <p className="text-sm text-muted-foreground">Reading your knowledge…</p>}

        {list.data && !sources.length && (
          <section className="flex flex-col items-center gap-4 border border-dashed border-border px-4 py-12 text-center">
            <BookOpen className="size-6 text-muted-foreground" aria-hidden />
            <div className="flex flex-col gap-1">
              <h2 className="text-sm font-semibold">Teach AI about your business</h2>
              <p className="max-w-md text-sm text-muted-foreground">{manage ? "Add your price list, catalogue, FAQ or website once. Chat suggestions then quote your real prices and policies instead of saying “let me check”." : "Nothing has been added yet. Ask your admin to add the price list, FAQ and policies."}</p>
            </div>
            {manage && <div className="flex flex-wrap justify-center gap-2">
              {STARTERS.map((starter) => <Button key={starter.label} variant="secondary" size="sm" onClick={() => open(starter.tab)}><starter.icon className="size-3.5" />{starter.label}</Button>)}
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
                {limits?.requireReview && <> · New sources wait for review (<Link href="/settings?tab=knowledge" className="hover:underline">change</Link>)</>}
                {!manage && " · Read only: ask an admin to change knowledge"}
              </p>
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
                <div className="flex flex-wrap items-center gap-1.5"><StatusBadge source={source} />{source.internal && <InternalBadge />}</div>
                {source.status === "failed" && source.error && <p className="text-xs text-danger">{source.error}</p>}
                <p className="text-xs text-muted-foreground"><Updated source={source} />{source.usedIn30Days > 0 && ` · used in ${source.usedIn30Days} answer${source.usedIn30Days === 1 ? "" : "s"}`}</p>
              </li>
            ))}
          </ul>
          {shown.length === 0 && <p className="text-sm text-muted-foreground">No source matches “{filter}”.</p>}
        </section>}
      </div>

      {limits && <AddSourceDialog open={adding} onOpenChange={setAdding} tab={tab} onTab={setTab} maxFileBytes={limits.maxFileBytes} onAdded={() => reload()} />}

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
