"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight, ClipboardList, Plus, Pencil, Trash2, Copy, Code, Eye, ToggleLeft, ToggleRight } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { WebForm, WebFormFieldConfig } from "@/lib/api/types";
import { EmptyState } from "@/components/shared/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const FORM_FIELDS = [
  { key: "name", label: "Name", type: "text", required: true, mapTo: "name" },
  { key: "phone", label: "Phone", type: "tel", required: true, mapTo: "phone" },
  { key: "email", label: "Email", type: "email", required: false, mapTo: "email" },
  { key: "company", label: "Company", type: "text", required: false, mapTo: "company" },
  { key: "requirement", label: "Message / Requirement", type: "textarea", required: false, mapTo: "requirement" },
];

function fieldEnabled(config: WebFormFieldConfig[], key: string): boolean {
  return config.some((f) => f.name === key);
}

function configToChecks(config: WebFormFieldConfig[]): Record<string, boolean> {
  const out: Record<string, boolean> = {};
  for (const f of FORM_FIELDS) out[f.key] = fieldEnabled(config, f.key);
  return out;
}

function checksToConfig(checks: Record<string, boolean>): WebFormFieldConfig[] {
  return FORM_FIELDS.filter((f) => checks[f.key]).map((f) => ({
    name: f.key,
    label: f.label,
    type: f.type,
    required: f.required,
    mapTo: f.mapTo,
  }));
}

function EmbedCode({ form }: { form: WebForm }) {
  // Made by Janus with its public address, so the form posts straight to Janus from any site.
  const embed = useApi<{ html: string }>(`/web-forms/${form.id}/embed`);
  if (embed.error) return <p role="alert" className="text-xs text-danger">{embed.error}</p>;
  if (!embed.data) return <p role="status" className="text-xs text-muted-foreground">Making the embed code…</p>;
  const html = embed.data.html;
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted-foreground">
        Paste this HTML where the form should appear on your website. It works even with JavaScript switched off.
        {form.redirectUrl ? ` After sending, visitors go to ${form.redirectUrl}.` : " Set a thank-you page (Redirect URL) to send visitors there after they submit."}
      </p>
      <pre className="border border-border bg-surface-2 p-3 text-xs font-mono overflow-auto max-h-40 whitespace-pre-wrap">{html}</pre>
      <Button
        size="sm"
        variant="secondary"
        onClick={() => { void navigator.clipboard.writeText(html).then(() => toast.success("Embed code copied"), () => toast.error("Select and copy the code manually.")); }}
      >
        <Copy className="size-3.5" /> Copy
      </Button>
    </div>
  );
}

function FormPreview({ form }: { form: WebForm }) {
  return (
    <div className="border border-border bg-surface-2 p-4 space-y-3">
      <h4 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Form Preview</h4>
      <div className="space-y-2.5">
        {form.fieldsConfig.map((f) => (
          <div key={f.name}>
            <label className="block text-xs font-medium mb-1">{f.label} {f.required && <span className="text-danger">*</span>}</label>
            {f.type === "textarea" ? (
              <div className="h-16 border border-border bg-surface px-3 py-2 text-xs text-muted-foreground">Placeholder text...</div>
            ) : (
              <div className="h-8 border border-border bg-surface px-3 py-2 text-xs text-muted-foreground">
                {f.type === "email" ? "user@example.com" : f.type === "tel" ? "+91 98765 43210" : `Enter ${f.label.toLowerCase()}...`}
              </div>
            )}
          </div>
        ))}
        <div className="pt-1">
          <div className="inline-flex h-8 items-center bg-accent/20 px-4 text-xs font-medium text-accent">Submit</div>
        </div>
      </div>
    </div>
  );
}

interface EditState {
  id?: string;
  name: string;
  slug: string;
  checks: Record<string, boolean>;
  redirectUrl: string;
  notifyEmail: string;
}

/**
 * Janus-built web forms (fields, thank-you page, HTML to paste). Made and changed in one place,
 * Business Management → Plugins → Website forms (canWrite there). Anywhere else, pass manageHref:
 * the list is read-only, with a link to that one place.
 */
