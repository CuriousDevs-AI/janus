"use client";

import * as React from "react";
import { toast } from "sonner";
import { ArchiveRestore, DatabaseBackup, Download, FlaskConical, Loader2, RotateCcw, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { sessionChanged, useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { switchTenant } from "@/lib/company/live-company";
import { businessHome } from "@/lib/company/company";

type Backup = {
  id: string; kind: "manual" | "scheduled"; status: "queued" | "running" | "ready" | "failed" | "deleted";
  fileName: string; fileBytes: number; rows: number; files: number; tablesDone: number; tablesTotal: number;
  downloads: number; error: string | null; requestedBy: string | null; createdAt: string; finishedAt: string | null;
  tables: Record<string, number>;
};
type Schedule = { frequency: "off" | "daily" | "weekly"; keep: number; nextRunAt: string | null };
type Overview = { backups: Backup[]; schedule: Schedule; leftOut: { group: string; reason: string; tables: string[] }[]; included: string[]; isSandbox: boolean };
type Job = {
  id: string; kind: string; status: "queued" | "running" | "done" | "failed"; targetCompanyId: string; targetCompanyName: string;
  backupId: string | null; sample: boolean; rowsDone: number; tablesDone: number; tablesTotal: number;
  result: { rows_restored?: number; rows_left_out?: number; files?: number; links_cleared?: number; tables?: Record<string, { left_out: number }> }; error: string | null; createdAt: string; finishedAt: string | null; closable: boolean;
};
/** A restored table's records in the owner's words, one and many; any other table is named as
 * the records in it ("1 record in deal statuses"), since a singular can't be guessed from a name. */
const TABLE_WORDS: Record<string, [string, string]> = {
  crm_members: ["CRM member", "CRM members"],
  crm_attachments: ["attached file", "attached files"],
  crm_custom_field_vals: ["custom field value", "custom field values"],
  crm_custom_record_links: ["link between custom records", "links between custom records"],
  contact_entries: ["contact entry", "contact entries"],
};
const tableWords = (name: string, count: number) => {
  const words = TABLE_WORDS[name];
  if (words) return words[count === 1 ? 0 : 1];
  return `${count === 1 ? "record" : "records"} in ${name.replace(/^crm_/, "").replaceAll("_", " ")}`;
};
type SandboxState = {
  isSandbox: boolean;
  sandbox: { id: string; name: string; copy: "sample" | "all"; createdAt: string; resetAt: string | null } | null;
  source: { id: string; name: string } | null;
  jobs: Job[];
};

const JOB_LABEL: Record<string, string> = {
  restore_new: "Restore into a new company",
  restore_replace: "Restore over this company",
  sandbox_copy: "Copy into the sandbox",
  sandbox_reset: "Reset the sandbox",
  sandbox_delete: "Clear the deleted sandbox",
};

function size(bytes: number) {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
const when = (value: string) => new Date(value).toLocaleString("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
const percent = (done: number, total: number) => (total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0);

/**
 * Business → Backups & sandbox. The Owner's full backups of the company (now and on a schedule,
 * encrypted with the company's own key), restoring one, and a sandbox copy to try things in.
 * The server allows all of it to the Owner alone; the menu shows it to those who manage workspaces.
 */
export function BackupSettings() {
  const session = useSession();
  const owner = (session.tenant.role ?? "").toLowerCase() === "owner";
  return <div className="mx-auto flex max-w-[1100px] flex-col">
    <PageHeader title="Backups & sandbox" description="A full copy of this company you can restore, made when you ask and on a schedule, and a separate sandbox company to try changes in without touching real customers." />
    <div className="flex flex-col gap-4 px-4 pb-10 sm:px-6">
      {owner ? <OwnerView /> : <SectionCard><p className="text-sm text-muted-foreground">Only the company&apos;s Owner can make, download or restore backups, and create the sandbox.</p></SectionCard>}
    </div>
  </div>;
}

function OwnerView() {
  const overview = useApi<Overview>("/business/backups");
  const sandbox = useApi<SandboxState>("/business/sandbox");
  const reloadAll = React.useCallback(() => { overview.reload(); sandbox.reload(); }, [overview, sandbox]);
  const working = (overview.data?.backups ?? []).some((b) => b.status === "queued" || b.status === "running")
    || (sandbox.data?.jobs ?? []).some((j) => j.status === "queued" || j.status === "running");
  React.useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(reloadAll, 3000);
    return () => window.clearInterval(timer);
  }, [working, reloadAll]);
  if (overview.loading && !overview.data) return <SectionCard><p className="text-sm text-muted-foreground">Loading backups…</p></SectionCard>;
  if (overview.error || !overview.data) return <SectionCard><p className="text-sm text-muted-foreground">{overview.error ?? "Backups are unavailable right now."}</p></SectionCard>;
  const data = overview.data;
  return <>
    {data.isSandbox && <p className="border border-warning/40 bg-warning-muted p-3 text-sm">This is a sandbox. Its backups are of the sandbox only; back up the real company from the real company.</p>}
    <BackupsCard data={data} onChange={reloadAll} />
    <ScheduleCard key={`${data.schedule.frequency}-${data.schedule.keep}`} schedule={data.schedule} onChange={overview.reload} />
    <IncludedCard data={data} />
    <JobsCard jobs={sandbox.data?.jobs ?? []} onChange={reloadAll} />
    <SandboxCard state={sandbox.data ?? null} loading={sandbox.loading} error={sandbox.error ?? null} onChange={reloadAll} />
  </>;
}

function BackupsCard({ data, onChange }: { data: Overview; onChange: () => void }) {
  const [starting, setStarting] = React.useState(false);
  const [download, setDownload] = React.useState<Backup | null>(null);
  const [restore, setRestore] = React.useState<Backup | null>(null);
  const active = data.backups.find((b) => b.status === "queued" || b.status === "running");
  async function start() {
    setStarting(true);
    try {
      await api("/business/backups", { method: "POST" });
      toast.success("Making the backup. You can leave this page; it carries on.");
      onChange();
    } catch (error) { toast.error(message(error)); } finally { setStarting(false); }
  }
  async function remove(item: Backup) {
    if (!window.confirm(`Delete the backup made ${when(item.finishedAt ?? item.createdAt)}? It cannot be brought back.`)) return;
    try { await api(`/business/backups/${item.id}`, { method: "DELETE" }); toast.success("Backup deleted."); onChange(); } catch (error) { toast.error(message(error)); }
  }
  return <SectionCard title="Backups" description="Every record the company keeps in Janus, as JSON per table with its stored files, encrypted with this company's own key and kept in Janus's file store."
    action={<Button size="sm" disabled={starting || Boolean(active)} onClick={() => void start()}>{starting ? <Loader2 className="animate-spin" /> : <DatabaseBackup />}Back up now</Button>}>
    {active && <div className="mb-3 flex flex-col gap-2 border border-border bg-surface-2 p-3">
      <p className="flex items-center gap-2 text-sm font-medium"><Loader2 className="size-3.5 animate-spin" />{active.status === "queued" ? "Waiting to start…" : `Making the backup: ${percent(active.tablesDone, active.tablesTotal)}%`}</p>
      <Progress value={percent(active.tablesDone, active.tablesTotal)} />
    </div>}
    {data.backups.length === 0 ? <p className="text-sm text-muted-foreground">No backups yet. Make one now, or switch on a schedule below.</p> :
      <ul className="divide-y divide-border border border-border">{data.backups.map((item) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
        <span className="min-w-0">
          <span className="flex flex-wrap items-center gap-2 font-medium">{when(item.finishedAt ?? item.createdAt)}<Badge variant="neutral">{item.kind === "scheduled" ? "Scheduled" : "On demand"}</Badge>{item.status === "failed" && <Badge variant="danger">Failed</Badge>}{(item.status === "queued" || item.status === "running") && <Badge variant="neutral">Making</Badge>}</span>
          <span className="block text-xs text-muted-foreground">
            {item.status === "ready" ? `${size(item.fileBytes)} · ${item.rows.toLocaleString("en-IN")} records · ${item.files.toLocaleString("en-IN")} files` : item.status === "failed" ? item.error ?? "It did not finish." : "Being made"}
            {item.requestedBy ? ` · by ${item.requestedBy}` : item.kind === "scheduled" ? " · by the schedule" : ""}
            {item.downloads ? ` · downloaded ${item.downloads}×` : ""}
          </span>
        </span>
        {item.status === "ready" && <span className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => setDownload(item)}><Download />Download</Button>
          <Button size="sm" variant="outline" onClick={() => setRestore(item)}><ArchiveRestore />Restore</Button>
          <Button size="icon" variant="ghost" aria-label="Delete backup" onClick={() => void remove(item)}><Trash2 /></Button>
        </span>}
        {item.status === "failed" && <Button size="icon" variant="ghost" aria-label="Delete backup" onClick={() => void remove(item)}><Trash2 /></Button>}
      </li>)}</ul>}
    <p className="mt-3 text-[11px] text-muted-foreground">Making, downloading, restoring and deleting a backup are all recorded in the audit log with who did it. Downloading, and restoring over this company, ask for your password again (and your 2-step code if you use one).</p>
    <DownloadDialog key={`download-${download?.id ?? "none"}`} backup={download} onClose={() => { setDownload(null); onChange(); }} />
    <RestoreDialog key={`restore-${restore?.id ?? "none"}`} backup={restore} onClose={() => { setRestore(null); onChange(); }} />
  </SectionCard>;
}

function DownloadDialog({ backup, onClose }: { backup: Backup | null; onClose: () => void }) {
  const session = useSession();
  const twoStep = Boolean(session.twoStep?.enabled);
  const [password, setPassword] = React.useState("");
  const [code, setCode] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  async function confirm() {
    if (!backup) return;
    setBusy(true);
    try {
      const pass = await api<{ ticket: string }>(`/business/backups/${backup.id}/download-pass`, { method: "POST", body: JSON.stringify({ password, code }) });
      const link = document.createElement("a");
      link.href = `/api/backend/business/backups/${backup.id}/file?ticket=${encodeURIComponent(pass.ticket)}`;
      link.download = backup.fileName;
      link.click();
      toast.success("The backup is downloading.");
      onClose();
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }
  return <Dialog open={backup !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Download this backup</DialogTitle>
        <DialogDescription>It holds every customer, salary and bank record of the company. Confirm it is you. The file is a ZIP of JSON and stored files; keep it somewhere safe.</DialogDescription>
      </DialogHeader>
      <form className="flex flex-col gap-3" onSubmit={(event) => { event.preventDefault(); void confirm(); }}>
        <label className="flex flex-col gap-1 text-sm">Your password<Input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        {twoStep && <label className="flex flex-col gap-1 text-sm">Code from your authenticator app<Input inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value)} /></label>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={busy || !password || (twoStep && !code)}>{busy ? <Loader2 className="animate-spin" /> : <Download />}Download</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}

function RestoreDialog({ backup, onClose }: { backup: Backup | null; onClose: () => void }) {
  const session = useSession();
  const twoStep = Boolean(session.twoStep?.enabled);
  const [mode, setMode] = React.useState<"new_company" | "replace">("new_company");
  const [typed, setTyped] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [code, setCode] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const name = session.tenant.name;
  const replaceReady = typed.trim() === name.trim() && Boolean(password) && (!twoStep || Boolean(code));
  async function confirm() {
    if (!backup) return;
    setBusy(true);
    try {
      const job = await api<Job>(`/business/backups/${backup.id}/restore`, { method: "POST", body: JSON.stringify(mode === "replace" ? { mode, confirmName: typed, password, code } : { mode }) });
      toast.success(mode === "new_company" ? `Restoring into “${job.targetCompanyName}”. It appears in your company switcher; open it when the restore shows done.` : "Restoring over this company. Records will change when it finishes.");
      // The new company is in the switcher at once, not after a reload.
      if (mode === "new_company") window.dispatchEvent(new Event(sessionChanged));
      onClose();
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }
  const option = (value: typeof mode, title: string, text: string) => <label className={`flex cursor-pointer gap-3 border p-3 text-sm ${mode === value ? "border-accent bg-accent-muted" : "border-border"}`}>
    <input type="radio" name="restore-mode" className="mt-1" checked={mode === value} onChange={() => setMode(value)} />
    <span><span className="block font-medium">{title}</span><span className="text-xs text-muted-foreground">{text}</span></span>
  </label>;
  return <Dialog open={backup !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Restore this backup</DialogTitle>
        <DialogDescription>{backup ? `Made ${when(backup.finishedAt ?? backup.createdAt)}, ${backup.rows.toLocaleString("en-IN")} records.` : ""} Members, sign-in keys and channel connections are not in a backup; reconnect and invite after restoring.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-2">
        {option("new_company", "Into a new company (safe)", "A new company is made with you as Owner. This company is not touched; compare the two, then carry on in either.")}
        {option("replace", "Replace this company's records", "Every record in this company is replaced with the backup's. Anything added since the backup is lost. Members, roles and connections stay.")}
      </div>
      {mode === "replace" && <>
        <label className="flex flex-col gap-1 text-sm">Type <span className="font-semibold">{name}</span> to confirm<Input value={typed} onChange={(event) => setTyped(event.target.value)} autoComplete="off" /></label>
        <label className="flex flex-col gap-1 text-sm">Your password<Input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        {twoStep && <label className="flex flex-col gap-1 text-sm">Code from your authenticator app<Input inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value)} /></label>}
      </>}
      <DialogFooter>
        <Button variant="outline" onClick={onClose}>Cancel</Button>
        <Button variant={mode === "replace" ? "destructive" : "default"} disabled={busy || (mode === "replace" && !replaceReady)} onClick={() => void confirm()}>{busy ? <Loader2 className="animate-spin" /> : <ArchiveRestore />}{mode === "replace" ? "Replace records" : "Restore into a new company"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

function ScheduleCard({ schedule, onChange }: { schedule: Schedule; onChange: () => void }) {
  const [frequency, setFrequency] = React.useState(schedule.frequency);
  const [keep, setKeep] = React.useState(String(schedule.keep));
  const [saving, setSaving] = React.useState(false);
  const changed = frequency !== schedule.frequency || keep !== String(schedule.keep);
  async function save() {
    setSaving(true);
    try {
      await api("/business/backups/schedule", { method: "PUT", body: JSON.stringify({ frequency, keep: Number(keep) }) });
      toast.success(frequency === "off" ? "Scheduled backups are off." : `Backing up ${frequency === "daily" ? "every day" : "every week"}, keeping the last ${keep}.`);
      onChange();
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }
  return <SectionCard title="Schedule" description="Janus makes a backup for you on its own, and removes the oldest scheduled ones beyond what you keep. Backups you make yourself are never removed automatically.">
    <div className="flex flex-col gap-3">
      <SettingRow label="How often" description={schedule.nextRunAt && schedule.frequency !== "off" ? `Next one around ${when(schedule.nextRunAt)}.` : "Off: only when you click Back up now."}>
        <Select value={frequency} onValueChange={(value) => setFrequency(value as Schedule["frequency"])}>
          <SelectTrigger className="w-40"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="off">Off</SelectItem><SelectItem value="daily">Every day</SelectItem><SelectItem value="weekly">Every week</SelectItem></SelectContent>
        </Select>
      </SettingRow>
      <SettingRow label="Keep the last" description="Scheduled backups kept; older ones are deleted.">
        <Select value={keep} onValueChange={setKeep}>
          <SelectTrigger className="w-40"><SelectValue /></SelectTrigger>
          <SelectContent>{["3", "7", "14", "30"].map((value) => <SelectItem key={value} value={value}>{value} backups</SelectItem>)}</SelectContent>
        </Select>
      </SettingRow>
      <div><Button size="sm" disabled={!changed || saving} onClick={() => void save()}>{saving && <Loader2 className="animate-spin" />}Save schedule</Button></div>
    </div>
  </SectionCard>;
}

function IncludedCard({ data }: { data: Overview }) {
  return <SectionCard title="What a backup holds" description={`${data.included.length} kinds of records: customers, leads, deals, activities, quotes, workflows, pipelines, custom fields, templates, finance, stock, projects, HR, support, chats with customers, company settings and stored files.`}>
    <p className="mb-2 text-xs font-medium">Left out on purpose</p>
    <ul className="grid gap-2 sm:grid-cols-2">{data.leftOut.map((item) => <li key={item.group} className="border border-border bg-surface-2 p-3 text-xs text-muted-foreground">{item.reason}</li>)}</ul>
  </SectionCard>;
}

function JobsCard({ jobs, onChange }: { jobs: Job[]; onChange: () => void }) {
  const [closing, setClosing] = React.useState<Job | null>(null);
  if (jobs.length === 0) return null;
  return <SectionCard title="Restores and sandbox copies" description="Done in the background. A restore either finishes completely or changes nothing.">
    <ul className="divide-y divide-border border border-border">{jobs.map((job) => <li key={job.id} className="flex flex-col gap-1 p-3 text-sm">
      <span className="flex flex-wrap items-center gap-2 font-medium">{JOB_LABEL[job.kind] ?? job.kind}<span className="font-normal text-muted-foreground">→ {job.targetCompanyName || "a company"}</span>
        <Badge variant={job.status === "failed" ? "danger" : job.status === "done" ? "success" : "neutral"}>{job.status === "done" ? "Done" : job.status === "failed" ? "Failed" : job.status === "queued" ? "Waiting" : "Working"}</Badge></span>
      {job.status === "running" && <Progress value={percent(job.tablesDone, job.tablesTotal)} />}
      <span className="text-xs text-muted-foreground">
        {when(job.createdAt)}
        {job.status === "done" && job.result.rows_restored !== undefined ? ` · ${job.result.rows_restored.toLocaleString("en-IN")} records${job.result.files ? `, ${job.result.files} files` : ""}` : ""}
        {job.status === "done" && job.result.rows_left_out ? ` · ${job.result.rows_left_out.toLocaleString("en-IN")} left out (they pointed at something not in the backup)` : ""}
        {job.status === "done" && job.result.links_cleared ? ` · ${job.result.links_cleared.toLocaleString("en-IN")} ${job.result.links_cleared === 1 ? "setting" : "settings"} in workflows, layouts or reports cleared (they named something not in the backup)` : ""}
        {job.status === "failed" ? ` · ${job.error ?? "It did not finish; nothing was changed."}` : ""}
      </span>
      {job.status === "done" && job.result.rows_left_out ? <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">Which records were left out</summary>
        <ul className="mt-1 grid gap-0.5 pl-4">{Object.entries(job.result.tables ?? {}).filter(([, table]) => table.left_out > 0).sort(([, a], [, b]) => b.left_out - a.left_out).map(([name, table]) => <li key={name}><span className="tabular-nums">{table.left_out.toLocaleString("en-IN")}</span> {tableWords(name, table.left_out)}</li>)}</ul>
      </details> : null}
      {job.closable && <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">A restored copy: it counts as a company of yours until you close it.<Button size="sm" variant="outline" onClick={() => setClosing(job)}><Trash2 />Close this copy</Button></span>}
    </li>)}</ul>
    <CloseCopyDialog job={closing} onClose={() => setClosing(null)} onDone={onChange} />
  </SectionCard>;
}

/** Closes a company restored from a backup, once the Owner has chosen to keep this one. */
function CloseCopyDialog({ job, onClose, onDone }: { job: Job | null; onClose: () => void; onDone: () => void }) {
  const [typed, setTyped] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const name = job?.targetCompanyName ?? "";
  async function confirm() {
    if (!job) return;
    setBusy(true);
    try {
      await api(`/business/backups/copies/${job.targetCompanyId}/close`, { method: "POST", body: JSON.stringify({ confirmName: typed }) });
      toast.success(`Closed “${name}”.`);
      window.dispatchEvent(new Event(sessionChanged));
      setTyped("");
      onClose();
      onDone();
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }
  return <Dialog open={job !== null} onOpenChange={(open) => { if (!open) { setTyped(""); onClose(); } }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Close {name}?</DialogTitle>
        <DialogDescription>Nobody can open it afterwards. It leaves your company switcher, the Portfolio and your plan, and its scheduled reports stop. Its records are kept, not deleted. This company is not touched.</DialogDescription>
      </DialogHeader>
      <label className="flex flex-col gap-1 text-sm">Type <span className="font-semibold">{name}</span> to confirm<Input value={typed} onChange={(event) => setTyped(event.target.value)} autoComplete="off" /></label>
      <DialogFooter>
        <Button variant="outline" onClick={() => { setTyped(""); onClose(); }}>Cancel</Button>
        <Button variant="destructive" disabled={busy || typed.trim() !== name.trim()} onClick={() => void confirm()}>{busy ? <Loader2 className="animate-spin" /> : <Trash2 />}Close the copy</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

function SandboxCard({ state, loading, error, onChange }: { state: SandboxState | null; loading: boolean; error: string | null; onChange: () => void }) {
  const [records, setRecords] = React.useState<"sample" | "all">("sample");
  const [busy, setBusy] = React.useState(false);
  async function act(path: string, method: string, done: string, body?: object) {
    setBusy(true);
    try { await api(path, { method, body: body ? JSON.stringify(body) : undefined }); toast.success(done); onChange(); } catch (err) { toast.error(message(err)); } finally { setBusy(false); }
  }
  async function open(id: string, name: string) {
    try { await switchTenant(id, businessHome, name); } catch (err) { toast.error(message(err)); }
  }
  const description = "A separate company, linked to this one, with a copy of its settings, workflows, pipelines, custom fields, roles and records. Nothing is ever sent from it: emails, WhatsApp messages and webhooks stop with “not sent”.";
  if (loading && !state) return <SectionCard title="Sandbox" description={description}><p className="text-sm text-muted-foreground">Loading…</p></SectionCard>;
  if (error || !state) return <SectionCard title="Sandbox" description={description}><p className="text-sm text-muted-foreground">{error ?? "The sandbox is unavailable right now."}</p></SectionCard>;
  if (state.isSandbox) return <SectionCard title="Sandbox" description={description}>
    <p className="text-sm">You are in the sandbox of <span className="font-medium">{state.source?.name}</span>. Reset or delete it from there.</p>
    {state.source && <Button className="mt-3" size="sm" variant="outline" onClick={() => void open(state.source!.id, state.source!.name)}>Open {state.source.name}</Button>}
  </SectionCard>;
  const recordChoice = <Select value={records} onValueChange={(value) => setRecords(value as "sample" | "all")}>
    <SelectTrigger className="w-56"><SelectValue /></SelectTrigger>
    <SelectContent><SelectItem value="sample">A sample of records</SelectItem><SelectItem value="all">All records</SelectItem></SelectContent>
  </Select>;
  const box = state.sandbox;
  // The newest copy into the sandbox (made or reset): it is ready only once that copy is done.
  const copy = box ? state.jobs.find((job) => job.targetCompanyId === box.id && (job.kind === "sandbox_copy" || job.kind === "sandbox_reset")) : undefined;
  const reset = () => act("/business/sandbox/reset", "POST", "Copying into the sandbox again.", { records });
  return <SectionCard title="Sandbox" description={description}>
    {box ? <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border border-warning/40 bg-warning-muted p-3 text-sm">
        <span><span className="flex items-center gap-2 font-medium"><FlaskConical className="size-3.5" />{box.name}</span><span className="text-xs text-muted-foreground">{box.copy === "all" ? "All records" : "A sample of records"} · made {when(box.createdAt)}{box.resetAt ? ` · reset ${when(box.resetAt)}` : ""}</span></span>
        {copy?.status === "failed" ? null
          : copy && copy.status !== "done" ? <span className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" aria-hidden />Copying, {copy.tablesDone} of {copy.tablesTotal || "…"} kinds of records</span>
          : <Button size="sm" onClick={() => void open(box.id, box.name)}>Open sandbox</Button>}
      </div>
      {copy?.status === "failed" && <div role="alert" className="flex flex-wrap items-center justify-between gap-2 border border-danger/40 bg-danger-muted p-3 text-sm">
        <span><span className="font-medium">The copy into the sandbox failed.</span> <span className="text-muted-foreground">{copy.error ?? "It did not finish."} The sandbox is empty until a copy finishes.</span></span>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void reset()}><RotateCcw />Try again</Button>
      </div>}
      <SettingRow label="Reset" description="Throw away everything in the sandbox and copy this company into it again.">
        <div className="flex flex-wrap gap-2">{recordChoice}<Button size="sm" variant="outline" disabled={busy} onClick={() => { if (window.confirm("Reset the sandbox? Everything done in it is replaced with a fresh copy.")) void reset(); }}><RotateCcw />Reset</Button></div>
      </SettingRow>
      <SettingRow label="Delete" description="Nobody can open it any more and its records are removed. This company is not touched.">
        <Button size="sm" variant="destructive" disabled={busy} onClick={() => { if (window.confirm(`Delete “${box.name}”? It cannot be brought back.`)) void act("/business/sandbox", "DELETE", "Sandbox deleted."); }}><Trash2 />Delete sandbox</Button>
      </SettingRow>
    </div> : <div className="flex flex-col gap-3">
      <SettingRow label="Records to copy" description="A sample is the newest few hundred leads, customers, deals and so on, with what they point at. All copies everything.">{recordChoice}</SettingRow>
      <div><Button size="sm" disabled={busy} onClick={() => void act("/business/sandbox", "POST", "Creating the sandbox. It appears in your company switcher; it is ready when the copy shows done.", { records })}>{busy ? <Loader2 className="animate-spin" /> : <FlaskConical />}Create sandbox</Button></div>
      <p className="text-[11px] text-muted-foreground">Owners of this company become owners of the sandbox. Sign-in keys and channel connections are not copied.</p>
    </div>}
  </SectionCard>;
}
