"use client";
/**
 * Google Sheets, Google Forms and Typeform in Business Management → Plugins: sign in, pick the
 * sheet (Google Picker) or forms, match columns or questions to lead fields.
 * Backend: backend/janus_api/plugins/providers/.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { Plugin, PluginConnection } from "@/lib/api/plugins-types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatDateTime } from "@/lib/utils";

export const FAMILY = new Set(["google_sheets", "google_forms", "typeform"]);
const GOOGLE = new Set(["google_sheets", "google_forms"]);

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";

const TARGET_LABEL: Record<string, string> = {
  name: "Name",
  first_name: "First name",
  last_name: "Last name",
  phone: "Phone",
  email: "Email",
  company: "Company",
  city: "City",
  product: "Product",
  requirement: "Requirement / message",
  campaign: "Campaign",
  owner_email: "Owner's email (assigns the lead)",
};

interface GoogleDetail {
  connectionId: string;
  plugin: string;
  accountEmail: string | null;
  signedIn: boolean;
  setup: "pick_sheet" | "ready";
  spreadsheetId: string | null;
  spreadsheetTitle: string | null;
  sheetId: number | null;
  tab: string | null;
  headerRow: number | null;
  columns: { header: string; target: string }[];
  start: "new" | "existing" | null;
  lastPollAt: string | null;
  lastPollRows: number | null;
  nextRunAt: string | null;
  attention: string | null;
  targets: string[];
}

interface Tab { sheetId: number; title: string; rows: number }
interface Preview { tab: string; sheetId: number; headerRow: number; headers: string[]; sample: string[][]; suggested: { header: string; target: string | null }[]; targets: string[] }

interface TypeformDetail {
  connectionId: string;
  region: "us" | "eu";
  signedIn: boolean;
  forms: { id: string; title: string; columns: { ref: string; title: string; target: string }[] }[];
  backfilled: Record<string, number>;
  attention: string | null;
  targets: string[];
}
interface TypeformForm { id: string; title: string; selected: boolean }
interface TypeformField { ref: string; title: string; type: string; target: string | null }

async function signIn(path: string, body: Record<string, unknown>) {
  const { authorizeUrl } = await api<{ authorizeUrl: string }>(path, { method: "POST", body: JSON.stringify(body) });
  window.location.assign(authorizeUrl);
}

/** "Sign in with Google / Typeform" for a new account. */
export function FamilyConnect({ plugin, crms }: { plugin: Plugin; crms: CrmWorkspace[] }) {
  const google = GOOGLE.has(plugin.key);
  const [label, setLabel] = useState("");
  const [crmId, setCrmId] = useState(() => crms.find((c) => c.isDefault)?.id ?? crms[0]?.id ?? "");
  const [eu, setEu] = useState(false);
  const [busy, setBusy] = useState(false);
  async function start(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await signIn(google ? "/plugins/google/start" : "/plugins/typeform/start", {
        ...(google ? { plugin: plugin.key } : { region: eu ? "eu" : "us" }),
        label: label.trim() || plugin.name,
        crmId: crmId ? Number(crmId) : null,
      });
    } catch (error) {
      toast.error(message(error));
      setBusy(false);
    }
  }
  return (
    <form onSubmit={(e) => void start(e)} className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-1.5">
        <Label htmlFor="family-label">Name</Label>
        <Input id="family-label" value={label} maxLength={120} placeholder={google ? "Named after the sheet once you pick it" : "Typeform – website"} onChange={(e) => setLabel(e.target.value)} />
      </div>
      {crms.length > 0 && (
        <div className="grid gap-1.5">
          <Label htmlFor="family-crm">Switch it on for</Label>
          <select id="family-crm" className={selectClass} value={crmId} onChange={(e) => setCrmId(e.target.value)}>
            {crms.filter((c) => c.active).map((crm) => <option key={crm.id} value={crm.id}>{crm.name}{crm.isDefault ? " (default)" : ""}</option>)}
          </select>
        </div>
      )}
      {!google && (
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={eu} onChange={(e) => setEu(e.target.checked)} />
          My Typeform account keeps responses in the EU data centre
        </label>
      )}
      <Button className="self-start" disabled={busy}>{busy ? "Opening…" : google ? "Sign in with Google" : "Sign in with Typeform"}</Button>
      <p className="text-[11px] text-muted-foreground">
        {google
          ? "Google will ask to let Janus see only the files you pick. You come back here to pick the sheet."
          : "Typeform will ask to let Janus read your forms and responses and add its webhook. You come back here to choose the forms."}
      </p>
    </form>
  );
}

