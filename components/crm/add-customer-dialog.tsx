"use client";

import * as React from "react";
import { toast } from "sonner";
import { Check } from "lucide-react";
import { APIError, api, message } from "@/lib/api/client";
import type { CrmTag } from "@/lib/api/types";
import { useApi } from "@/lib/api/use-api";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { COUNTRY_CODES, withCountryCode } from "@/lib/phone";
import { BillingFields, billingErrors, type BillingForm } from "@/components/crm/billing-fields";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const empty = { name: "", phone: "", email: "", company: "", countryCode: "+91" };
const emptyBilling: BillingForm = { gstin: "", placeOfSupply: "", paymentTerms: "", creditLimit: "" };
type Field = keyof typeof empty | "contact" | "crm";

/**
 * Adds someone the team already deals with, without inventing an enquiry for them. They go into
 * the CRM chosen at the top (or the one picked here when all CRMs are shown) and are looked after
 * by the person adding them, unless a manager hands them to someone in their team. A mobile
 * number or email that is already a customer's offers that customer instead of a copy.
 */
export function AddCustomerDialog({
  open,
  onOpenChange,
  onAdded,
  onOpenExisting,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: (contactId: string) => void;
  onOpenExisting: (contactId: string) => void;
}) {
  const session = useSession();
  const { crms, multiCrm, selectedId } = useCrmContext();
  const canAssign = can(session, "leads:assign");
  const people = useApi<{ user_id: string | number; name: string; status?: string }[]>(open && canAssign ? "/members/directory" : null);
  const allTags = useApi<CrmTag[]>(open ? "/tags" : null);
  const [crmId, setCrmId] = React.useState("");
  const [ownerId, setOwnerId] = React.useState("me");
  // One key per customer being added: a retry after a lost answer returns the same customer.
  const [key, setKey] = React.useState(() => crypto.randomUUID());
  const [form, setForm] = React.useState(empty);
  const [billing, setBilling] = React.useState<BillingForm>(emptyBilling);
  const [showBilling, setShowBilling] = React.useState(false);
  const [tagIds, setTagIds] = React.useState<string[]>([]);
  const [saving, setSaving] = React.useState(false);
  const [fieldErrors, setFieldErrors] = React.useState<Partial<Record<Field, string>>>({});
  const [error, setError] = React.useState("");
  const [existing, setExisting] = React.useState<{ id: string; text: string } | null>(null);
  const chosenCrm = multiCrm ? (selectedId ?? crmId) : "";
  const billingProblems = billingErrors(billing, { gstinAllowed: form.company.trim().length > 0 });

  const set = (field: keyof typeof empty) => (event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
    setForm((current) => ({ ...current, [field]: event.target.value }));
    setFieldErrors((current) => ({ ...current, [field]: undefined, ...(field === "phone" || field === "email" || field === "countryCode" ? { contact: undefined } : {}) }));
    setError("");
    setExisting(null);
  };

  function close(next: boolean) {
    if (!next) {
      setForm(empty); setBilling(emptyBilling); setShowBilling(false); setTagIds([]);
      setError(""); setFieldErrors({}); setExisting(null); setOwnerId("me"); setCrmId("");
      setKey(crypto.randomUUID());
    }
    onOpenChange(next);
  }

  async function save() {
    const problems: Partial<Record<Field, string>> = {};
    if (form.name.trim().length < 2) problems.name = "Enter the customer's name.";
    if (!form.phone.trim() && !form.email.trim()) problems.contact = "Add a mobile number or an email so the customer can be reached.";
    if (form.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(form.email.trim())) problems.email = "Enter a valid email address, such as name@company.com.";
    if (multiCrm && !chosenCrm) problems.crm = "Choose the CRM this customer belongs to.";
    setFieldErrors(problems);
    if (Object.keys(problems).length) return;
    if (Object.keys(billingProblems).length) { setShowBilling(true); return; }
    setSaving(true);
    setError("");
    try {
      const qp = chosenCrm ? `?crm_id=${chosenCrm}` : "";
      const created = await api<{ id: string }>(`/customers${qp}`, {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body: JSON.stringify({
          name: form.name.trim(),
          phone: withCountryCode(form.phone, form.countryCode),
          email: form.email.trim(),
          company: form.company.trim(),
          ownerId: ownerId === "me" ? null : ownerId,
          tagIds,
          gstin: billing.gstin.trim().toUpperCase() || null,
          placeOfSupply: billing.placeOfSupply.trim() || null,
          paymentTerms: billing.paymentTerms.trim() || null,
          creditLimit: billing.creditLimit.trim() ? Number(billing.creditLimit) : null,
        }),
      });
      toast.success("Customer added");
      close(false);
      onAdded(created.id);
    } catch (caught) {
      const msg = message(caught);
      const code = caught instanceof APIError ? caught.code : "";
      if (code === "customer_exists" && caught instanceof APIError && caught.detail?.contactId) {
        setExisting({ id: caught.detail.contactId, text: msg });
      } else if (code === "invalid_phone") {
        setFieldErrors({ phone: msg });
      } else if (code === "missing_contact_identity") {
        setFieldErrors({ contact: msg });
      } else if (code === "invalid_gstin" || code === "gstin_needs_company" || code === "invalid_place_of_supply") {
        setShowBilling(true);
        setError(msg);
      } else {
        setError(msg);
      }
    } finally {
      setSaving(false);
    }
  }

  const toggleTag = (id: string) => setTagIds((current) => (current.includes(id) ? current.filter((t) => t !== id) : [...current, id]));
  const crmName = multiCrm && selectedId ? crms.find((c) => c.id === selectedId)?.name : null;

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Add a customer</DialogTitle>
          <DialogDescription>
            For someone you already deal with{crmName ? <> — they go into <span className="font-medium text-foreground">{crmName}</span></> : null}. {canAssign ? "They are yours unless you give them to someone in your team." : "They are looked after by you."} A new enquiry goes in Leads instead.
          </DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-3" onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="customer-add-name">Name</Label>
              <Input id="customer-add-name" value={form.name} onChange={set("name")} autoFocus maxLength={160} aria-invalid={Boolean(fieldErrors.name)} aria-describedby={fieldErrors.name ? "customer-add-name-error" : undefined} />
              {fieldErrors.name && <p id="customer-add-name-error" className="text-xs text-danger">{fieldErrors.name}</p>}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="customer-add-company">Company</Label>
              <Input id="customer-add-company" value={form.company} onChange={set("company")} maxLength={200} placeholder="Leave empty for an individual" />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="customer-add-phone">Mobile</Label>
              <div className="flex gap-1.5">
                <select value={form.countryCode} onChange={set("countryCode")} className="h-9 rounded-md border border-input bg-surface px-2 text-xs" aria-label="Country code">
                  {COUNTRY_CODES.map((c) => <option key={c.code} value={c.code}>{c.label}</option>)}
                </select>
                <Input id="customer-add-phone" inputMode="tel" value={form.phone} onChange={set("phone")} placeholder="98111 22334" className="min-w-0 flex-1" aria-invalid={Boolean(fieldErrors.phone || fieldErrors.contact)} aria-describedby={fieldErrors.phone ? "customer-add-phone-error" : fieldErrors.contact ? "customer-add-contact-error" : undefined} />
              </div>
              {fieldErrors.phone && <p id="customer-add-phone-error" className="text-xs text-danger">{fieldErrors.phone}</p>}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="customer-add-email">Email</Label>
              <Input id="customer-add-email" type="email" value={form.email} onChange={set("email")} aria-invalid={Boolean(fieldErrors.contact || fieldErrors.email)} aria-describedby={fieldErrors.email ? "customer-add-email-error" : fieldErrors.contact ? "customer-add-contact-error" : undefined} />
              {fieldErrors.email && <p id="customer-add-email-error" className="text-xs text-danger">{fieldErrors.email}</p>}
            </div>
          </div>
          {fieldErrors.contact && <p id="customer-add-contact-error" className="-mt-1.5 text-xs text-danger">{fieldErrors.contact}</p>}
          {(multiCrm && !selectedId) || canAssign ? (
            <div className="grid gap-3 sm:grid-cols-2">
              {multiCrm && !selectedId && (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="customer-add-crm">CRM</Label>
                  <Select value={crmId} onValueChange={(value) => { setCrmId(value); setFieldErrors((c) => ({ ...c, crm: undefined })); }}>
                    <SelectTrigger id="customer-add-crm" aria-invalid={Boolean(fieldErrors.crm)}><SelectValue placeholder="Choose a CRM" /></SelectTrigger>
                    <SelectContent>{crms.map((crm) => <SelectItem key={crm.id} value={crm.id}>{crm.name}</SelectItem>)}</SelectContent>
                  </Select>
                  {fieldErrors.crm && <p className="text-xs text-danger">{fieldErrors.crm}</p>}
                </div>
              )}
              {canAssign && (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="customer-add-owner">Looked after by</Label>
                  <Select value={ownerId} onValueChange={setOwnerId}>
                    <SelectTrigger id="customer-add-owner"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="me">Me</SelectItem>
                      {(people.data ?? []).filter((p) => (p.status ?? "active") === "active" && String(p.user_id) !== session.user.id).map((p) => (
                        <SelectItem key={p.user_id} value={String(p.user_id)}>{p.name}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              )}
            </div>
          ) : null}
          {(allTags.data ?? []).length > 0 && (
            <fieldset className="flex flex-col gap-1.5">
              <legend className="mb-1.5 text-sm font-medium">Tags</legend>
              <div className="flex flex-wrap gap-1.5">
                {(allTags.data ?? []).map((tag) => {
                  const on = tagIds.includes(tag.id);
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      aria-pressed={on}
                      onClick={() => toggleTag(tag.id)}
                      className={`inline-flex items-center gap-1 border px-2 py-0.5 text-xs transition-colors ${on ? "border-accent bg-accent/10 text-foreground" : "border-border text-muted-foreground hover:bg-surface-2"}`}
                    >
                      <span className="size-2" style={{ backgroundColor: tag.color }} aria-hidden />
                      {tag.name}
                      {on && <Check className="size-3" aria-hidden />}
                    </button>
                  );
                })}
              </div>
            </fieldset>
          )}
          <div className="border-t border-border pt-3">
            <button type="button" className="text-sm font-medium text-accent hover:underline" aria-expanded={showBilling} onClick={() => setShowBilling((v) => !v)}>
              {showBilling ? "Hide GST and billing" : "Add GST and billing (optional)"}
            </button>
            {showBilling && (
              <div className="mt-3">
                <BillingFields
                  idPrefix="customer-add"
                  value={billing}
                  onChange={(next) => { setBilling(next); setError(""); }}
                  errors={billingProblems}
                  gstinHint={form.company.trim() ? "Saved on the company. If Janus already has this company, what it has is kept." : "A GSTIN needs the company or trade name above."}
                />
              </div>
            )}
          </div>
          {existing && (
            <div role="alert" className="rounded-lg border border-warning/40 bg-warning/10 px-4 py-2.5 text-sm">
              <p>{existing.text}</p>
              <Button type="button" size="sm" variant="secondary" className="mt-2" onClick={() => { const id = existing.id; close(false); onOpenExisting(id); }}>
                Open existing
              </Button>
            </div>
          )}
          {error && <p role="alert" className="text-xs text-danger">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => close(false)}>Cancel</Button>
            <Button type="submit" disabled={saving}>{saving ? "Adding…" : "Add customer"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
