"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Building2, CircleAlert, CircleCheck, Copy, Eye, EyeOff, Loader2, MapPin, Navigation, Pencil, Plus, Star, Trash2, Warehouse } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FieldRow, SectionCard } from "@/components/settings/section-ui";
import { sessionChanged, useSession } from "@/components/auth/session-provider";
import { DATE_FORMATS, NUMBER_LOCALES, currencySymbol, type DateOrder, type NumberLocale } from "@/lib/format";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { GST_STATES, gstinProblem } from "@/lib/gstin";
import { kindNames, locationAddress, useLocationRecords, type LocationRecord } from "@/lib/company-locations";
import { BusinessModelSelect, entityNames, roleNames, type EntityType, type LeaderRole, type PortfolioPersonRecord } from "@/features/portfolio";

/** The company's registration, as GET /organization/profile returns it. */
interface Registration {
  entityType: EntityType | null;
  legalName: string | null;
  cin: string | null;
  pan: string | null;
  tan: string | null;
  epfCode: string | null;
  esiCode: string | null;
  ptState: string | null;
  udyam: string | null;
  incorporatedOn: string | null;
  registeredAddress: string | null;
  website: string | null;
  email: string | null;
  phone: string | null;
  city: string | null;
  state: string | null;
  directors: PortfolioPersonRecord[];
}
interface Profile {
  id: string;
  name: string;
  businessModel: string;
  industry: string;
  companySize: string;
  country: string;
  timezone: string;
  fiscalYearStart: string;
  businessHours: { start: string; end: string };
  dateFormat: DateOrder;
  defaultLanguage: NumberLocale;
  /** Shown, not chosen: the books, GST and payroll are kept in rupees. */
  currency: string;
  registration: Registration | null;
  gstin: string | null;
  missing: string[];
  canEdit: boolean;
  canRename: boolean;
}