export function WebFormsSection({ canWrite, manageHref, onChanged }: { canWrite: boolean; manageHref?: string; onChanged?: () => void }) {
  const forms = useApi<WebForm[]>("/web-forms?_=1");
  const reload = () => { forms.reload(); onChanged?.(); };
  const [editing, setEditing] = useState<EditState | null>(null);
  const [embedForm, setEmbedForm] = useState<WebForm | null>(null);
  const [previewForm, setPreviewForm] = useState<WebForm | null>(null);
  const [deleting, setDeleting] = useState<WebForm | null>(null);
  const [busy, setBusy] = useState(false);

  const rows = forms.data ?? [];

  const stats = useMemo(() => {
    const total = rows.length;
    const active = rows.filter((f) => f.active).length;
    const totalSubmissions = rows.reduce((s, f) => s + f.submissionCount, 0);
    return { total, active, totalSubmissions };
  }, [rows]);

  function newForm() {
    setEditing({
      name: "",
      slug: "",
      checks: { name: true, phone: true, email: true, company: false, requirement: true },
      redirectUrl: "",
      notifyEmail: "",
    });
  }

  function editForm(form: WebForm) {
    setEditing({
      id: form.id,
      name: form.name,
      slug: form.slug,
      checks: configToChecks(form.fieldsConfig),
      redirectUrl: form.redirectUrl ?? "",
      notifyEmail: form.notifyEmail ?? "",
    });
  }

  async function save() {
    if (!editing) return;
    if (!editing.name.trim()) { toast.error("Enter a form name"); return; }
    if (!editing.slug.trim()) { toast.error("Enter a URL slug"); return; }
    setBusy(true);
    try {
      const body = {
        name: editing.name.trim(),
        fieldsConfig: checksToConfig(editing.checks),
        redirectUrl: editing.redirectUrl.trim() || null,
        notifyEmail: editing.notifyEmail.trim() || null,
      };
      // A new form starts active (the list's toggle turns it off); its address is set once, here,
      // because the page and embeds already published point at it.
      if (editing.id) {
        await api(`/web-forms/${editing.id}`, { method: "PATCH", body: JSON.stringify(body) });
        toast.success("Form updated");
      } else {
        const slug = editing.slug.trim().toLowerCase().replace(/[^a-z0-9-]/g, "-");
        await api("/web-forms", { method: "POST", body: JSON.stringify({ ...body, slug }) });
        toast.success("Form created");
      }
      setEditing(null);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: string) {
    setBusy(true);
    try {
      await api(`/web-forms/${id}`, { method: "DELETE" });
      toast.success("Form deleted");
      setDeleting(null);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggleActive(form: WebForm) {
    try {
      await api(`/web-forms/${form.id}`, { method: "PATCH", body: JSON.stringify({ active: !form.active }) });
      toast.success(form.active ? "Form deactivated" : "Form activated");
      reload();
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <div className="flex flex-col gap-4">
      {/* Stats + action bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-6 text-xs">
          {rows.length > 0 && (
            <>
              <span><span className="text-lg font-semibold tabular-nums text-accent">{stats.total}</span> <span className="text-muted-foreground">forms</span></span>
              <span><span className="text-lg font-semibold tabular-nums">{stats.active}</span> <span className="text-muted-foreground">active</span></span>
              <span><span className="text-lg font-semibold tabular-nums">{stats.totalSubmissions}</span> <span className="text-muted-foreground">submissions</span></span>
            </>
          )}
        </div>
        {canWrite && (
          <Button size="sm" onClick={newForm}><Plus className="size-3.5" /> New Form</Button>
        )}
        {!canWrite && manageHref && (
          <Button size="sm" variant="secondary" asChild>
            <Link href={manageHref}>Make or change forms in Plugins <ArrowRight className="size-3.5" /></Link>
          </Button>
        )}
      </div>

      {rows.length > 0 && (
        <div className="flex items-center gap-2 bg-accent-muted px-4 py-2.5">
          <ClipboardList className="size-3.5 shrink-0 text-accent" />
          <p className="text-[12px] text-accent">Forms with 3-4 fields convert 2x better than forms with 6+ fields.</p>
        </div>
      )}

      {forms.loading && rows.length === 0 && (
        <p className="text-sm text-muted-foreground">Loading web forms…</p>
      )}

      {rows.length === 0 && !forms.loading ? (
        <EmptyState
          icon={ClipboardList}
          title="No web forms yet"
          description={manageHref && !canWrite ? "Web forms are made in Business Management → Plugins → Website forms. Each one sends its enquiries here as leads." : "Create embeddable lead capture forms for your website"}
          action={canWrite ? <Button size="sm" onClick={newForm}><Plus className="size-3.5 mr-1" /> Create Form</Button> : undefined}
        />
      ) : rows.length > 0 ? (
        <div className="overflow-x-auto border border-border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Slug</TableHead>
                <TableHead>Fields</TableHead>
                <TableHead className="text-right">Submissions</TableHead>
                <TableHead>Status</TableHead>
                {canWrite && <TableHead className="w-36">Actions</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((f) => (
                <TableRow key={f.id}>
                  <TableCell className="font-medium">{f.name}</TableCell>
                  <TableCell className="font-mono text-xs text-muted-foreground">/{f.slug}</TableCell>
                  <TableCell>
                    <span className="text-xs text-muted-foreground">{f.fieldsConfig.length} field{f.fieldsConfig.length !== 1 ? "s" : ""}</span>
                  </TableCell>
                  <TableCell className="text-right">
                    <Badge variant={f.submissionCount > 0 ? "accent" : "neutral"}>{f.submissionCount}</Badge>
                  </TableCell>
                  <TableCell>
                    <Badge variant={f.active ? "success" : "neutral"}>{f.active ? "Active" : "Inactive"}</Badge>
                  </TableCell>
                  {canWrite && (
                    <TableCell>
                      <div className="flex gap-1">
                        <Button variant="ghost" size="sm" className="size-7 p-0" onClick={() => setPreviewForm(f)} title="Preview">
                          <Eye className="size-3.5" />
                        </Button>
                        <Button variant="ghost" size="sm" className="size-7 p-0" onClick={() => setEmbedForm(f)} title="Embed code">
                          <Code className="size-3.5" />
                        </Button>
                        <Button variant="ghost" size="sm" className="size-7 p-0" onClick={() => toggleActive(f)} title={f.active ? "Deactivate" : "Activate"}>
                          {f.active ? <ToggleRight className="size-3.5 text-success" /> : <ToggleLeft className="size-3.5" />}
                        </Button>
                        <Button variant="ghost" size="sm" className="size-7 p-0" onClick={() => editForm(f)} title="Edit">
                          <Pencil className="size-3.5" />
                        </Button>
                        <Button variant="ghost" size="sm" className="size-7 p-0" onClick={() => setDeleting(f)} title="Delete">
                          <Trash2 className="size-3.5 text-danger" />
                        </Button>
                      </div>
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : null}

      {/* Create / Edit dialog */}
      <Dialog open={editing !== null} onOpenChange={(v) => { if (!v) setEditing(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{editing?.id ? "Edit Form" : "New Web Form"}</DialogTitle>
          </DialogHeader>
          {editing && (
            <div className="space-y-3">
              <div><Label>Form Name *</Label><Input value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} /></div>
              <div>
                <Label>URL Slug *</Label>
                <Input value={editing.slug} disabled={Boolean(editing.id)} onChange={(e) => setEditing({ ...editing, slug: e.target.value })} placeholder="e.g. contact-us" />
                {editing.id && <p className="mt-1 text-xs text-muted-foreground">The form&apos;s address stays the same once made, so links and embeds keep working.</p>}
              </div>
              <div>
                <Label className="mb-2 block">Form Fields</Label>
                <div className="space-y-1.5">
                  {FORM_FIELDS.map((f) => (
                    <label key={f.key} className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={editing.checks[f.key] ?? false}
                        onChange={(e) => setEditing({ ...editing, checks: { ...editing.checks, [f.key]: e.target.checked } })}
                        className="rounded"
                      />
                      {f.label}
                      <span className="text-[10px] text-muted-foreground">({f.type})</span>
                    </label>
                  ))}
                </div>
              </div>
              <div>
                <Label>Redirect URL (after submit)</Label>
                <Input value={editing.redirectUrl} onChange={(e) => setEditing({ ...editing, redirectUrl: e.target.value })} placeholder="https://yoursite.com/thank-you" />
              </div>
              <div>
                <Label>Notification Email</Label>
                <Input type="email" value={editing.notifyEmail} onChange={(e) => setEditing({ ...editing, notifyEmail: e.target.value })} placeholder="sales@yourcompany.com" />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditing(null)}>Cancel</Button>
            <Button onClick={save} disabled={busy}>{busy ? "Saving..." : "Save"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Embed code dialog */}
      <Dialog open={embedForm !== null} onOpenChange={(v) => { if (!v) setEmbedForm(null); }}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Embed Code: {embedForm?.name}</DialogTitle>
          </DialogHeader>
          {embedForm && <EmbedCode form={embedForm} />}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEmbedForm(null)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Preview dialog */}
      <Dialog open={previewForm !== null} onOpenChange={(v) => { if (!v) setPreviewForm(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Preview: {previewForm?.name}</DialogTitle>
          </DialogHeader>
          {previewForm && <FormPreview form={previewForm} />}
          <DialogFooter>
            <Button variant="outline" onClick={() => setPreviewForm(null)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete dialog */}
      <Dialog open={deleting !== null} onOpenChange={(v) => { if (!v) setDeleting(null); }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="text-danger">Delete form</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            Delete <strong>&quot;{deleting?.name}&quot;</strong>? This will deactivate the form and stop capturing submissions.
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="destructive" disabled={busy} onClick={() => deleting && remove(deleting.id)}>
              {busy ? "Deleting…" : "Delete"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
