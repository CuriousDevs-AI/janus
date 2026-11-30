"use client";

import * as React from "react";
import { FileUp, Globe, ScrollText, Type, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { api, message } from "@/lib/api/client";
import type { KnowledgeArea, KnowledgeAreaOption, KnowledgeSource } from "@/lib/api/knowledge-types";
import { formatBytes } from "@/components/knowledge/knowledge-ui";
import { formatNumber } from "@/lib/format";

export type AddTab = "file" | "url" | "text" | "fact";
const ACCEPT = ".pdf,.docx,.xlsx,.csv,.txt,.md";
const SENSITIVE = /\b(bank|upi|ifsc|account no|margin|salary|password)\b/i;

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  tab: AddTab;
  onTab: (tab: AddTab) => void;
  maxFileBytes: number;
  /** Workspaces the person may add to; the source goes to one of them. */
  areas: KnowledgeAreaOption[];
  defaultArea: KnowledgeArea;
  onAdded: (source: KnowledgeSource) => void;
};

/** Adding knowledge: upload a file, a web page, pasted text, or one fact / question and answer.
 * The form lives inside the dialog's content, so closing the dialog clears it. */
export function AddSourceDialog(props: Props) {
  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent className="max-w-xl max-sm:inset-0 max-sm:h-dvh max-sm:max-w-none max-sm:translate-x-0 max-sm:translate-y-0 max-sm:overflow-y-auto max-sm:border-0">
        <AddSourceForm {...props} />
      </DialogContent>
    </Dialog>
  );
}