/** What a connected Google or Typeform account shows inside its card. */
export function FamilyConnection({ connection, onChanged }: { connection: PluginConnection; onChanged: () => void }) {
  return GOOGLE.has(connection.plugin)
    ? <GoogleConnection connection={connection} onChanged={onChanged} />
    : <TypeformConnection connection={connection} onChanged={onChanged} />;
}

function wantsSetup(id: string) {
  return typeof window !== "undefined" && new URLSearchParams(window.location.search).get("setup") === id;
}

function GoogleConnection({ connection, onChanged }: { connection: PluginConnection; onChanged: () => void }) {
  const detail = useApi<GoogleDetail>(`/plugins/google/connections/${connection.id}`);
  const [setup, setSetup] = useState(() => wantsSetup(connection.id));
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const d = detail.data;
  const disconnected = connection.status === "disconnected";
  const reload = () => { detail.reload(); onChanged(); };
  if (!d) return <p className="text-xs text-muted-foreground" role="status">{detail.error ?? "Loading…"}</p>;
  return (
    <div className="flex flex-col gap-2 text-xs">
      <p className="text-muted-foreground">
        {d.accountEmail ? <>Google account: <span className="text-foreground">{d.accountEmail}</span></> : "Google account"}
      </p>
      {d.setup === "ready" ? (
        <div className="flex flex-col gap-1 border border-border p-2">
          <p><span className="font-medium">{d.spreadsheetTitle}</span> · tab {d.tab} · header in row {d.headerRow}</p>
          <p className="text-muted-foreground">{d.columns.map((c) => `${c.header} → ${TARGET_LABEL[c.target] ?? c.target}`).join(" · ")}</p>
          <p className="text-muted-foreground">
            {d.lastPollAt ? `Last read ${formatDateTime(d.lastPollAt)}${d.lastPollRows ? `, ${d.lastPollRows} new` : ", nothing new"}` : "Not read yet"}
            {!disconnected && d.nextRunAt && ` · next read about ${formatDateTime(d.nextRunAt)}`}
          </p>
        </div>
      ) : (
        <p className="text-muted-foreground">No sheet picked yet.</p>
      )}
      <div className="flex flex-wrap gap-2">
        {!disconnected && d.signedIn && (
          <Button size="sm" variant={d.setup === "ready" ? "secondary" : "default"} onClick={() => setSetup(true)}>
            {d.setup === "ready" ? "Change sheet or columns" : "Pick the sheet"}
          </Button>
        )}
        {!disconnected && d.setup === "ready" && (
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => { setBusy(true); void api(`/plugins/google/connections/${connection.id}/poll`, { method: "POST" }).then(() => { toast.success("Janus reads it in a moment."); reload(); }).catch((e) => toast.error(message(e))).finally(() => setBusy(false)); }}>
            Read now
          </Button>
        )}
        {!disconnected && d.signedIn && <Button size="sm" variant="ghost" onClick={() => setAdding(true)}>Add another sheet</Button>}
        {(disconnected || !d.signedIn || (d.attention ?? "").includes("Sign in")) && (
          <Button size="sm" variant="secondary" onClick={() => void signIn("/plugins/google/start", { plugin: connection.plugin, label: connection.label, connectionId: Number(connection.id) }).catch((e) => toast.error(message(e)))}>
            Sign in with Google again
          </Button>
        )}
      </div>
      {setup && <SheetSetup connectionId={connection.id} detail={d} onClose={() => setSetup(false)} onSaved={reload} />}
      {adding && <AnotherSheet connection={connection} onClose={() => setAdding(false)} onDone={reload} />}
    </div>
  );
}

