"use client";

import * as React from "react";
import { toast } from "sonner";
import {
  ChevronDown, ExternalLink, Eye, File, FileArchive, FileSpreadsheet, FileText, Image,
  Link2, Paperclip, Plus, Trash2, Upload,
} from "lucide-react";
import { api, message } from "@/lib/api/client";
import type { CrmAttachment } from "@/lib/api/types";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn, formatRelativeTime } from "@/lib/utils";
import { DOCUMENT_KINDS } from "@/lib/stores/record-documents-store";

/** The record a document hangs off; a customer's documents are filed as "contact". */
export type CrmDocumentEntity = "lead" | "deal" | "contact";

const MAX_BYTES = 5 * 1024 * 1024;
const fileUrl = (id: string) => `/api/backend/attachments/${id}/file`;

function fileIcon(contentType: string) {
  if (contentType.startsWith("image/")) return Image;
  if (contentType.includes("pdf")) return FileText;
  if (contentType.includes("zip") || contentType.includes("archive")) return FileArchive;
  if (contentType.includes("sheet") || contentType.includes("csv") || contentType.includes("excel")) return FileSpreadsheet;
  return File;
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function Preview({ file }: { file: CrmAttachment }) {
  const url = fileUrl(file.id);
  // A drawing (SVG) can carry a script, so the server sends it as a download: show it as text.
  if (file.contentType.startsWith("image/") && file.contentType !== "image/svg+xml") {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={url} alt={file.filename} className="max-h-80 object-contain" />;
  }
  if (file.contentType === "application/pdf") {
    return <iframe src={url} title={file.filename} className="h-96 w-full border border-border bg-white" />;
  }
  return <TextPreview url={url} />;
}

function TextPreview({ url }: { url: string }) {
  const [text, setText] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState<string | null>(null);
  React.useEffect(() => {
    fetch(url, { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`${r.status} ${r.statusText}`))))
      .then(setText)
      .catch((e: Error) => setFailed(e.message || "Unknown error"));
  }, [url]);
  if (failed) return <p className="text-xs text-muted-foreground">Could not load the preview: {failed}</p>;
  if (text === null) return <p className="text-xs text-muted-foreground">Loading…</p>;
  return <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words bg-surface p-3 text-xs leading-relaxed">{text}</pre>;
}

/**
 * Files and links on a lead, deal or customer, kept on the server with the record: whoever may see
 * the record sees them, and only they. A link is a document kept elsewhere (Drive, OneDrive, a
 * portal); a file is uploaded here (5 MB at most).
 */
