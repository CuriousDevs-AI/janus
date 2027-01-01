"use client";
import { PageHeader } from "@/components/shared/page-header";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowRight, ChevronDown, ChevronUp, Eye, EyeOff, GripVertical, Monitor, Moon, Palette, PanelLeft, Pencil, Plus, Power, RefreshCw, Settings2, Sparkles, Sun, Type } from "lucide-react";
import { toast } from "sonner";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { PrismColorPicker } from "@/components/shared/prism-color-picker";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { workspaceDefinitions, type WorkspaceId } from "@/lib/workspace-config";
import { getNavSectionsForWorkspace, type NavSection } from "@/lib/nav-config";
import { api, message } from "@/lib/api/client";
import { useApi as apiUse } from "@/lib/api/use-api";
import { scoped } from "@/lib/company/company";
import { applyAppearance, clearAppearance, loadAndApplyAppearance } from "@/lib/appearance";
import { CompanyProfile } from "@/components/business/company-profile";
import { can } from "@/lib/permissions";
import { formatCurrencyINR } from "@/lib/utils";
import { LiveBusinessOverview } from "@/components/business/business-overview";
import { HIDDEN_FOR_ROLE, inr, usePortfolioApi, type PortfolioPeriodKey, type PortfolioSummary } from "@/features/portfolio";
import { LiveDataExport } from "@/components/business/company-settings";
import { NotificationDefaults } from "@/components/business/notification-defaults";
import { EmailTrackingSettings } from "@/components/crm/email-tracking";
import { useSession } from "@/components/auth/session-provider";
import { UpgradeAction } from "@/components/shared/plan-lock";
import { useWorkspace } from "@/components/layout/workspace-context";


/** Business Settings, one tab each. Company Profile has its own menu item (view=profile), and who
 * can get in lives on Sign-in & security, so neither is repeated here. */
const SETTINGS_SECTIONS = [["structure", "Organization Structure"], ["notifications", "Notification Defaults"], ["data", "Export Your Data"]];

export function WorkspaceSection() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const view = searchParams.get("view");
  const requested = searchParams.get("section");
  // Older links: the Organization Profile is now part of Company Profile; Administration and
  // billing moved to their own pages.
  const section = SETTINGS_SECTIONS.some(([value]) => value === requested) ? requested! : "structure";
  // Older links: the profile tab became its own page, Access & Security moved to Sign-in &
  // security, Administration and billing moved to their own pages.
  const oldProfile = view === "settings" && (requested === "profile" || requested === "org-profile");
  const oldSecurity = view === "settings" && requested === "security";
  const oldBilling = view === "settings" && requested === "billing";
  React.useEffect(() => {
    if (view === "administration") router.replace(requested === "profile" ? "/account?tab=profile&workspace=business" : "/settings?tab=workspace&view=profile&workspace=business");
    else if (oldProfile) router.replace("/settings?tab=workspace&view=profile&workspace=business");
    else if (oldSecurity) router.replace("/business/security?workspace=business");
    else if (oldBilling) router.replace("/business/billing?workspace=business");
  }, [view, requested, router, oldProfile, oldSecurity, oldBilling]);

  if (view === "overview") return <BusinessOverviewPanel />;
  if (view === "workspaces") return <WorkspacesPanel />;
  if (view === "profile") return <CompanyProfile />;
  if (view === "administration" || oldProfile || oldSecurity || oldBilling) return null;

  const open = (value: string) => router.replace(`/settings?tab=workspace&view=settings&section=${value}&workspace=business`, { scroll: false });
  return (
    <div className="flex flex-col gap-5">
      <SectionTabs items={SETTINGS_SECTIONS} value={section} onChange={open} />
      <main className="min-w-0">
          {section === "structure" && <SectionCard title="Organization structure" description="The company's departments and who heads them, kept in HR & People."><RealStructure /></SectionCard>}
          {section === "notifications" && <SectionCard title="CRM notification defaults" description="What everyone in this company hears about their leads, quotes and chats, and where, until they choose otherwise."><NotificationDefaults /></SectionCard>}
          {section === "notifications" && <SectionCard className="mt-5" title="Email open and click tracking" description="Whether emails to customers show when they were opened and which links were clicked."><EmailTrackingSettings /></SectionCard>}
          {section === "data" && <SectionCard title="Export your records" description="Everything your business keeps in Janus, as spreadsheets you own."><LiveDataExport /></SectionCard>}
      </main>
    </div>
  );
}