function AnotherSheet({ connection, onClose, onDone }: { connection: PluginConnection; onClose: () => void; onDone: () => void }) {
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Another sheet from the same Google account</DialogTitle>
          <DialogDescription>It gets its own health, columns and CRM switches. No second sign-in.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-1.5">
          <Label htmlFor="another-label">Name</Label>
          <Input id="another-label" value={label} maxLength={120} placeholder="Dealer enquiries" onChange={(e) => setLabel(e.target.value)} />
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={busy} onClick={() => {
            setBusy(true);
            void api<{ connectionId: string; plugin: string }>(`/plugins/google/connections/${connection.id}/another`, { method: "POST", body: JSON.stringify({ label: label.trim() || "Google Sheets", plugin: connection.plugin }) })
              .then((made) => {
                toast.success("Added. Pick its sheet in the new account below.");
                const url = new URL(window.location.href);
                url.searchParams.set("setup", made.connectionId);
                window.history.replaceState(null, "", url.toString());
                onDone();
                onClose();
              })
              .catch((e) => toast.error(message(e)))
              .finally(() => setBusy(false));
          }}>Add</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── The Google Picker (https://developers.google.com/workspace/drive/picker/guides/overview) ──

interface PickerData { action: string; docs?: { id: string; name?: string }[] }
interface PickerBuilder {
  addView(view: unknown): PickerBuilder;
  setOAuthToken(token: string): PickerBuilder;
  setDeveloperKey(key: string): PickerBuilder;
  setAppId(id: string): PickerBuilder;
  setTitle(title: string): PickerBuilder;
  setCallback(cb: (data: PickerData) => void): PickerBuilder;
  build(): { setVisible(v: boolean): void };
}
interface PickerNamespace {
  PickerBuilder: new () => PickerBuilder;
  DocsView: new (viewId: unknown) => { setMode(mode: unknown): unknown; setIncludeFolders(v: boolean): unknown };
  ViewId: { SPREADSHEETS: unknown };
  DocsViewMode: { LIST: unknown };
  Action: { PICKED: string; CANCEL: string };
}
declare global {
  interface Window {
    gapi?: { load(name: string, cb: () => void): void };
    google?: { picker?: PickerNamespace };
  }
}

let pickerLoad: Promise<PickerNamespace> | null = null;
function loadPicker(): Promise<PickerNamespace> {
  if (window.google?.picker) return Promise.resolve(window.google.picker);
  pickerLoad ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://apis.google.com/js/api.js";
    script.async = true;
    script.onload = () => window.gapi?.load("picker", () => (window.google?.picker ? resolve(window.google.picker) : reject(new Error("The Google Picker did not load."))));
    script.onerror = () => { pickerLoad = null; reject(new Error("Could not reach Google. Check your connection and try again.")); };
    document.head.appendChild(script);
  });
  return pickerLoad;
}

async function pickSpreadsheet(connectionId: string): Promise<{ id: string; name: string } | null> {
  const [picker, auth] = await Promise.all([
    loadPicker(),
    api<{ accessToken: string; developerKey: string; appId: string }>(`/plugins/google/connections/${connectionId}/picker`, { method: "POST" }),
  ]);
  return new Promise((resolve) => {
    const view = new picker.DocsView(picker.ViewId.SPREADSHEETS);
    view.setMode(picker.DocsViewMode.LIST);
    view.setIncludeFolders(true);
    new picker.PickerBuilder()
      .addView(view)
      .setTitle("Pick the sheet your leads are in")
      .setOAuthToken(auth.accessToken)
      .setDeveloperKey(auth.developerKey)
      .setAppId(auth.appId)
      .setCallback((data) => {
        if (data.action === picker.Action.PICKED && data.docs?.[0]) resolve({ id: data.docs[0].id, name: data.docs[0].name ?? "" });
        else if (data.action === picker.Action.CANCEL) resolve(null);
      })
      .build()
      .setVisible(true);
  });
}