export function CrmDocuments({ entity, id }: { entity: CrmDocumentEntity; id: string }) {
  const session = useSession();
  const writable = can(session, "leads:write");
  const docs = useApi<CrmAttachment[]>(`/attachments/${entity}/${encodeURIComponent(id)}`);
  const [adding, setAdding] = React.useState(false);
  const [mode, setMode] = React.useState<"upload" | "link">("upload");
  const [title, setTitle] = React.useState("");
  const [category, setCategory] = React.useState<string>("Proposal");
  const [url, setUrl] = React.useState("");
  const [note, setNote] = React.useState("");
  const [file, setFile] = React.useState<globalThis.File | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [viewing, setViewing] = React.useState<string | null>(null);
  const fileRef = React.useRef<HTMLInputElement>(null);
  const list = docs.data ?? [];

  function reset() {
    setTitle(""); setUrl(""); setNote(""); setFile(null);
    if (fileRef.current) fileRef.current.value = "";
  }

  function pick(e: React.ChangeEvent<HTMLInputElement>) {
    const chosen = e.target.files?.[0];
    if (!chosen) return;
    if (chosen.size > MAX_BYTES) {
      toast.error("The file must be 5 MB or smaller.");
      if (fileRef.current) fileRef.current.value = "";
      return;
    }
    setFile(chosen);
  }

  async function save() {
    setSaving(true);
    try {
      if (mode === "upload") {
        if (!file) return void toast.error("Choose a file to upload.");
        const form = new FormData();
        form.append("file", file);
        await api<CrmAttachment>(`/attachments/${entity}/${encodeURIComponent(id)}`, { method: "POST", body: form });
        toast.success(`Uploaded ${file.name}`);
      } else {
        if (title.trim().length < 3) return void toast.error("Enter the document name (at least 3 characters).");
        if (!/^https?:\/\/\S+$/.test(url.trim())) return void toast.error("Enter a link starting with https://");
        await api<CrmAttachment>(`/attachments/${entity}/${encodeURIComponent(id)}/links`, {
          method: "POST",
          body: JSON.stringify({ title: title.trim(), url: url.trim(), note: note.trim(), category }),
        });
        toast.success(`Saved the link to ${title.trim()}`);
      }
      reset();
      setAdding(false);
      docs.reload();
    } catch (err) {
      toast.error(message(err));
    } finally {
      setSaving(false);
    }
  }

  async function remove(doc: CrmAttachment) {
    try {
      await api(`/attachments/${doc.id}`, { method: "DELETE" });
      toast.success(`Removed ${doc.filename}`);
      docs.reload();
    } catch (err) {
      toast.error(message(err));
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Paperclip className="size-4 text-accent" />
          <h3 className="text-sm font-semibold">Documents</h3>
          {list.length > 0 && <span className="bg-surface-2 px-2 py-0.5 text-[10px] font-medium text-muted-foreground">{list.length}</span>}
        </div>
        {writable && (
          <Button variant="secondary" size="sm" className="gap-1.5" onClick={() => { setAdding(!adding); if (adding) reset(); }}>
            <Plus className="size-3" /> Add document
          </Button>
        )}
      </div>

      {adding && (
        <div className="space-y-3 border border-accent/30 bg-surface p-4">
          <div className="flex gap-1 bg-surface-2 p-0.5">
            {([["upload", Upload, "Upload file"], ["link", Link2, "Paste link"]] as const).map(([value, Icon, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => setMode(value)}
                className={cn(
                  "inline-flex flex-1 items-center justify-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors",
                  mode === value ? "bg-surface text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                )}
              >
                <Icon className="size-3" /> {label}
              </button>
            ))}
          </div>

          {mode === "upload" ? (
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className="block w-full border-2 border-dashed border-border bg-surface-2/40 py-6 text-center transition-colors hover:border-accent/40 hover:bg-surface-2/70"
            >
              {file ? (
                <span className="flex items-center justify-center gap-2 text-sm">
                  <File className="size-4 text-accent" />
                  <span className="font-medium">{file.name}</span>
                  <span className="text-muted-foreground">({formatSize(file.size)})</span>
                </span>
              ) : (
                <>
                  <Upload className="mx-auto size-6 text-muted-foreground/50" />
                  <span className="mt-1.5 block text-xs text-muted-foreground">Choose a file (5 MB at most)</span>
                  <span className="mt-0.5 block text-[10px] text-muted-foreground/60">PDF, Word, Excel, images, ZIP, PowerPoint</span>
                </>
              )}
              <input
                ref={fileRef}
                type="file"
                className="hidden"
                onChange={pick}
                accept=".pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.png,.jpg,.jpeg,.gif,.zip,.pptx"
              />
            </button>
          ) : (
            <>
              <Input aria-label="Link" placeholder="https://drive.google.com/…" value={url} onChange={(e) => setUrl(e.target.value)} className="text-sm" autoFocus />
              <div className="grid gap-3 sm:grid-cols-2">
                <Input aria-label="Document name" placeholder="Document name" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={255} className="text-sm" />
                <div className="relative">
                  <select
                    aria-label="What it is"
                    value={category}
                    onChange={(e) => setCategory(e.target.value)}
                    className="h-9 w-full appearance-none border border-input bg-surface px-3 pr-8 text-sm"
                  >
                    {DOCUMENT_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
                  </select>
                  <ChevronDown className="pointer-events-none absolute right-2.5 top-2.5 size-4 text-muted-foreground" />
                </div>
              </div>
              <Textarea
                aria-label="Note"
                placeholder="Note (optional): version, expiry, key terms…"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                maxLength={2000}
                className="min-h-[50px] text-xs"
              />
            </>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => { setAdding(false); reset(); }}>Cancel</Button>
            <Button size="sm" onClick={() => void save()} disabled={saving || (mode === "upload" ? !file : title.trim().length < 3 || !url.trim())}>
              {saving ? "Saving…" : mode === "upload" ? "Upload" : "Save link"}
            </Button>
          </div>
        </div>
      )}

      {docs.error && <p role="alert" className="text-xs text-danger">Could not load the documents: {docs.error}</p>}
      {!docs.data && !docs.error && <p className="text-xs text-muted-foreground">Loading documents…</p>}
      {docs.data && list.length === 0 && !adding && (
        <div className="border border-border bg-surface py-10 text-center">
          <FileText className="mx-auto size-8 text-muted-foreground/40" />
          <p className="mt-3 text-sm font-medium text-muted-foreground">No documents yet</p>
          <p className="mt-1 text-xs text-muted-foreground">
            {writable ? "Upload files or paste links to proposals, contracts, purchase orders and more." : "Files and links added to this record appear here."}
          </p>
        </div>
      )}

      {list.length > 0 && (
        <div className="space-y-2">
          {list.map((doc) => {
            const isLink = doc.kind === "link";
            const Icon = isLink ? Link2 : fileIcon(doc.contentType);
            const open = viewing === doc.id;
            return (
              <div key={doc.id} className="border border-border bg-surface">
                <div className="group flex items-start gap-3 px-4 py-3 hover:bg-surface-2/50">
                  <div className="flex size-9 shrink-0 items-center justify-center bg-accent/10 text-accent">
                    <Icon className="size-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        {isLink && doc.url ? (
                          <a href={doc.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 break-all text-sm font-semibold hover:underline">
                            {doc.filename} <ExternalLink className="size-3 shrink-0 text-muted-foreground" />
                          </a>
                        ) : (
                          <p className="truncate text-sm font-semibold">{doc.filename}</p>
                        )}
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[10px] text-muted-foreground">
                          <span className="border border-border bg-surface-2 px-1.5 py-0.5 font-medium">
                            {isLink ? doc.category || "Link" : "Uploaded file"}
                          </span>
                          {!isLink && <span>{formatSize(doc.sizeBytes)}</span>}
                          {doc.uploadedByName && <span>by {doc.uploadedByName}</span>}
                          <span>{formatRelativeTime(doc.createdAt)}</span>
                        </div>
                        {doc.note && <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{doc.note}</p>}
                      </div>
                      <div className="flex shrink-0 gap-0.5">
                        {!isLink && (
                          <>
                            <button
                              type="button"
                              onClick={() => setViewing(open ? null : doc.id)}
                              className={cn("p-1 transition-colors", open ? "bg-accent/10 text-accent" : "text-muted-foreground hover:bg-accent/10 hover:text-accent")}
                              aria-label={open ? `Close ${doc.filename}` : `View ${doc.filename}`}
                            >
                              <Eye className="size-3.5" />
                            </button>
                            <a href={fileUrl(doc.id)} target="_blank" rel="noopener noreferrer" className="p-1 text-muted-foreground hover:bg-accent/10 hover:text-accent" aria-label={`Open ${doc.filename} in a new tab`}>
                              <ExternalLink className="size-3.5" />
                            </a>
                          </>
                        )}
                        {writable && (
                          <button
                            type="button"
                            onClick={() => void remove(doc)}
                            className="p-1 text-muted-foreground transition-all hover:bg-danger/10 hover:text-danger sm:opacity-0 sm:group-hover:opacity-100"
                            aria-label={`Remove ${doc.filename}`}
                          >
                            <Trash2 className="size-3.5" />
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
                {open && (
                  <div className="border-t border-border bg-surface-2/30 p-3">
                    <Preview file={doc} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