function BusinessOverviewPanel() {
  const session = useSession();
  // The menu, this page and /business/reports/summary all use reports:read; the company's own
  // figures beside it come from /portfolio/summary for this company only, which needs portfolio:read.
  const canView = can(session, "reports:read");
  const canReadFigures = canView && can(session, "portfolio:read");
  // pipelineValue is null, and dealValueHidden true, where the asker's CRM role hides deal value.
  const live = apiUse<{ leads: number; openDeals: number; wonDeals: number; pipelineValue: string | null; dealValueHidden?: boolean; unavailable: string[] }>(canView ? "/business/reports/summary" : null);
  const data = live.data;
  const loading = live.loading;
  const error = live.error;
  const leads = data?.leads ?? 0;
  const openDeals = data?.openDeals ?? 0;
  const pipelineAmount = Number(data?.pipelineValue);
  const pipeline = data?.dealValueHidden ? HIDDEN_FOR_ROLE : data?.pipelineValue != null && Number.isFinite(pipelineAmount) ? formatCurrencyINR(pipelineAmount, false) : "—";
  const unavailable = loading ? "Reading your records…" : error ? "CRM summary is unavailable right now." : null;

  const [periodKey, setPeriodKey] = React.useState<PortfolioPeriodKey>("month");
  const figures = usePortfolioApi<PortfolioSummary>(canReadFigures ? `/portfolio/summary?period=${periodKey}&company=current` : null, { keepPrevious: true });
  const shown = figures.data;
  const mine = shown?.companies.find((item) => item.current);
  const top = mine?.attention[0];
  if (!canView) return (
    <div className="flex flex-col gap-6">
      <PageHeader className="-mx-6" title="Business Overview" description="This view is for the Owner and people whose role includes reports. Ask the Owner if you need it." />
    </div>
  );
  return (
    <div className="flex flex-col gap-6">
      <PageHeader className="-mx-6 mb-0" title="Business Overview" description="How the business is doing this period, from every workspace it runs."
        actions={<Button size="sm" variant="secondary" onClick={() => (mine ? figures.reload() : window.location.reload())}><RefreshCw className="size-3.5" />Refresh</Button>} />

      <section className="flex flex-col justify-between gap-4 rounded-xl border border-border bg-surface p-5 sm:flex-row sm:items-center">
        <div className="flex min-w-0 items-start gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent-muted text-accent"><CuriousdevsLogo className="size-4" /></span>
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Janus brief</p>
            <p className="mt-1 text-sm leading-6 text-foreground">{mine ? `${mine.attention.length ? `${mine.attention.length} ${mine.attention.length === 1 ? "thing needs" : "things need"} you. First: ${top?.text}.` : "Nothing needs you right now."} ${mine.crm.openDeals ? `${mine.crm.openDeals} open deal${mine.crm.openDeals === 1 ? "" : "s"}${mine.dealValueHidden ? "" : ` worth ${inr(Number(mine.crm.pipelineValue))}`} in the pipeline.` : "No open deals in the pipeline."}` : unavailable ?? `You have ${leads} captured lead${leads === 1 ? "" : "s"} and ${openDeals} active deal${openDeals === 1 ? "" : "s"}${data?.dealValueHidden ? "" : `, with ${pipeline} in open pipeline`}.`}</p>
          </div>
        </div>
        <Link href="/ai?workspace=business" className="shrink-0 text-sm font-medium text-accent hover:underline">Ask Janus →</Link>
      </section>

      {mine && shown ? <LiveBusinessOverview company={mine} period={shown.period} onPeriod={setPeriodKey} onReload={figures.reload} stale={figures.stale} /> : figures.loading ? <OverviewSkeleton /> : <div className="grid gap-3 sm:grid-cols-3">
        <OverviewKpi label="Leads" value={loading || error ? "—" : String(leads)} detail="Captured leads" />
        <OverviewKpi label="Open deals" value={loading || error ? "—" : String(openDeals)} detail="Active deals" />
        <OverviewKpi label="Pipeline" value={loading || error ? "—" : pipeline} detail="Open CRM pipeline" />
      </div>}
    </div>
  );
}

function OverviewSkeleton() {
  return <div className="flex flex-col gap-6" role="status" aria-label="Reading your records">
    <div className="h-24 animate-pulse rounded-xl border border-border bg-surface" />
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{[0, 1, 2, 3].map((item) => <div key={item} className="h-[104px] animate-pulse rounded-lg border border-border bg-surface" />)}</div>
    <div className="h-64 animate-pulse rounded-xl border border-border bg-surface" />
  </div>;
}