function SheetSetup({ connectionId, detail, onClose, onSaved }: { connectionId: string; detail: GoogleDetail; onClose: () => void; onSaved: () => void }) {
  const base = `/plugins/google/connections/${connectionId}`;
  // Changing the columns of a sheet already set up starts from what is saved.
  const [sheet, setSheet] = useState<{ id: string; title: string; tabs: Tab[] } | null>(() =>
    detail.setup === "ready" && detail.spreadsheetId ? { id: detail.spreadsheetId, title: detail.spreadsheetTitle ?? "", tabs: [] } : null,
  );
  const [sheetId, setSheetId] = useState<number | null>(detail.sheetId);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [targets, setTargets] = useState<(string | null)[]>([]);
  const [start, setStart] = useState<"new" | "existing">("new");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function step<T>(action: () => Promise<T>) {
    setBusy(true);
    setError(null);
    try { return await action(); } catch (e) { setError(message(e)); } finally { setBusy(false); }
  }

  async function choose() {
    await step(async () => {
      const picked = await pickSpreadsheet(connectionId);
      if (!picked) return;
      const meta = await api<{ spreadsheetId: string; title: string; tabs: Tab[] }>(`${base}/pick`, { method: "POST", body: JSON.stringify({ spreadsheetId: picked.id }) });
      setSheet({ id: meta.spreadsheetId, title: meta.title, tabs: meta.tabs });
      setPreview(null);
      setSheetId(meta.tabs.length === 1 ? meta.tabs[0].sheetId : null);
      if (meta.tabs.length === 1) await load(meta.spreadsheetId, meta.tabs[0].sheetId);
    });
  }

  async function load(spreadsheetId: string, tab: number, headerRow?: number) {
    const shown = await api<Preview>(`${base}/preview`, { method: "POST", body: JSON.stringify({ spreadsheetId, sheetId: tab, headerRow }) });
    setPreview(shown);
    const saved = new Map(detail.spreadsheetId === spreadsheetId && detail.sheetId === tab ? detail.columns.map((c) => [c.header.trim().toLowerCase(), c.target]) : []);
    setTargets(shown.headers.map((h, i) => (saved.size ? saved.get(h.trim().toLowerCase()) ?? null : shown.suggested[i]?.target ?? null)));
  }

  useEffect(() => {
    if (detail.setup === "ready" && detail.spreadsheetId && detail.sheetId !== null) {
      load(detail.spreadsheetId, detail.sheetId, detail.headerRow ?? undefined).catch((e) => setError(message(e)));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const used = targets.filter(Boolean);
  const duplicate = used.length !== new Set(used).size;
  const reachable = used.includes("phone") || used.includes("email");
  const changingPlace = !(detail.setup === "ready" && detail.spreadsheetId === sheet?.id && detail.sheetId === preview?.sheetId && detail.headerRow === preview?.headerRow);

  async function save() {
    if (!sheet || !preview) return;
    await step(async () => {
      await api(`${base}/setup`, {
        method: "PUT",
        body: JSON.stringify({
          spreadsheetId: sheet.id,
          sheetId: preview.sheetId,
          headerRow: preview.headerRow,
          columns: preview.headers.map((header, i) => ({ header, target: targets[i] })).filter((c) => c.header.trim()),
          start: changingPlace ? start : null,
        }),
      });
      toast.success(start === "existing" && changingPlace ? "Saved. The rows already there are coming in now." : "Saved. New rows become leads within about 3 minutes.");
      onSaved();
      onClose();
    });
  }

  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Which sheet, and which columns</DialogTitle>
          <DialogDescription>Janus reads only the sheet you pick here. For a Google Form, pick the sheet the form&apos;s responses go to.</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant={sheet ? "secondary" : "default"} disabled={busy} onClick={() => void choose()}>
              {sheet ? "Pick a different sheet" : "Open Google Drive to pick the sheet"}
            </Button>
            {sheet && <span className="font-medium">{sheet.title}</span>}
          </div>
          {sheet && sheet.tabs.length > 1 && (
            <div className="grid gap-1.5">
              <Label htmlFor="sheet-tab">Tab</Label>
              <select id="sheet-tab" className={selectClass} value={sheetId ?? ""} onChange={(e) => { const v = Number(e.target.value); setSheetId(v); void step(() => load(sheet.id, v)); }}>
                <option value="" disabled>Choose the tab with the leads</option>
                {sheet.tabs.map((t) => <option key={t.sheetId} value={t.sheetId}>{t.title}</option>)}
              </select>
            </div>
          )}
          {preview && (
            <>
              <div className="grid gap-1.5">
                <Label htmlFor="sheet-header">Header row (column names)</Label>
                <select id="sheet-header" className={`${selectClass} max-w-[8rem]`} value={preview.headerRow} onChange={(e) => void step(() => load(sheet!.id, preview.sheetId, Number(e.target.value)))}>
                  {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => <option key={n} value={n}>Row {n}</option>)}
                </select>
              </div>
              <div className="overflow-x-auto border border-border">
                <table className="w-full min-w-[28rem] text-left text-xs">
                  <thead className="bg-surface-2">
                    <tr><th className="p-2 font-medium">Column in the sheet</th><th className="p-2 font-medium">Example</th><th className="p-2 font-medium">Goes to</th></tr>
                  </thead>
                  <tbody>
                    {preview.headers.map((header, i) => header.trim() ? (
                      <tr key={`${header}-${i}`} className="border-t border-border">
                        <td className="p-2">{header}</td>
                        <td className="max-w-[10rem] truncate p-2 text-muted-foreground">{preview.sample[0]?.[i] ?? ""}</td>
                        <td className="p-2">
                          <select aria-label={`Lead field for ${header}`} className={selectClass} value={targets[i] ?? ""} onChange={(e) => setTargets((t) => t.map((v, j) => (j === i ? e.target.value || null : v)))}>
                            <option value="">Not used</option>
                            {preview.targets.map((t) => <option key={t} value={t}>{TARGET_LABEL[t] ?? t}</option>)}
                          </select>
                        </td>
                      </tr>
                    ) : null)}
                  </tbody>
                </table>
              </div>
              <p className="text-muted-foreground">City and product are added to the lead&apos;s requirement, and Lead Sources can assign or filter by them. Other columns are kept with each lead&apos;s record.</p>
              {changingPlace && (
                <fieldset className="flex flex-col gap-1.5">
                  <legend className="mb-1 font-medium">Rows already in the sheet</legend>
                  <label className="flex items-center gap-2"><input type="radio" name="start" checked={start === "new"} onChange={() => setStart("new")} /> Only rows added from now</label>
                  <label className="flex items-center gap-2"><input type="radio" name="start" checked={start === "existing"} onChange={() => setStart("existing")} /> Bring in the rows already there too (a few hundred every 20 seconds)</label>
                </fieldset>
              )}
              {duplicate && <p className="text-danger">Each lead field can come from one column only.</p>}
              {!reachable && <p className="text-danger">Choose the column with the phone number or the email.</p>}
            </>
          )}
          {error && <p role="alert" className="text-danger">{error}</p>}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !preview || duplicate || !reachable} onClick={() => void save()}>{busy ? "Working…" : "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── Typeform ─────────────────────────────────────────────────────────────────────────────────

function TypeformConnection({ connection, onChanged }: { connection: PluginConnection; onChanged: () => void }) {
  const detail = useApi<TypeformDetail>(`/plugins/typeform/connections/${connection.id}`);
  const [choosing, setChoosing] = useState(() => wantsSetup(connection.id));
  const d = detail.data;
  const disconnected = connection.status === "disconnected";
  const reload = () => { detail.reload(); onChanged(); };
  if (!d) return <p className="text-xs text-muted-foreground" role="status">{detail.error ?? "Loading…"}</p>;
  return (
    <div className="flex flex-col gap-2 text-xs">
      <p className="text-muted-foreground">Typeform{d.region === "eu" ? " (EU data centre)" : ""} · {d.forms.length ? `${d.forms.length} form${d.forms.length > 1 ? "s" : ""} sending leads` : "no forms chosen yet"}</p>
      {d.forms.length > 0 && (
        <ul className="flex flex-col gap-1 border border-border p-2">
          {d.forms.map((f) => (
            <li key={f.id}><span className="font-medium">{f.title || f.id}</span> <span className="text-muted-foreground">· {f.columns.map((c) => TARGET_LABEL[c.target] ?? c.target).join(", ")}{d.backfilled[f.id] !== undefined ? ` · last 30 days read (${d.backfilled[f.id]})` : ""}</span></li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        {!disconnected && d.signedIn && <Button size="sm" variant={d.forms.length ? "secondary" : "default"} onClick={() => setChoosing(true)}>{d.forms.length ? "Change forms" : "Choose forms"}</Button>}
        {(disconnected || !d.signedIn || (d.attention ?? "").includes("Sign in")) && (
          <Button size="sm" variant="secondary" onClick={() => void signIn("/plugins/typeform/start", { label: connection.label, region: d.region, connectionId: Number(connection.id) }).catch((e) => toast.error(message(e)))}>
            Sign in with Typeform again
          </Button>
        )}
      </div>
      {choosing && <FormsSetup connectionId={connection.id} detail={d} onClose={() => setChoosing(false)} onSaved={reload} />}
    </div>
  );
}

function FormsSetup({ connectionId, detail, onClose, onSaved }: { connectionId: string; detail: TypeformDetail; onClose: () => void; onSaved: () => void }) {
  const base = `/plugins/typeform/connections/${connectionId}`;
  const forms = useApi<TypeformForm[]>(`${base}/forms`);
  const [chosen, setChosen] = useState<Record<string, { title: string; columns: TypeformField[] } | null>>({});
  const [backfill, setBackfill] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    for (const f of detail.forms) void open(f.id, f.title);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function open(id: string, title: string) {
    setChosen((c) => ({ ...c, [id]: c[id] ?? null }));
    try {
      const fields = await api<{ title: string; columns: TypeformField[] }>(`${base}/forms/${id}`);
      setChosen((c) => (id in c ? { ...c, [id]: { title: fields.title || title, columns: fields.columns } } : c));
    } catch (e) {
      setError(message(e));
    }
  }

  function toggle(form: TypeformForm, on: boolean) {
    if (on) void open(form.id, form.title);
    else setChosen((c) => { const next = { ...c }; delete next[form.id]; return next; });
  }

  const problems = Object.entries(chosen).flatMap(([id, f]) => {
    if (!f) return [];
    const used = f.columns.map((c) => c.target).filter(Boolean);
    if (used.length !== new Set(used).size) return [`${f.title || id}: each lead field from one question only.`];
    if (!used.includes("phone") && !used.includes("email")) return [`${f.title || id}: choose the question asking for the phone number or email.`];
    return [];
  });
  const loading = Object.values(chosen).some((f) => f === null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const result = await api<{ imported: number }>(`${base}/forms`, {
        method: "PUT",
        body: JSON.stringify({
          backfill,
          forms: Object.entries(chosen).map(([id, f]) => ({ id, title: f?.title ?? "", columns: (f?.columns ?? []).map((c) => ({ ref: c.ref, title: c.title, target: c.target })) })),
        }),
      });
      toast.success(result.imported ? `Saved. ${result.imported} responses from the last 30 days are coming in.` : "Saved. New responses arrive in seconds.");
      onSaved();
      onClose();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Forms that send leads</DialogTitle>
          <DialogDescription>Janus adds its own signed webhook to each form you tick, and removes it from forms you untick.</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3 text-xs">
          {forms.error && <p role="alert" className="text-danger">{forms.error}</p>}
          {!forms.data && !forms.error && <p role="status" className="text-muted-foreground">Loading your forms…</p>}
          {forms.data?.length === 0 && <p className="text-muted-foreground">This Typeform account has no forms yet.</p>}
          {forms.data?.map((form) => {
            const picked = chosen[form.id];
            return (
              <div key={form.id} className="border border-border p-2">
                <label className="flex items-center gap-2 font-medium">
                  <input type="checkbox" checked={form.id in chosen} onChange={(e) => toggle(form, e.target.checked)} />
                  {form.title || form.id}
                </label>
                {form.id in chosen && !picked && <p className="mt-1 text-muted-foreground" role="status">Reading its questions…</p>}
                {picked && (
                  <div className="mt-2 grid gap-1.5">
                    {picked.columns.map((field, i) => (
                      <div key={field.ref} className="grid grid-cols-1 items-center gap-1 sm:grid-cols-2">
                        <span className="truncate" title={field.title}>{field.title || field.ref}</span>
                        <select aria-label={`Lead field for ${field.title}`} className={selectClass} value={field.target ?? ""}
                          onChange={(e) => setChosen((c) => ({ ...c, [form.id]: { ...picked, columns: picked.columns.map((x, j) => (j === i ? { ...x, target: e.target.value || null } : x)) } }))}>
                          <option value="">Not used</option>
                          {detail.targets.map((t) => <option key={t} value={t}>{TARGET_LABEL[t] ?? t}</option>)}
                        </select>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={backfill} onChange={(e) => setBackfill(e.target.checked)} />
            Bring in each new form&apos;s responses from the last 30 days
          </label>
          {problems.map((p) => <p key={p} className="text-danger">{p}</p>)}
          {error && <p role="alert" className="text-danger">{error}</p>}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || loading || problems.length > 0} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