const emptyRegistration: Registration = { entityType: null, legalName: null, cin: null, pan: null, tan: null, epfCode: null, esiCode: null, ptState: null, udyam: null, incorporatedOn: null, registeredAddress: null, website: null, email: null, phone: null, city: null, state: null, directors: [] };
const companySizes = ["1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5001+"];
const timezones = ["Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York", "Australia/Sydney", "UTC"];
const fiscalStarts = [["04-01", "April to March"], ["01-01", "January to December"], ["07-01", "July to June"], ["10-01", "October to September"]];
const ptStates = ["AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "GA", "GJ", "HP", "HR", "JH", "JK", "KA", "KL", "LA", "LD", "MH", "ML", "MN", "MP", "MZ", "NL", "OD", "PB", "PY", "RJ", "SK", "TN", "TR", "TS", "UK", "UP", "WB"];
const nativeSelect = "h-9 w-full rounded-md border border-input bg-surface px-2 text-sm text-foreground disabled:opacity-60";
const COMPLIANCE = (id: string) => `/portfolio?view=compliance&company=${id}`;
/** A tax or registration number shown with its middle hidden until someone asks to see it. */
const masked = (value: string) => value.length > 5 ? `${value.slice(0, 3)}${"•".repeat(value.length - 5)}${value.slice(-2)}` : "•".repeat(value.length);

/**
 * The company's one record: who it is, how to reach it, its tax and legal registration, its people,
 * its hours and its locations. The Portfolio reads the same record. Only the Owner changes the
 * name, kind of business, industry and size; whoever manages settings changes the rest.
 */
export function CompanyProfile() {
  const live = useApi<Profile>("/organization/profile");
  if (live.loading && !live.data) return <SectionCard><div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Loading the company profile…</div></SectionCard>;
  if (live.error || !live.data) return <SectionCard title="Company profile"><p className="text-sm text-muted-foreground">{live.error ?? "The company profile could not be read."}</p></SectionCard>;
  return <ProfileForm key={JSON.stringify(live.data)} initial={live.data} onSaved={live.reload} />;
}

type Form = Omit<Profile, "id" | "registration" | "gstin" | "missing" | "canEdit" | "canRename" | "currency"> & { registration: Registration };

function toForm(profile: Profile): Form {
  const { name, businessModel, industry, companySize, country, timezone, fiscalYearStart, businessHours, dateFormat, defaultLanguage } = profile;
  const registration = { ...emptyRegistration, ...(profile.registration ?? {}) };
  return { name, businessModel, industry, companySize, country, timezone, fiscalYearStart, businessHours, dateFormat, defaultLanguage, registration: { ...registration, directors: registration.directors.map((person) => ({ ...person, roles: person.roles?.length ? person.roles : ["director"] })) } };
}

function ProfileForm({ initial, onSaved }: { initial: Profile; onSaved: () => void }) {
  const [form, setForm] = React.useState<Form>(() => toForm(initial));
  const [saving, setSaving] = React.useState(false);
  const [revealed, setRevealed] = React.useState(false);
  const start = React.useMemo(() => JSON.stringify(toForm(initial)), [initial]);
  const dirty = JSON.stringify(form) !== start;
  const editable = initial.canEdit;
  const renames = initial.canRename;
  const reg = form.registration;
  const setReg = (change: Partial<Registration>) => setForm((value) => ({ ...value, registration: { ...value.registration, ...change } }));
  const text = (key: keyof Registration) => (event: React.ChangeEvent<HTMLInputElement>) => setReg({ [key]: event.target.value === "" ? null : event.target.value } as Partial<Registration>);
  const setPerson = (index: number, change: Partial<PortfolioPersonRecord>) => setReg({ directors: reg.directors.map((person, at) => at === index ? { ...person, ...change } : person) });

  const errors: string[] = [];
  if (form.name.trim().length < 2) errors.push("The company's name needs at least two characters.");
  if (reg.pan && !/^[A-Z]{5}[0-9]{4}[A-Z]$/i.test(reg.pan.trim())) errors.push("PAN is five letters, four digits and a letter, like AAPFU0939F.");
  if (reg.tan && !/^[A-Z]{4}[0-9]{5}[A-Z]$/i.test(reg.tan.trim())) errors.push("TAN is four letters, five digits and a letter, like BLRA12345B.");
  if (reg.cin && !/^[A-Z0-9-]{7,21}$/i.test(reg.cin.trim())) errors.push("The CIN or LLPIN has 7 to 21 letters, digits or hyphens.");
  if (reg.email && !/^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/.test(reg.email.trim())) errors.push("The company email is not a valid address.");
  reg.directors.forEach((person) => { if (person.din && !/^[0-9]{8}$/.test(person.din.trim())) errors.push(`${person.name || "A person"}'s DIN must be 8 digits.`); });
  if (form.businessHours.start >= form.businessHours.end && form.businessHours.start && form.businessHours.end) errors.push("Business hours must close after they open.");

  async function save() {
    setSaving(true);
    try {
      const body: Record<string, unknown> = { country: form.country.trim(), timezone: form.timezone, fiscalYearStart: form.fiscalYearStart, businessHours: form.businessHours, dateFormat: form.dateFormat, defaultLanguage: form.defaultLanguage };
      if (renames) Object.assign(body, { name: form.name.trim(), businessModel: form.businessModel, industry: form.industry.trim(), companySize: form.companySize });
      body.registration = { ...reg, directors: reg.directors.filter((person) => person.name.trim()).map((person) => ({ name: person.name.trim(), din: person.din?.trim() || null, roles: person.roles, title: person.title?.trim() || null })) };
      await api("/organization/profile", { method: "PATCH", body: JSON.stringify(body) });
      toast.success("Company profile saved");
      onSaved();
      // The session carries the timezone, date format and number style: re-read it so every page
      // writes dates and numbers the new way.
      window.dispatchEvent(new Event(sessionChanged));
    } catch (error) {
      toast.error(message(error));
    } finally {
      setSaving(false);
    }
  }

  const secret = (key: keyof Registration, label: string, placeholder: string) => <FieldRow label={label}>
    {editable && revealed ? <Input value={(reg[key] as string | null) ?? ""} onChange={text(key)} placeholder={placeholder} className="font-mono uppercase" />
      : <p className={`flex h-9 items-center text-sm ${reg[key] ? "font-mono" : "text-muted-foreground"}`}>{reg[key] ? (revealed ? String(reg[key]) : masked(String(reg[key]))) : "Not added"}</p>}
  </FieldRow>;
  const plain = (key: keyof Registration, label: string, placeholder = "", type = "text") => <FieldRow label={label}><Input type={type} value={(reg[key] as string | null) ?? ""} onChange={text(key)} placeholder={placeholder} disabled={!editable} /></FieldRow>;

  return <div className="flex flex-col gap-5">
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <p className="text-[11px] font-medium uppercase tracking-wide text-accent">Company</p>
        <div className="mt-1 flex flex-wrap items-center gap-2"><h2 className="text-2xl font-semibold tracking-tight">{initial.name}</h2>{editable && (initial.missing.length ? <Badge variant="warning">{initial.missing.length} {initial.missing.length === 1 ? "detail" : "details"} missing</Badge> : <Badge variant="success">Complete</Badge>)}</div>
        <p className="mt-1 max-w-2xl text-sm text-muted-foreground">One record for the company: the Portfolio shows the same details. Its legal details decide which filings Janus tracks and reminds you of.</p>
      </div>
    </div>

    {editable && initial.missing.length > 0 && <SectionCard className="border-warning/40 bg-warning/5">
      <div className="flex items-start gap-3">
        <CircleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">Add these so Janus can tell you which filings are due</p>
          <ul className="mt-2 grid gap-1 text-sm text-muted-foreground">{initial.missing.map((gap) => <li key={gap}>• {gap}</li>)}</ul>
          {initial.missing.some((gap) => gap.startsWith("GSTIN")) && <Button size="sm" variant="outline" className="mt-3" asChild><Link href={COMPLIANCE(initial.id)}>Add the GSTIN — opens Portfolio → Compliance<ArrowRight className="size-3.5" /></Link></Button>}
        </div>
      </div>
    </SectionCard>}

    <SectionCard title="Identity" description="Who the company is. Janus picks the measures it leads with from the kind of business.">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <FieldRow label="Company name"><Input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} disabled={!renames} /></FieldRow>
        <FieldRow label="Kind of business"><fieldset disabled={!renames} className="contents"><BusinessModelSelect className={nativeSelect} value={form.businessModel as never} onChange={(value) => setForm({ ...form, businessModel: value })} /></fieldset></FieldRow>
        <FieldRow label="Industry"><Input value={form.industry} onChange={(event) => setForm({ ...form, industry: event.target.value })} placeholder="e.g. Textiles, Software" disabled={!renames} /></FieldRow>
        <FieldRow label="Company size"><select className={nativeSelect} value={form.companySize} disabled={!renames} onChange={(event) => setForm({ ...form, companySize: event.target.value })}><option value="">Not set</option>{(companySizes.includes(form.companySize) || !form.companySize ? companySizes : [form.companySize, ...companySizes]).map((size) => <option key={size} value={size}>{size.replace(/ employees$/, "")} people</option>)}</select></FieldRow>
      </div>
      {!renames && <p className="mt-3 text-[11px] text-muted-foreground">Only the Owner changes the name, kind of business, industry and size.</p>}
    </SectionCard>

    {initial.registration === null && !editable ? <SectionCard title="Contact, tax and legal"><p className="text-sm text-muted-foreground">These are for people who manage the company&apos;s settings.</p></SectionCard> : <>
      <SectionCard title="Contact & address" description="The company's own contact details and registered address.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          {plain("website", "Website", "https://example.in")}
          {plain("email", "Company email", "accounts@example.in", "email")}
          {plain("phone", "Company phone", "+91 98765 43210")}
          <FieldRow label="Country"><Input value={form.country} onChange={(event) => setForm({ ...form, country: event.target.value })} disabled={!editable} /></FieldRow>
          <div className="sm:col-span-2">{plain("registeredAddress", "Registered address", "Building, street, area")}</div>
          {plain("city", "City")}
          <FieldRow label="State"><select className={nativeSelect} value={reg.state ?? ""} disabled={!editable} onChange={(event) => setReg({ state: event.target.value || null })}><option value="">Not chosen</option>{reg.state && !Object.values(GST_STATES).includes(reg.state) && <option value={reg.state}>{reg.state}</option>}{Object.values(GST_STATES).map((state) => <option key={state} value={state}>{state}</option>)}</select></FieldRow>
        </div>
      </SectionCard>

      <SectionCard title="Tax & legal" description="PAN, TAN and CIN stay hidden until you choose to see them." action={<Button size="sm" variant="secondary" onClick={() => setRevealed((value) => !value)}>{revealed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}{revealed ? "Hide" : editable ? "Show and edit" : "Show"}</Button>}>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FieldRow label="Entity type"><select className={nativeSelect} value={reg.entityType ?? ""} disabled={!editable} onChange={(event) => setReg({ entityType: (event.target.value || null) as EntityType | null })}><option value="">Not chosen</option>{(Object.keys(entityNames) as EntityType[]).map((kind) => <option key={kind} value={kind}>{entityNames[kind]}</option>)}</select></FieldRow>
          {plain("legalName", "Legal name", form.name)}
          {plain("incorporatedOn", "Founded or incorporated", "", "date")}
          {secret("pan", "PAN", "AAPFU0939F")}
          {secret("tan", "TAN", "BLRA12345B")}
          {secret("cin", reg.entityType === "llp" ? "LLPIN" : "CIN", reg.entityType === "llp" ? "AAB-1234" : "U51909KA2020PTC123456")}
          <FieldRow label="GSTIN">
            <p className={`flex h-9 items-center text-sm ${initial.gstin ? "font-mono" : "text-muted-foreground"}`}>{initial.gstin ? (revealed ? initial.gstin : masked(initial.gstin)) : "Not added"}</p>
            <Link href={COMPLIANCE(initial.id)} className="inline-flex items-center gap-1 text-[11px] text-accent hover:underline">Set with the GST returns — opens Portfolio → Compliance<ArrowRight className="size-3" /></Link>
          </FieldRow>
          {plain("udyam", "Udyam (MSME)", "UDYAM-KR-03-0012345")}
          {plain("epfCode", "EPF code")}
          {plain("esiCode", "ESI code")}
          <FieldRow label="Professional tax state"><select className={nativeSelect} value={reg.ptState ?? ""} disabled={!editable} onChange={(event) => setReg({ ptState: event.target.value || null })}><option value="">Not chosen</option>{ptStates.map((code) => <option key={code} value={code}>{code}</option>)}</select></FieldRow>
        </div>
        {editable && initial.missing.length === 0 && <p className="mt-4 flex items-center gap-1.5 text-xs text-muted-foreground"><CircleCheck className="size-3.5 text-success" aria-hidden />Nothing the filings need is missing.</p>}
      </SectionCard>

      <SectionCard title="Founders and directors" description="Tick every role a person holds. Directors are needed for a company's or LLP's own filings.">
        <div className="grid gap-2">
          {reg.directors.length === 0 && <p className="text-sm text-muted-foreground">No founders or directors recorded yet.</p>}
          {reg.directors.map((person, index) => <div key={index} className="grid gap-2 border border-border bg-surface-2 p-2">
            <div className="flex flex-wrap gap-2">
              <Input aria-label="Name" placeholder="Name" className="min-w-[160px] flex-1" value={person.name} disabled={!editable} onChange={(event) => setPerson(index, { name: event.target.value })} />
              <Input aria-label="Title" placeholder="Title, like CEO" className="w-full sm:w-40" value={person.title ?? ""} disabled={!editable} onChange={(event) => setPerson(index, { title: event.target.value })} />
              <Input aria-label="DIN" placeholder="DIN (8 digits)" className="w-full sm:w-36" value={person.din ?? ""} disabled={!editable} onChange={(event) => setPerson(index, { din: event.target.value })} />
              {editable && <Button type="button" size="sm" variant="ghost" aria-label={`Remove ${person.name || "this person"}`} onClick={() => setReg({ directors: reg.directors.filter((_, at) => at !== index) })}><Trash2 className="size-3.5" /></Button>}
            </div>
            <div className="flex flex-wrap gap-4 px-1">{(Object.keys(roleNames) as LeaderRole[]).map((role) => <label key={role} className="flex items-center gap-1.5 text-sm"><input type="checkbox" disabled={!editable} checked={person.roles.includes(role)} onChange={() => setPerson(index, { roles: person.roles.includes(role) ? person.roles.filter((value) => value !== role) : [...person.roles, role] })} />{roleNames[role]}</label>)}</div>
          </div>)}
          {editable && <Button type="button" size="sm" variant="outline" className="w-fit" onClick={() => setReg({ directors: [...reg.directors, { name: "", din: null, roles: reg.directors.length ? ["director"] : ["founder", "director"], title: null }] })}><Plus className="size-3.5" />Add a person</Button>}
        </div>
      </SectionCard>
    </>}

    <SectionCard title="Time, year and hours" description="Reports count the financial year from its first month. Sequences send and automatic tasks fall due within the working hours, in this timezone.">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <FieldRow label="Timezone"><select className={nativeSelect} value={form.timezone} disabled={!editable} onChange={(event) => setForm({ ...form, timezone: event.target.value })}>{(timezones.includes(form.timezone) ? timezones : [form.timezone, ...timezones]).map((zone) => <option key={zone} value={zone}>{zone}</option>)}</select></FieldRow>
        <FieldRow label="Financial year"><select className={nativeSelect} value={form.fiscalYearStart} disabled={!editable} onChange={(event) => setForm({ ...form, fiscalYearStart: event.target.value })}>{fiscalStarts.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></FieldRow>
        <FieldRow label="Opens at"><Input type="time" value={form.businessHours.start} disabled={!editable} onChange={(event) => setForm({ ...form, businessHours: { ...form.businessHours, start: event.target.value } })} /></FieldRow>
        <FieldRow label="Closes at"><Input type="time" value={form.businessHours.end} disabled={!editable} onChange={(event) => setForm({ ...form, businessHours: { ...form.businessHours, end: event.target.value } })} /></FieldRow>
      </div>
    </SectionCard>

    <SectionCard title="Dates and numbers" description="How every page writes dates, times and amounts, for everyone in this company. Times are shown in the timezone above.">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <FieldRow label="Date format"><select className={nativeSelect} value={form.dateFormat} disabled={!editable} onChange={(event) => setForm({ ...form, dateFormat: event.target.value as DateOrder })}>{DATE_FORMATS.map((item) => <option key={item.value} value={item.value}>{item.value} ({item.example})</option>)}</select></FieldRow>
        <FieldRow label="Number style"><select className={nativeSelect} value={form.defaultLanguage} disabled={!editable} onChange={(event) => setForm({ ...form, defaultLanguage: event.target.value as NumberLocale })}>{NUMBER_LOCALES.map((item) => <option key={item.value} value={item.value}>{item.label}: {item.example}</option>)}</select></FieldRow>
        <FieldRow label="Currency"><p className="flex h-9 items-center text-sm">Indian rupee ({currencySymbol(initial.currency)})</p></FieldRow>
      </div>
      <p className="mt-3 text-xs text-muted-foreground">Janus is in English only. The number style sets how numbers are grouped (English (India) groups by lakh and crore) and how dates read; it does not translate the app. Amounts are always in rupees, because the books, GST and payroll are kept in rupees.</p>
    </SectionCard>

    {editable && <div className="sticky bottom-0 z-10 flex flex-col gap-2 border-t border-border bg-background/95 py-3 sm:flex-row sm:items-center sm:justify-end">
      {errors.length > 0 && <ul role="alert" className="grid gap-0.5 text-xs text-danger sm:mr-auto">{errors.map((item) => <li key={item}>{item}</li>)}</ul>}
      {dirty && <Button variant="secondary" disabled={saving} onClick={() => setForm(toForm(initial))}>Discard changes</Button>}
      <Button disabled={!dirty || saving || errors.length > 0} onClick={() => void save()}>{saving ? <><Loader2 className="size-3.5 animate-spin" />Saving…</> : "Save company profile"}</Button>
    </div>}

    <CompanyLocations />
  </div>;
}

const kindIcons: Record<LocationRecord["kind"], React.ReactNode> = {
  office: <Building2 className="size-4" />,
  warehouse: <Warehouse className="size-4" />,
  branch: <Navigation className="size-4" />,
};

/** Offices, warehouses and branches, each with its own GSTIN when it has one. */
export function CompanyLocations() {
  const session = useSession();
  const canEdit = session.permissions.includes("*") || session.permissions.includes("settings:manage");
  const live = useLocationRecords();
  const [editing, setEditing] = React.useState<LocationRecord | "new" | null>(null);
  const [removing, setRemoving] = React.useState<LocationRecord | null>(null);
  const [busy, setBusy] = React.useState(false);
  const items = live.data ?? [];

  async function remove(item: LocationRecord) {
    setBusy(true);
    try {
      await api(`/organization/locations/${item.id}`, { method: "DELETE" });
      toast.success(`${item.name} removed`);
      setRemoving(null);
      live.reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }

  return <>
    <SectionCard title="Locations" description="Offices, warehouses and branches. Operations keeps stock at each one; a branch registered for GST has its own GSTIN." action={canEdit ? <Button size="sm" variant="secondary" onClick={() => setEditing("new")}><Plus className="size-3.5" />Add location</Button> : undefined}>
      {live.loading && !live.data ? <p className="text-sm text-muted-foreground">Loading locations…</p>
        : live.error ? <p className="text-sm text-muted-foreground">{live.error}</p>
        : items.length === 0 ? <div className="border border-dashed border-border px-4 py-6 text-center text-sm text-muted-foreground"><MapPin className="mx-auto mb-2 size-5 text-muted-foreground/50" />No locations yet.{canEdit ? " Add your first office, branch or warehouse." : ""}</div>
        : <ul className="divide-y divide-border">{items.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0">
          <span className="flex size-9 items-center justify-center bg-accent-muted text-accent">{kindIcons[item.kind]}</span>
          <div className="min-w-[180px] flex-1">
            <div className="flex flex-wrap items-center gap-2"><p className="text-sm font-semibold">{item.name}</p><Badge variant="neutral">{kindNames[item.kind]}</Badge>{item.primary && <Badge variant="accent"><Star className="size-3" />Primary</Badge>}{item.gstin && <span className="font-mono text-[11px] text-muted-foreground">GSTIN {item.gstin}</span>}</div>
            <p className="mt-1 text-xs text-muted-foreground">{locationAddress(item) || "No address added"}</p>
          </div>
          <div className="flex items-center gap-1">
            {locationAddress(item) && <Button size="sm" variant="ghost" title="Copy address" aria-label={`Copy the address of ${item.name}`} onClick={() => { void navigator.clipboard.writeText(locationAddress(item)); toast.success("Address copied"); }}><Copy className="size-3.5" /></Button>}
            {canEdit && <Button size="sm" variant="ghost" aria-label={`Edit ${item.name}`} onClick={() => setEditing(item)}><Pencil className="size-3.5" /></Button>}
            {canEdit && <Button size="sm" variant="ghost" aria-label={`Remove ${item.name}`} onClick={() => setRemoving(item)}><Trash2 className="size-3.5" /></Button>}
          </div>
        </li>)}</ul>}
    </SectionCard>
    {editing && <LocationDialog location={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); live.reload(); }} />}
    <Dialog open={Boolean(removing)} onOpenChange={(open) => !open && setRemoving(null)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Remove {removing?.name}?</DialogTitle>
          <DialogDescription>It leaves every list and picker. Stock already recorded there stays on record under its old name in Operations&apos; history; its number is never given to another location.</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="secondary" onClick={() => setRemoving(null)}>Keep it</Button>
          <Button variant="destructive" disabled={busy} onClick={() => removing && void remove(removing)}>{busy ? "Removing…" : "Remove location"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>;
}

function LocationDialog({ location, onClose, onSaved }: { location: LocationRecord | null; onClose: () => void; onSaved: () => void }) {
  const [form, setForm] = React.useState(() => ({
    name: location?.name ?? "",
    kind: location?.kind ?? "office" as LocationRecord["kind"],
    address: location?.address ?? "",
    city: location?.city ?? "",
    stateCode: location?.stateCode ?? "",
    pincode: location?.pincode ?? "",
    gstin: location?.gstin ?? "",
    primary: location?.primary ?? false,
  }));
  const [saving, setSaving] = React.useState(false);
  const gstin = form.gstin.trim().toUpperCase();
  const gstError = gstinProblem(gstin, form.stateCode || null);
  const pinError = form.pincode.trim() && !/^[1-9][0-9]{5}$/.test(form.pincode.trim()) ? "A PIN code is six digits and does not start with 0." : null;

  async function save() {
    setSaving(true);
    try {
      const body = JSON.stringify({ ...form, name: form.name.trim(), stateCode: form.stateCode || (gstin ? gstin.slice(0, 2) : null), gstin: gstin || null, pincode: form.pincode.trim() || null });
      await api(location ? `/organization/locations/${location.id}` : "/organization/locations", { method: location ? "PATCH" : "POST", body });
      toast.success(location ? "Location updated" : "Location added");
      onSaved();
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>{location ? `Edit ${location.name}` : "Add a location"}</DialogTitle>
        <DialogDescription>An office, warehouse or branch. Operations keeps stock at each location.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-4">
        <div>
          <p className="mb-2 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Type</p>
          <div className="flex flex-wrap gap-2">{(Object.keys(kindNames) as LocationRecord["kind"][]).map((kind) => <button key={kind} type="button" aria-pressed={form.kind === kind} onClick={() => setForm({ ...form, kind })} className={`flex items-center gap-1.5 border px-3 py-2 text-sm transition-colors ${form.kind === kind ? "border-accent bg-accent-muted font-medium text-accent" : "border-border bg-surface text-muted-foreground hover:bg-surface-2"}`}>{kindIcons[kind]}{kindNames[kind]}</button>)}</div>
        </div>
        <FieldRow label="Location name"><Input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="Pune warehouse" autoFocus /></FieldRow>
        <FieldRow label="Address"><Input value={form.address} onChange={(event) => setForm({ ...form, address: event.target.value })} placeholder="Plot 12, MIDC Bhosari" /></FieldRow>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FieldRow label="City"><Input value={form.city} onChange={(event) => setForm({ ...form, city: event.target.value })} /></FieldRow>
          <FieldRow label="State"><select className={nativeSelect} value={form.stateCode} onChange={(event) => setForm({ ...form, stateCode: event.target.value })}><option value="">Not chosen</option>{Object.entries(GST_STATES).map(([code, name]) => <option key={code} value={code}>{name}</option>)}</select></FieldRow>
          <FieldRow label="PIN code"><Input inputMode="numeric" maxLength={6} value={form.pincode} onChange={(event) => setForm({ ...form, pincode: event.target.value })} /></FieldRow>
        </div>
        {pinError && <p className="-mt-2 text-xs text-danger">{pinError}</p>}
        <FieldRow label="GSTIN (if this location is registered)"><Input value={form.gstin} onChange={(event) => setForm({ ...form, gstin: event.target.value })} placeholder="27AAPFU0939F1ZV" className="font-mono uppercase" maxLength={15} /></FieldRow>
        {gstError ? <p className="-mt-2 text-xs text-danger">{gstError}</p> : gstin && !form.stateCode ? <p className="-mt-2 text-xs text-muted-foreground">State set from the GSTIN: {GST_STATES[gstin.slice(0, 2)]}.</p> : null}
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-0.5" checked={form.primary} onChange={(event) => setForm({ ...form, primary: event.target.checked })} /><span>Primary location<span className="block text-xs text-muted-foreground">The company&apos;s main place of business. Only one location is primary.</span></span></label>
      </div>
      <DialogFooter>
        <Button variant="secondary" onClick={onClose}>Cancel</Button>
        <Button disabled={!form.name.trim() || Boolean(gstError) || Boolean(pinError) || saving} onClick={() => void save()}>{saving ? "Saving…" : location ? "Save changes" : "Add location"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