function AddSourceForm({ onOpenChange, tab, onTab, maxFileBytes, areas, defaultArea, onAdded }: Props) {
  const [area, setArea] = React.useState<KnowledgeArea>(defaultArea);
  const [file, setFile] = React.useState<File | null>(null);
  const [dragging, setDragging] = React.useState(false);
  const [name, setName] = React.useState("");
  const [url, setUrl] = React.useState("");
  const [body, setBody] = React.useState("");
  const [question, setQuestion] = React.useState("");
  const [answer, setAnswer] = React.useState("");
  const [internal, setInternal] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const picker = React.useRef<HTMLInputElement>(null);

  // Bank details, UPI ids and margins are for the team, not customers: suggest internal-only.
  const title = tab === "file" ? name || file?.name || "" : tab === "fact" ? `${question} ${answer}` : name;
  const looksSensitive = SENSITIVE.test(title) || (tab === "text" && SENSITIVE.test(body.slice(0, 2000)));

  const choose = (chosen: File | undefined | null) => {
    setProblem(null);
    if (!chosen) return;
    const extension = chosen.name.split(".").pop()?.toLowerCase() ?? "";
    if (!["pdf", "docx", "xlsx", "csv", "txt", "md"].includes(extension)) {
      setProblem(extension === "xls" || extension === "doc" ? `Save the .${extension} file as ${extension === "xls" ? ".xlsx or CSV" : ".docx or PDF"} first.` : "Choose a PDF, Word (.docx), Excel (.xlsx), CSV or text file.");
      return;
    }
    if (chosen.size > maxFileBytes) { setProblem(`This file is ${formatBytes(chosen.size)}; the most is ${formatBytes(maxFileBytes)}.`); return; }
    setFile(chosen);
  };

  const ready = tab === "file" ? !!file : tab === "url" ? url.trim().length > 3 : tab === "text" ? name.trim().length > 0 && body.trim().length > 1 : answer.trim().length > 1;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!ready || saving) return;
    setSaving(true); setProblem(null);
    try {
      let source: KnowledgeSource;
      if (tab === "file" && file) {
        const form = new FormData();
        form.append("file", file);
        form.append("name", name.trim());
        form.append("internal", String(internal));
        form.append("area", area);
        source = await api<KnowledgeSource>("/knowledge/sources/file", { method: "POST", body: form });
      } else if (tab === "url") {
        source = await api<KnowledgeSource>("/knowledge/sources/url", { method: "POST", body: JSON.stringify({ url: url.trim(), name: name.trim(), internal, area }) });
      } else if (tab === "text") {
        source = await api<KnowledgeSource>("/knowledge/sources/text", { method: "POST", body: JSON.stringify({ name: name.trim(), body, internal, area }) });
      } else {
        source = await api<KnowledgeSource>("/knowledge/sources/fact", { method: "POST", body: JSON.stringify({ question: question.trim(), answer: answer.trim(), internal, area }) });
      }
      toast.success(source.status === "processing" ? `Reading “${source.name}”. It is ready in a few seconds.` : source.status === "needs_review" ? `“${source.name}” waits for review before AI uses it.` : `AI can now use “${source.name}”.`);
      onAdded(source);
      onOpenChange(false);
    } catch (error) {
      setProblem(message(error));
    } finally {
      setSaving(false);
    }
  };

  return (
      <>
        <DialogHeader>
          <DialogTitle>Add knowledge</DialogTitle>
          <DialogDescription>What AI may use to answer: your price list, policies, FAQ or website. It quotes from these and shows which ones it used.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Tabs value={tab} onValueChange={(value) => { onTab(value as AddTab); setProblem(null); }}>
            <TabsList aria-label="Kind of knowledge" className="w-full justify-start">
              <TabsTrigger value="file"><FileUp className="mr-1.5 size-3.5" aria-hidden />File</TabsTrigger>
              <TabsTrigger value="url"><Globe className="mr-1.5 size-3.5" aria-hidden />Web page</TabsTrigger>
              <TabsTrigger value="text"><ScrollText className="mr-1.5 size-3.5" aria-hidden />Text</TabsTrigger>
              <TabsTrigger value="fact"><Type className="mr-1.5 size-3.5" aria-hidden />Fact</TabsTrigger>
            </TabsList>

            <TabsContent value="file" className="mt-3 flex flex-col gap-3">
              <div
                role="button"
                tabIndex={0}
                onClick={() => picker.current?.click()}
                onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); picker.current?.click(); } }}
                onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(event) => { event.preventDefault(); setDragging(false); choose(event.dataTransfer.files?.[0]); }}
                className={`flex cursor-pointer flex-col items-center gap-1 border border-dashed px-4 py-6 text-center text-sm ${dragging ? "border-accent bg-accent-muted" : "border-border bg-surface-2 hover:border-border-strong"}`}
              >
                <FileUp className="size-5 text-muted-foreground" aria-hidden />
                {file
                  ? <span className="flex items-center gap-2 font-medium">{file.name} <span className="text-xs font-normal text-muted-foreground">{formatBytes(file.size)}</span><button type="button" aria-label="Remove file" onClick={(event) => { event.stopPropagation(); setFile(null); }}><X className="size-3.5" /></button></span>
                  : <><span className="font-medium">Drop a file here, or choose one</span><span className="text-xs text-muted-foreground">PDF, Word (.docx), Excel (.xlsx), CSV or text · up to {formatBytes(maxFileBytes)}</span></>}
                <input ref={picker} type="file" accept={ACCEPT} className="hidden" onChange={(event) => { choose(event.target.files?.[0]); event.target.value = ""; }} />
              </div>
              <p className="text-xs text-muted-foreground">Excel and CSV are read row by row with their column names, so a price is always read with its item. Scanned PDFs (pictures of pages) have no text to read.</p>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-file-name">Name <span className="font-normal text-muted-foreground">(optional)</span></Label>
                <Input id="knowledge-file-name" placeholder={file ? file.name.replace(/\.[^.]+$/, "") : "Price list 2026"} value={name} maxLength={200} onChange={(event) => setName(event.target.value)} />
              </div>
            </TabsContent>

            <TabsContent value="url" className="mt-3 flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-url">Web page address</Label>
                <Input id="knowledge-url" inputMode="url" placeholder="https://yourshop.in/faq" value={url} maxLength={1000} onChange={(event) => setUrl(event.target.value)} />
                <p className="text-xs text-muted-foreground">One public page (not a login page). Janus reads its text, without menus and footers. Re-index it after the page changes.</p>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-url-name">Name <span className="font-normal text-muted-foreground">(optional; the page title otherwise)</span></Label>
                <Input id="knowledge-url-name" value={name} maxLength={200} onChange={(event) => setName(event.target.value)} />
              </div>
            </TabsContent>

            <TabsContent value="text" className="mt-3 flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-text-name">Title</Label>
                <Input id="knowledge-text-name" placeholder="Refund and return policy" value={name} maxLength={200} onChange={(event) => setName(event.target.value)} />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-text-body">Text</Label>
                <Textarea id="knowledge-text-body" rows={8} placeholder="Paste your policy, FAQ or notes. Hindi and Hinglish are fine." value={body} maxLength={100000} onChange={(event) => setBody(event.target.value)} />
                <p className="text-right text-[11px] text-muted-foreground tabular-nums">{formatNumber(body.length)} / {formatNumber(100000)}</p>
              </div>
            </TabsContent>

            <TabsContent value="fact" className="mt-3 flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-question">Question <span className="font-normal text-muted-foreground">(optional)</span></Label>
                <Input id="knowledge-question" placeholder="Do you deliver on Sundays?" value={question} maxLength={300} onChange={(event) => setQuestion(event.target.value)} />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="knowledge-answer">{question.trim() ? "Answer" : "Fact"}</Label>
                <Textarea id="knowledge-answer" rows={3} placeholder={question.trim() ? "No, we deliver Monday to Saturday, 10 am to 7 pm." : "Minimum order for free delivery in Pune is ₹2,000."} value={answer} maxLength={2000} onChange={(event) => setAnswer(event.target.value)} />
              </div>
            </TabsContent>
          </Tabs>

          {areas.length > 1 && <div className="flex flex-col gap-1.5">
            <Label htmlFor="knowledge-area">Used by</Label>
            <select id="knowledge-area" className="h-9 border border-input bg-surface-2 px-2.5 text-sm" value={area} onChange={(event) => setArea(event.target.value as KnowledgeArea)}>
              {areas.map((option) => <option key={option.id} value={option.id}>{option.id === "company" ? "Every workspace (whole company)" : option.id === "hr-private" ? "HR team only (never employees)" : option.id === "hr-people" ? "HR & People (every employee)" : `${option.label} only`}</option>)}
            </select>
            <p className="text-xs text-muted-foreground">AI in that workspace answers from it, and only people who can open the workspace can read it.</p>
          </div>}

          <label className="flex items-start gap-2 text-sm">
            <Checkbox checked={internal} onCheckedChange={(value) => setInternal(value === true)} className="mt-0.5" />
            <span><span className="font-medium">Internal only</span> <span className="text-muted-foreground">— never quoted to customers in chat suggestions; still used for the team (Janus Intelligence, this page).</span>{looksSensitive && !internal && <span className="mt-1 block text-xs text-warning">This looks like bank, UPI or margin details. Consider internal only.</span>}</span>
          </label>

          {problem && <p role="alert" className="border border-danger/30 bg-danger-muted px-3 py-2 text-sm text-danger">{problem}</p>}
          <DialogFooter className="max-sm:flex-col-reverse max-sm:items-stretch">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={!ready || saving}>{saving ? "Adding…" : tab === "file" ? "Upload" : tab === "url" ? "Add page" : tab === "text" ? "Add text" : "Add fact"}</Button>
          </DialogFooter>
        </form>
      </>
  );
}