function OverviewKpi({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="rounded-xl border border-border bg-surface p-4"><p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p><p className="mt-2 text-2xl font-semibold tabular-nums text-foreground">{value}</p><p className="mt-1 text-xs text-muted-foreground">{detail}</p></div>;
}

function UnavailableMessage({ text }: { text: string }) { return <div className="rounded-md border border-dashed border-border px-4 py-5 text-sm text-muted-foreground">{text}</div>; }

type SidebarPrefs = Record<string, { hidden?: string[]; sectionOrder?: string[]; collapsed?: string[] }>;
function readSidebarPrefs(): SidebarPrefs { try { return JSON.parse(window.localStorage.getItem(scoped("janus.sidebar.prefs")) ?? "{}"); } catch { return {}; } }
function saveSidebarPrefs(prefs: SidebarPrefs) { try { window.localStorage.setItem(scoped("janus.sidebar.prefs"), JSON.stringify(prefs)); } catch {} window.dispatchEvent(new Event("janus:sidebar-prefs")); }

function WorkspacesPanel() {
  const { workspaceId: currentWorkspaceId } = useWorkspace();
  const searchParams = useSearchParams();
  const session = useSession();
  const manages = can(session, "workspaces:manage");
  // The plan that includes a workspace this company's plan does not (null when it is included).
  const planFor = (id: string) => session.locked?.[id.replaceAll("-", "_")] ?? null;
  // The sidebar's "Create workspace" opens this with create=1; a workspace can also be named.
  const activate = searchParams.get("activate");
  const createAsked = searchParams.get("create") === "1";
  const activationDefinition = workspaceDefinitions.find((workspace) => workspace.id === activate && workspace.id !== "business" && workspace.id !== "portfolio");
  const [createOpen, setCreateOpen] = React.useState(Boolean(activationDefinition));
  const [workspaceName, setWorkspaceName] = React.useState(activationDefinition?.name ?? "");
  const [workspaceType, setWorkspaceType] = React.useState(activationDefinition?.id ?? "");
  const [records, setRecords] = React.useState<WorkspaceRecord[] | null>(null);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [settingsFor, setSettingsFor] = React.useState<string | null>(null);
  const [deactivateTarget, setDeactivateTarget] = React.useState<string | null>(null);
  const departments = workspaceDefinitions.filter((workspace) => workspace.id !== "business" && workspace.id !== "portfolio");
  const recordFor = (id: string) => records?.find((item) => item.type === id.replaceAll("-", "_"));
  const isOn = (workspace: (typeof departments)[number]) => workspace.id === "team-chat" || (records === null ? workspace.status === "active" : recordFor(workspace.id)?.status === "active");
  const ready = records !== null || Boolean(loadError);
  const created = ready ? departments.filter(isOn) : [];
  const available = ready ? departments.filter((workspace) => !isOn(workspace)) : [];

  const askedOnce = React.useRef(false);
  const load = React.useCallback(() => {
    // One request: each workspace comes with who can open it and who runs it (no call per workspace).
    api<WorkspaceRecord[]>(`/workspaces${manages ? "?include=all" : ""}`)
      .then((items) => {
        setRecords(items);
        setLoadError(null);
        if (createAsked && !askedOnce.current) {
          askedOnce.current = true;
          const first = workspaceDefinitions.find((workspace) => !["business", "portfolio", "team-chat"].includes(workspace.id) && items.find((item) => item.type === workspace.id.replaceAll("-", "_"))?.status !== "active");
          if (first) { setWorkspaceType(first.id); setWorkspaceName(first.name); setCreateOpen(true); }
        }
      })
      .catch((error) => setLoadError(message(error)));
  }, [manages, createAsked]);
  React.useEffect(() => { load(); }, [load]);

  function staffing(workspaceId: string) {
    const reach = recordFor(workspaceId)?.access;
    if (!reach) return undefined;
    const names = reach.managers.join(", ");
    const more = reach.managerCount - reach.managers.length;
    return {
      text: `${reach.people} ${reach.people === 1 ? "person can" : "people can"} open it · ${reach.managerCount ? `run by ${names}${more > 0 ? ` and ${more} more` : ""}` : "nobody runs it but the Owner"}`,
      warn: reach.managerCount === 0,
    };
  }
  function openActivate(id?: string) {
    const definition = departments.find((workspace) => workspace.id === (id ?? available[0]?.id));
    setWorkspaceType(definition?.id ?? "");
    setWorkspaceName(recordFor(definition?.id ?? "")?.name ?? definition?.name ?? "");
    setCreateOpen(true);
  }

  async function deactivateWorkspace(id: string) {
    const record = recordFor(id);
    if (!record) return;
    setSaving(true);
    try {
      await api(`/workspaces/${record.id}/deactivate`, { method: "POST" });
      setDeactivateTarget(null);
      toast.success(`${record.name} is switched off. Its records are kept.`);
      load();
      window.dispatchEvent(new Event("janus:setup-changed"));
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  const deactivateDef = deactivateTarget ? departments.find((w) => w.id === deactivateTarget) : null;

  if (!manages) return <SectionCard title="Workspaces" description="Switching workspaces on and off is for the Owner and admins."><p className="text-sm text-muted-foreground">Your role does not include managing workspaces. Ask the Owner if a department needs one.</p></SectionCard>;

  return (
    <div className="flex flex-col gap-5">
      <PageHeader className="-mx-6 mb-0" title="Workspaces" description={<>The departments this business runs in Janus. Who can open each one comes from their role and any extra access given in People &amp; Access.</>}
        actions={available.length > 0 ? <Button size="sm" onClick={() => openActivate()}><Plus className="size-3.5" />Activate workspace</Button> : undefined} />

      <div className="grid gap-3 sm:grid-cols-2">
        <WorkspaceMetric label="Active workspaces" value={ready ? String(created.length) : "—"} detail={ready && created.some((workspace) => staffing(workspace.id)?.warn) ? `${created.filter((workspace) => staffing(workspace.id)?.warn).length} run by nobody but the Owner` : "Switched on for this business"} />
        <WorkspaceMetric label="Available to activate" value={ready ? String(available.length) : "—"} detail="Department workspaces" />
      </div>

      <SectionCard title="Active workspaces" description="Switched on for this business. Open one to work in it." action={<Link href="/audit?area=settings&workspace=business" className="text-xs font-medium text-accent hover:underline">History of changes</Link>}>
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
          {!ready && <p className="text-sm text-muted-foreground">Loading workspaces…</p>}
          {created.map((workspace) => {
            const team = staffing(workspace.id);
            const wsName = recordFor(workspace.id)?.name || workspace.name;
            const wsDesc = recordFor(workspace.id)?.description || workspace.description;
            return <div key={workspace.id} className="group flex flex-col gap-3 border border-border bg-surface px-4 py-4 lg:flex-row lg:items-center" style={{ borderLeft: "3px solid var(--accent)" }}>
              <span className="flex min-w-0 flex-1 flex-col gap-1">
                <span className="flex items-center gap-2 text-sm font-medium text-foreground">{wsName}<Badge variant="success">Active</Badge></span>
                <span className="text-xs text-muted-foreground">{wsDesc}</span>
                {team && <span className={`text-xs ${team.warn ? "text-warning" : "text-muted-foreground"}`}>{team.text}</span>}
                {/* Each workspace's own setup lives inside it, once; this panel only switches it on and off. */}
                {workspace.id === "crm-sales" && <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
                  <span className="text-muted-foreground">Opens CRM &amp; Sales:</span>
                  <Link href="/crm?workspace=crm-sales" className="text-accent hover:underline">Pipeline, assignment &amp; CRM members</Link>
                  <Link href="/quotes/settings?workspace=crm-sales" className="text-accent hover:underline">Quote settings</Link>
                  <Link href="/custom-fields?workspace=crm-sales" className="text-accent hover:underline">Custom fields</Link>
                  <Link href="/lead-sources?workspace=crm-sales" className="text-accent hover:underline">Lead sources</Link>
                </span>}
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <Button size="sm" variant="outline" onClick={() => setSettingsFor(workspace.id)} className="gap-1.5 text-muted-foreground hover:text-foreground" title="Your own sidebar and look for this workspace, in this browser"><Pencil className="size-3" />My view</Button>
                {workspace.id !== "team-chat" && <Button size="sm" variant="outline" onClick={() => setDeactivateTarget(workspace.id)} title="Switch off" aria-label={`Switch off ${wsName}`} className="text-muted-foreground hover:text-warning"><Power className="size-3.5" /></Button>}
                {recordFor(workspace.id)?.access?.canOpen !== false && <Link href={workspace.id === "crm-sales" ? "/dashboard?workspace=crm-sales" : workspace.id === "team-chat" ? "/team?workspace=team-chat" : `/workspace/${workspace.id}?workspace=${workspace.id}`}><Button size="sm">Open {wsName}<ArrowRight className="ml-1 size-3" /></Button></Link>}
              </div>
            </div>;
          })}
        </div>
        {created.some((workspace) => staffing(workspace.id)?.warn) && <p className="mt-3 text-xs text-muted-foreground">A workspace nobody runs leaves its approvals and follow-ups to you. Give someone a role that runs it, or extra access to it, in <Link href="/settings?tab=team&workspace=business" className="text-accent hover:underline">People &amp; Access</Link>.</p>}
        {loadError && <div className="mt-3 border border-warning/40 bg-warning-muted px-3 py-2 text-xs text-warning">The workspace list could not be loaded: {loadError} Showing the usual workspaces.</div>}
      </SectionCard>

      {ready && available.length > 0 && <SectionCard title="Available workspaces" description="Switch on a department when you are ready. A workspace switched off before comes back with all its records.">
        <div className="grid gap-3 sm:grid-cols-2">
          {available.map((workspace) => {
            const before = recordFor(workspace.id);
            const plan = planFor(workspace.id);
            return <div key={workspace.id} className="flex min-w-0 flex-wrap items-center gap-3 border border-dashed border-border bg-surface px-4 py-3">
              <span className="flex size-9 shrink-0 items-center justify-center bg-accent-muted text-accent"><Plus className="size-4" /></span>
              <span className="min-w-0 flex-1"><span className="block text-sm font-medium text-foreground">{before?.name ?? workspace.name}{before && <Badge variant="neutral" className="ml-2">Switched off</Badge>}</span><span className="mt-1 block text-xs text-muted-foreground">{before ? "Its records are kept; switching it on brings them back and its workflows run again." : workspace.description}</span></span>
              {plan ? <span className="flex shrink-0 flex-col items-end gap-1"><Badge variant="neutral">{plan} plan</Badge><UpgradeAction plan={plan} /></span> : <Button size="sm" variant="outline" onClick={() => openActivate(workspace.id)} className="gap-1.5"><Plus className="size-3" />{before ? "Switch on" : "Activate"}</Button>}
            </div>;
          })}
        </div>
      </SectionCard>}

      {/* Activate workspace dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
              <DialogTitle>Activate workspace</DialogTitle>
            <DialogDescription>
              Switch on a department for this business. Its records stay in it. People whose role includes it, or who are given access to it in People &amp; Access, can open it.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="workspace-name" className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Workspace name
            </label>
            <Input
              id="workspace-name"
              value={workspaceName}
              onChange={(event) => setWorkspaceName(event.target.value)}
              placeholder="e.g. Customer Support"
              autoFocus
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="workspace-type" className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Workspace type</label>
            <Select value={workspaceType} onValueChange={(value) => { if (!workspaceName.trim() || departments.some((workspace) => workspace.name === workspaceName)) setWorkspaceName(departments.find((workspace) => workspace.id === value)?.name ?? ""); setWorkspaceType(value); }}>
              <SelectTrigger id="workspace-type"><SelectValue /></SelectTrigger>
              <SelectContent>
                {available.filter((workspace) => !planFor(workspace.id)).map((workspace) => <SelectItem key={workspace.id} value={workspace.id}>{workspace.name}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setCreateOpen(false)}>Cancel</Button>
            <Button
              disabled={!workspaceName.trim() || !workspaceType || saving}
              onClick={async () => {
                setSaving(true);
                try {
                  await api<WorkspaceRecord>("/workspaces", {
                    method: "POST",
                    body: JSON.stringify({ type: workspaceType.replaceAll("-", "_"), name: workspaceName.trim() }),
                  });
                  setWorkspaceName("");
                  setCreateOpen(false);
                  toast.success("Workspace switched on");
                  load();
                  window.dispatchEvent(new Event("janus:setup-changed"));
                } catch (error) {
                  toast.error(message(error));
                } finally {
                  setSaving(false);
                }
              }}
            >
              {saving ? "Activating…" : "Activate workspace"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Deactivate confirmation: every line here is what the server does. */}
      <Dialog open={Boolean(deactivateTarget)} onOpenChange={(open) => !open && setDeactivateTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Switch off {deactivateDef?.name ?? "workspace"}</DialogTitle>
            <DialogDescription>Nothing is deleted. You can switch it on again at any time from this page.</DialogDescription>
          </DialogHeader>
          <div className="border border-warning/40 bg-warning-muted p-3 text-xs text-warning">
            <p className="font-medium">While it is off:</p>
            <ul className="mt-1.5 list-inside list-disc space-y-1">
              <li>Nobody can open it or read its records, the Owner included</li>
              <li>Its workflows do not run; runs already waiting carry on when it is back</li>
              <li>All its records, files and history are kept as they are</li>
            </ul>
          </div>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setDeactivateTarget(null)}>Cancel</Button>
            <Button variant="destructive" disabled={saving} onClick={() => deactivateTarget && void deactivateWorkspace(deactivateTarget)}>
              {saving ? "Switching off…" : "Switch off workspace"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {settingsFor && <WorkspaceSettingsDialog workspaceId={settingsFor as WorkspaceId} name={recordFor(settingsFor)?.name || departments.find((w) => w.id === settingsFor)?.name || settingsFor} onClose={() => { setSettingsFor(null); loadAndApplyAppearance(currentWorkspaceId); }} />}
    </div>
  );
}

type AppearancePrefs = {
  accentColor?: string;
  sidebarBg?: string;
  fontScale?: string;
  borderRadius?: string;
  sidebarWidth?: string;
  iconStyle?: string;
  colorTheme?: string;
  themeMode?: string;
  fontFamily?: string;
  contentDensity?: string;
  sidebarPosition?: string;
  reduceMotion?: boolean;
  highContrast?: boolean;
  focusIndicators?: string;
  autoCollapseSidebar?: string;
  showRecentItems?: boolean;
  confirmBeforeDelete?: boolean;
  keyboardShortcuts?: boolean;
};
function readAppearancePrefs(wsId: string): AppearancePrefs { try { return JSON.parse(window.localStorage.getItem(scoped(`janus.ws.${wsId}.appearance`)) ?? "{}"); } catch { return {}; } }
function saveAppearancePrefs(wsId: string, prefs: AppearancePrefs) { try { window.localStorage.setItem(scoped(`janus.ws.${wsId}.appearance`), JSON.stringify(prefs)); } catch {} }


const COLOR_THEMES: Array<{ id: string; name: string; accent: string; sidebarBg: string; desc: string }> = [
  { id: "default", name: "Janus Default", accent: "#2563eb", sidebarBg: "#ffffff", desc: "Clean blue on white — the standard Janus look." },
  { id: "ocean", name: "Ocean", accent: "#0ea5e9", sidebarBg: "#f0f9ff", desc: "Light sky tones for a calm, airy feel." },
  { id: "forest", name: "Forest", accent: "#16a34a", sidebarBg: "#f0fdf4", desc: "Green accents for growth-focused teams." },
  { id: "sunset", name: "Sunset", accent: "#ea580c", sidebarBg: "#fff7ed", desc: "Warm orange for energy and urgency." },
  { id: "violet", name: "Violet", accent: "#7c3aed", sidebarBg: "#faf5ff", desc: "Purple tones for creative workspaces." },
  { id: "rose", name: "Rose", accent: "#e11d48", sidebarBg: "#fff1f2", desc: "Bold pink for HR and people teams." },
  { id: "slate", name: "Slate", accent: "#475569", sidebarBg: "#f8fafc", desc: "Neutral grey for a professional, minimal look." },
  { id: "midnight", name: "Midnight", accent: "#6366f1", sidebarBg: "#1e1b4b", desc: "Dark sidebar with indigo accent — enterprise feel." },
  { id: "charcoal", name: "Charcoal", accent: "#2563eb", sidebarBg: "#18181b", desc: "Dark sidebar, blue accents — developer-friendly." },
  { id: "custom", name: "Custom", accent: "", sidebarBg: "", desc: "Pick your own accent and sidebar colors." },
];

const ACCENT_SWATCHES = ["#2563eb", "#0ea5e9", "#16a34a", "#ea580c", "#7c3aed", "#e11d48", "#475569", "#6366f1", "#0d9488", "#d97706", "#db2777", "#4f46e5"];
const SIDEBAR_BG_SWATCHES = ["#ffffff", "#f8fafc", "#f7f5f1", "#f0f9ff", "#f0fdf4", "#fff7ed", "#faf5ff", "#fff1f2", "#fefce8", "#1e1b4b", "#18181b", "#1e293b"];


function WorkspaceSettingsDialog({ workspaceId, name, onClose }: { workspaceId: WorkspaceId; name: string; onClose: () => void }) {
  const navSections = React.useMemo(() => {
    try { return getNavSectionsForWorkspace(workspaceId); } catch { return []; }
  }, [workspaceId]);

  const [prefs, setPrefs] = React.useState(() => readSidebarPrefs());
  const wsPrefs = prefs[workspaceId] ?? {};
  const hiddenItems = wsPrefs.hidden ?? [];
  const collapsedSections = wsPrefs.collapsed ?? [];
  const [tab, setTab] = React.useState<"sidebar" | "appearance">("sidebar");

  // Appearance
  const [appearance, setAppearance] = React.useState(() => readAppearancePrefs(workspaceId));
  const selectedTheme = COLOR_THEMES.find((t) => t.id === (appearance.colorTheme ?? "default")) ?? COLOR_THEMES[0];

  function updatePrefs(update: Partial<typeof wsPrefs>) {
    const next = { ...prefs, [workspaceId]: { ...wsPrefs, ...update } };
    setPrefs(next);
    saveSidebarPrefs(next);
  }

  function updateAppearance(update: Partial<AppearancePrefs>) {
    const next = { ...appearance, ...update };
    setAppearance(next);
    saveAppearancePrefs(workspaceId, next);
    applyAppearance(next);
  }

  function selectTheme(themeId: string) {
    const theme = COLOR_THEMES.find((t) => t.id === themeId);
    if (!theme || themeId === "custom") { updateAppearance({ colorTheme: "custom" }); return; }
    updateAppearance({ colorTheme: themeId, accentColor: theme.accent, sidebarBg: theme.sidebarBg });
  }

  function toggleItem(href: string) {
    const next = hiddenItems.includes(href) ? hiddenItems.filter((h) => h !== href) : [...hiddenItems, href];
    updatePrefs({ hidden: next });
  }

  function toggleSection(title: string) {
    const next = collapsedSections.includes(title) ? collapsedSections.filter((t) => t !== title) : [...collapsedSections, title];
    updatePrefs({ collapsed: next });
  }

  function moveSectionUp(index: number) {
    if (index <= 0) return;
    const order = wsPrefs.sectionOrder ?? navSections.map((s) => s.title);
    const next = [...order];
    [next[index - 1], next[index]] = [next[index], next[index - 1]];
    updatePrefs({ sectionOrder: next });
  }

  function moveSectionDown(index: number) {
    const order = wsPrefs.sectionOrder ?? navSections.map((s) => s.title);
    if (index >= order.length - 1) return;
    const next = [...order];
    [next[index], next[index + 1]] = [next[index + 1], next[index]];
    updatePrefs({ sectionOrder: next });
  }

  function resetAll() {
    const next = { ...prefs };
    delete next[workspaceId];
    setPrefs(next);
    saveSidebarPrefs(next);
    try {
      window.localStorage.removeItem(scoped(`janus.ws.${workspaceId}.appearance`));
      window.localStorage.removeItem(scoped(`janus.ws.${workspaceId}.favorites`));
    } catch {}
    setAppearance({});
    clearAppearance();
    toast.success("All settings reset to defaults");
  }

  const sectionOrder = wsPrefs.sectionOrder ?? navSections.map((s) => s.title);
  const orderedSections = sectionOrder.map((title) => navSections.find((s) => s.title === title)).filter((s): s is NavSection => Boolean(s));
  const unordered = navSections.filter((s) => !sectionOrder.includes(s.title));
  const allSections = [...orderedSections, ...unordered];

  const tabIcons = { sidebar: PanelLeft, appearance: Palette } as const;
  const tabs = [["sidebar", "Sidebar"], ["appearance", "Appearance"]] as const;

  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle><Settings2 className="mr-2 inline size-4" />Your view of {name}</DialogTitle>
        <DialogDescription>Your own sidebar and look for this workspace, kept in this browser only. Nobody else sees these changes.</DialogDescription>
      </DialogHeader>

      <div className="flex gap-1 overflow-x-auto rounded-lg border border-border bg-surface-2 p-1" role="tablist">
        {tabs.map(([key, label]) => { const TabIcon = tabIcons[key]; return <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)} className={`flex items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1.5 text-xs transition-all ${tab === key ? "bg-surface font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-surface/70 hover:text-foreground"}`}><TabIcon className="size-3.5" />{label}</button>; })}
      </div>

      {/* ─── SIDEBAR TAB ─── */}
      {tab === "sidebar" && <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between">
          <div><p className="text-xs font-medium text-foreground">Navigation sections</p><p className="text-[11px] text-muted-foreground">Reorder sections, show/hide items, and star your favorites. Changes apply to your sidebar only.</p></div>
          <Button size="sm" variant="outline" onClick={resetAll} className="gap-1.5 text-[11px] text-muted-foreground hover:text-foreground"><RefreshCw className="size-3" />Reset</Button>
        </div>


        {allSections.map((section, sectionIndex) => {
          const isCollapsed = collapsedSections.includes(section.title);
          const visibleCount = section.items.filter((item) => !hiddenItems.includes(item.href)).length;
          return <div key={section.title} className="rounded-lg border border-border bg-surface">
            <div className="flex items-center gap-2 border-b border-border/60 px-3 py-2">
              <GripVertical className="size-3.5 text-muted-foreground/50" />
              <span className="flex-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</span>
              <span className="text-[10px] text-muted-foreground">{visibleCount}/{section.items.length}</span>
              <div className="flex gap-0.5">
                <button type="button" onClick={() => moveSectionUp(sectionIndex)} disabled={sectionIndex === 0} className="rounded p-0.5 text-muted-foreground hover:bg-surface-2 disabled:opacity-30"><ChevronUp className="size-3.5" /></button>
                <button type="button" onClick={() => moveSectionDown(sectionIndex)} disabled={sectionIndex === allSections.length - 1} className="rounded p-0.5 text-muted-foreground hover:bg-surface-2 disabled:opacity-30"><ChevronDown className="size-3.5" /></button>
                <button type="button" onClick={() => toggleSection(section.title)} className="rounded p-0.5 text-muted-foreground hover:bg-surface-2">{isCollapsed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}</button>
              </div>
            </div>
            {!isCollapsed && <div className="divide-y divide-border/40">
              {section.items.map((item) => {
                const hidden = hiddenItems.includes(item.href);
                const Icon = item.icon;
                return <div key={item.href} className={`flex items-center gap-3 px-3 py-2 ${hidden && !item.essential ? "opacity-40" : ""}`}>
                  <Icon className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="flex-1 text-xs text-foreground">{item.label}{item.essential && <span className="ml-1 text-[10px] text-muted-foreground">(core)</span>}</span>
                  {item.essential ? <Switch checked disabled className="opacity-50" /> : <Switch checked={!hidden} onCheckedChange={() => toggleItem(item.href)} />}
                </div>;
              })}
            </div>}
          </div>;
        })}
      </div>}

      {/* ─── APPEARANCE TAB ─── */}
      {tab === "appearance" && <div className="flex flex-col gap-5">

        {/* Theme mode */}
        <div>
          <p className="mb-1 text-xs font-medium text-foreground">Theme mode</p>
          <p className="mb-3 text-[11px] text-muted-foreground">Choose light, dark or match your system. Each workspace remembers its own mode.</p>
          <div className="grid grid-cols-3 gap-2">
            {([["light", "Light", Sun], ["dark", "Dark", Moon], ["system", "System", Monitor]] as const).map(([mode, label, Icon]) => <button key={mode} type="button" onClick={() => updateAppearance({ themeMode: mode })} className={`flex flex-col items-center gap-2 rounded-lg border p-3 transition-colors ${(appearance.themeMode ?? "light") === mode ? "border-accent-border bg-accent-muted" : "border-border bg-surface hover:bg-surface-2"}`}>
              <Icon className="size-5 text-foreground" />
              <span className="text-xs font-medium">{label}</span>
            </button>)}
          </div>
        </div>

        {/* Color theme */}
        <div>
          <p className="mb-1 text-xs font-medium text-foreground">Color theme</p>
          <p className="mb-3 text-[11px] text-muted-foreground">Choose a preset or define custom accent and sidebar colors. Each workspace can have its own look.</p>
          <div className="grid gap-2 sm:grid-cols-2">
            {COLOR_THEMES.map((theme) => <button key={theme.id} type="button" onClick={() => selectTheme(theme.id)} className={`flex items-start gap-3 rounded-lg border p-3 text-left transition-colors ${selectedTheme.id === theme.id ? "border-accent-border bg-accent-muted" : "border-border bg-surface hover:bg-surface-2"}`}>
              {theme.id !== "custom" ? <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md" style={{ backgroundColor: theme.sidebarBg, border: "1px solid var(--border)" }}><span className="size-3 rounded-full" style={{ backgroundColor: theme.accent }} /></span> : <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md border border-dashed border-border bg-surface"><Sparkles className="size-3 text-muted-foreground" /></span>}
              <span className="min-w-0"><span className="block text-xs font-medium">{theme.name}</span><span className="block text-[10px] text-muted-foreground">{theme.desc}</span></span>
            </button>)}
          </div>
        </div>

        {/* Custom color pickers — prism spectrum */}
        {selectedTheme.id === "custom" && <div className="rounded-lg border border-border bg-surface-2 p-4">
          <p className="mb-4 text-xs font-medium text-foreground">Custom colors</p>
          <div className="flex flex-col gap-5">
            <PrismColorPicker label="Accent color" value={appearance.accentColor ?? "#2563eb"} swatches={ACCENT_SWATCHES} onChange={(color) => updateAppearance({ accentColor: color })} />
            <PrismColorPicker label="Sidebar background" value={appearance.sidebarBg ?? "#ffffff"} swatches={SIDEBAR_BG_SWATCHES} onChange={(color) => updateAppearance({ sidebarBg: color })} />
          </div>
        </div>}

        {/* Typography */}
        <div className="rounded-lg border border-border bg-surface p-4">
          <div className="mb-3 flex items-center gap-2"><Type className="size-3.5 text-accent" /><p className="text-xs font-medium text-foreground">Typography</p></div>
          <div className="flex flex-col gap-1">
            <SettingRow label="Font family" description="The typeface used across this workspace.">
              <Select value={appearance.fontFamily ?? "inter"} onValueChange={(v) => updateAppearance({ fontFamily: v })}>
                <SelectTrigger className="w-36"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="inter">Inter (default)</SelectItem>
                  <SelectItem value="system">System font</SelectItem>
                  <SelectItem value="mono">JetBrains Mono</SelectItem>
                </SelectContent>
              </Select>
            </SettingRow>
            <SettingRow label="Font scale" description="Adjust the base font size across this workspace.">
              <Select value={appearance.fontScale ?? "100"} onValueChange={(v) => updateAppearance({ fontScale: v })}>
                <SelectTrigger className="w-36"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="85">Small (85%)</SelectItem>
                  <SelectItem value="90">Compact (90%)</SelectItem>
                  <SelectItem value="100">Default (100%)</SelectItem>
                  <SelectItem value="110">Large (110%)</SelectItem>
                  <SelectItem value="120">Extra large (120%)</SelectItem>
                </SelectContent>
              </Select>
            </SettingRow>
          </div>
        </div>

        {/* Corners */}
        <div className="rounded-lg border border-border bg-surface p-4">
          <div className="mb-3 flex items-center gap-2"><PanelLeft className="size-3.5 text-accent" /><p className="text-xs font-medium text-foreground">Corners</p></div>
          <div className="flex flex-col gap-1">
            <SettingRow label="Corner roundness" description="Border radius on cards, buttons and inputs.">
              <Select value={appearance.borderRadius ?? "0px"} onValueChange={(v) => updateAppearance({ borderRadius: v })}>
                <SelectTrigger className="w-36"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="0px">Sharp (0px)</SelectItem>
                  <SelectItem value="4px">Subtle (4px)</SelectItem>
                  <SelectItem value="8px">Rounded (8px)</SelectItem>
                  <SelectItem value="12px">Soft (12px)</SelectItem>
                  <SelectItem value="16px">Pill (16px)</SelectItem>
                </SelectContent>
              </Select>
            </SettingRow>
          </div>
        </div>

        {/* Accessibility */}
        <div className="rounded-lg border border-border bg-surface p-4">
          <div className="mb-3 flex items-center gap-2"><Eye className="size-3.5 text-accent" /><p className="text-xs font-medium text-foreground">Accessibility</p></div>
          <div className="flex flex-col gap-1">
            <SettingRow label="Reduce motion" description="Minimize animations and transitions for motion sensitivity.">
              <Switch checked={appearance.reduceMotion ?? false} onCheckedChange={(checked) => updateAppearance({ reduceMotion: checked })} />
            </SettingRow>
            <SettingRow label="High contrast" description="Increase contrast between text and backgrounds.">
              <Switch checked={appearance.highContrast ?? false} onCheckedChange={(checked) => updateAppearance({ highContrast: checked })} />
            </SettingRow>
          </div>
        </div>

        {/* Live preview */}
        <div className="rounded-lg border border-border bg-surface-2 p-3">
          <p className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Live preview</p>
          <div className="flex gap-3 overflow-hidden rounded-md border border-border" style={{ fontSize: `${Number(appearance.fontScale ?? 100) / 100}em` }}>
            <div className="w-[180px] shrink-0 border-r border-border p-2" style={{ backgroundColor: appearance.sidebarBg ?? "#ffffff", borderRadius: appearance.borderRadius ?? "0px" }}>
              <div className="mb-2 h-3 rounded bg-muted-foreground/10" style={{ width: "60%" }} />
              {["Overview", "Leads", "Deals"].map((label) => <div key={label} className="flex items-center gap-1.5 rounded px-1.5 py-1" style={{ borderRadius: appearance.borderRadius ?? "0px" }}>
                <span className="size-2.5 rounded-sm" style={{ backgroundColor: appearance.accentColor ?? "#2563eb" }} />
                <span className="text-[10px]" style={{ color: (appearance.sidebarBg ?? "#ffffff") < "#808080" ? "#e2e8f0" : "#0a1424" }}>{label}</span>
              </div>)}
            </div>
            <div className="flex-1 p-3">
              <div className="mb-2 h-3 rounded bg-muted-foreground/10" style={{ width: "40%" }} />
              <div className="flex gap-2">
                <div className="h-8 flex-1 rounded border border-border bg-surface" style={{ borderRadius: appearance.borderRadius ?? "0px" }} />
                <div className="flex h-8 items-center justify-center rounded px-3 text-[10px] font-medium text-white" style={{ backgroundColor: appearance.accentColor ?? "#2563eb", borderRadius: appearance.borderRadius ?? "0px" }}>Save</div>
              </div>
            </div>
          </div>
        </div>
      </div>}

      <DialogFooter className="flex items-center justify-between border-t border-border pt-4 sm:justify-between">
        <Button size="sm" variant="outline" onClick={resetAll} className="gap-1.5 text-[11px] text-muted-foreground hover:text-foreground"><RefreshCw className="size-3" />Reset everything</Button>
        <Button onClick={onClose}>Done</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

function WorkspaceMetric({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="rounded-lg border border-border bg-surface p-4 shadow-sm transition-shadow hover:shadow-md"><span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span><p className="mt-2 text-2xl font-semibold tabular-nums text-foreground">{value}</p><p className="mt-1 text-xs text-muted-foreground">{detail}</p></div>;
}

type WorkspaceRecord = { id: string; type: string; name: string; description: string; status: string; access?: { people: number; managers: string[]; managerCount: number; canOpen: boolean } };


function SectionTabs({ items, value, onChange }: { items: string[][]; value: string; onChange: (value: string) => void }) {
  return (
    <div className="flex flex-wrap gap-1 rounded-lg border border-border bg-surface-2 p-1" role="tablist">
      {items.map(([itemValue, label]) => (
        <button
          key={itemValue}
          type="button"
          role="tab"
          aria-selected={value === itemValue}
          onClick={() => onChange(itemValue)}
          className={`rounded-md px-3 py-2 text-xs transition-colors ${value === itemValue ? "bg-surface font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-surface/70 hover:text-foreground"}`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

type Structure = { hrOn: boolean; departments: Array<{ id: string; name: string; head: string | null; people: number }>; unplaced: number };

/** Departments are kept in HR & People; this counts them on the server rather than reading every HR record. */
function RealStructure() {
  const live = apiUse<Structure>("/business/structure");
  if (live.loading) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (live.error || !live.data) return <UnavailableMessage text={`Departments could not be read: ${live.error ?? "try again"}`} />;
  const { hrOn, departments, unplaced } = live.data;
  if (!hrOn) return <div className="flex flex-col items-start gap-2"><UnavailableMessage text="Departments are kept in HR & People, which is not switched on for this business." /><Link href="/settings?tab=workspace&view=workspaces&workspace=business&activate=hr-people" className="text-sm font-medium text-accent hover:underline">Switch on HR &amp; People</Link></div>;
  if (departments.length === 0) return <div className="flex flex-col items-start gap-2"><UnavailableMessage text={`No departments yet${unplaced ? `, so the ${unplaced} ${unplaced === 1 ? "person" : "people"} in HR belong to none` : ""}.`} /><Link href="/workspace/hr-people?view=organization&workspace=hr-people" className="text-sm font-medium text-accent hover:underline">Add departments (opens HR &amp; People)</Link></div>;
  return (
    <div className="flex flex-col gap-3">
      <ul className="divide-y divide-border">
        {departments.map((department) => (
          <li key={department.id} className="flex items-center justify-between gap-3 py-3 text-sm">
            <span className="font-medium">{department.name}{department.head ? <span className="font-normal text-muted-foreground"> · head {department.head}</span> : <span className="font-normal text-warning"> · no head</span>}</span>
            <span className="text-muted-foreground">{department.people} {department.people === 1 ? "person" : "people"}</span>
          </li>
        ))}
        {unplaced > 0 && <li className="flex items-center justify-between gap-3 py-3 text-sm"><span className="text-muted-foreground">In no department</span><span className="text-muted-foreground">{unplaced} {unplaced === 1 ? "person" : "people"}</span></li>}
      </ul>
      <Link href="/workspace/hr-people?view=organization&workspace=hr-people" className="text-xs font-medium text-accent hover:underline">Change departments (opens HR &amp; People)</Link>
    </div>
  );
}
