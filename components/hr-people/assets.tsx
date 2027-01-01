"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { whenSaved } from "@/lib/stores/hr-server-sync";
import { categoryLabel } from "@/lib/hr/asset-requests";
import { useMyAssets } from "@/lib/hr/payroll-api";
import { canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrField, HrModal, HrPanel, HrSample, HrStats, HrStatus, HrTable, hrCell, hrDate, hrInputClass, hrToday } from "@/components/hr-people/operations-ui";
import type { HrAssetRequest, HrDemoRole } from "@/lib/types";

const statusLabel: Record<HrAssetRequest["status"], string> = { requested: "Pending approval", manager_approved: "Approved — awaiting IT", it_processing: "IT processing", issued: "Issued", rejected: "Rejected" };

const sampleAssets = [
  { id: "my-ast-1", name: "ThinkPad T14s #3", category: "Laptop", serial: "SN-LAP-1002" },
  { id: "my-ast-2", name: "Employee ID Card", category: "ID Card", serial: "ID-2002" },
];

function seedRequests(): HrAssetRequest[] {
  return [
    { id: "areq-1", employeeId: "emp-004", employeeName: "Riya Kapoor", category: "monitor", reason: "Need dual monitor setup for design work", urgency: "normal", status: "manager_approved", requestedAt: "2026-11-10", approvedBy: "emp-002", approvedAt: "2026-11-11" },
    { id: "areq-2", employeeId: "emp-005", employeeName: "Neha Verma", category: "headset", reason: "Current headset mic not working in calls", urgency: "urgent", status: "requested", requestedAt: "2026-11-15", approvedBy: null, approvedAt: null },
    { id: "areq-3", employeeId: "emp-003", employeeName: "Arjun Mehta", category: "laptop", reason: "Laptop performance issues, need upgrade for development", urgency: "normal", status: "issued", requestedAt: "2026-11-01", approvedBy: "emp-002", approvedAt: "2026-11-02" },
    { id: "areq-4", employeeId: "emp-006", employeeName: "Vikram Singh", category: "laptop", reason: "New joiner — need laptop and peripherals", urgency: "urgent", status: "it_processing", requestedAt: "2026-11-12", approvedBy: "emp-001", approvedAt: "2026-11-13" },
  ];
}

export function HrAssetsView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees } = useHrPeopleStore();
  const hr = canManageHr(role);
  const { assetRequests: saved, put, log } = useHrOperationsStore();
  const held = useMyAssets();
  const noAssets = !held.data?.length;
  const myAssets = noAssets ? sampleAssets : held.data!;
  const sample = !saved.length;
  const requests = sample ? seedRequests() : saved;
  const [adding, setAdding] = React.useState(false);
  const nameOf = (id: string | null) => id ? employees.find((e) => e.id === id)?.name ?? id : "—";

  const actor = employees.find((e) => e.id === actorId);
  const team = new Set(employees.filter((e) => hr || e.managerId === actorId).map((e) => e.id));
  const decides = hr || team.size > 0;
  const myRequests = sample ? (hr ? [] : requests.slice(0, 1)) : requests.filter((r) => r.employeeId === actorId);
  const pendingApproval = requests.filter((r) => r.status === "requested" && (sample ? hr : team.has(r.employeeId) && (role === "owner" || r.employeeId !== actorId)));
  const totalPending = pendingApproval.length;
  const totalApproved = requests.filter((r) => r.status === "manager_approved" || r.status === "it_processing").length;

  function decide(request: HrAssetRequest, status: "manager_approved" | "rejected") {
    put("assetRequests", { ...request, status, approvedBy: actorId, approvedAt: hrToday() });
    void whenSaved("asset_request", request.id, () => { log({ recordId: request.id, actorId, action: status === "rejected" ? "rejected" : "approved", reason: `${categoryLabel[request.category]} for ${request.employeeName}` }); toast.success(status === "rejected" ? "Request rejected" : "Request approved. It is now with IT."); });
  }

  return <div className="space-y-5">
    <div className="border border-info/30 bg-info-muted px-4 py-2.5 text-xs text-info">
      Equipment is kept and issued by the IT team. <Link href="/workspace/it-infrastructure?view=assets" className="font-medium underline underline-offset-2">Go to IT Assets →</Link>
    </div>
    {(sample || (noAssets && !held.loading)) && <HrSample>{sample && noAssets ? "The equipment and requests below are made up, to show how the page looks." : sample ? "The requests below are made up, to show how the page looks." : "The equipment under My assets is made up, to show how it looks."} What IT assigns to you and what your people ask for replaces them.</HrSample>}

    <HrStats items={[
      { label: "My assets", value: myAssets.length, hint: noAssets ? "Sample" : "Assigned to you" },
      { label: "My requests", value: myRequests.length, hint: myRequests.filter((r) => r.status === "requested" || r.status === "manager_approved").length ? "Pending" : "All resolved" },
      ...(hr ? [
        { label: "Pending approval", value: totalPending, hint: totalPending ? "Need your review" : "None pending" },
        { label: "Awaiting IT", value: totalApproved, hint: "Approved, IT to issue" },
      ] : []),
    ]} />

    <HrPanel title="My assets" description="What IT's register has assigned to you">
      {myAssets.length ? <HrTable headings={["Asset", "Category", "Serial"]}>
        {myAssets.map((a) => <tr key={a.id}>
          <td className={`${hrCell} font-medium`}>{a.name}</td>
          <td className={hrCell}>{a.category}</td>
          <td className={hrCell}><span className="font-mono text-xs">{a.serial}</span></td>
        </tr>)}
      </HrTable> : <HrEmpty>No assets assigned to you.</HrEmpty>}
    </HrPanel>

    <HrPanel title="Request an asset" description="Submit a request — your manager or HR will approve, then IT issues the asset." actions={actor ? <Button size="sm" onClick={() => setAdding(true)}><Plus className="mr-1 size-3.5" />New request</Button> : undefined}>
      {myRequests.length ? <HrTable headings={["Category", "Reason", "Urgency", "Status", "Requested"]}>
        {myRequests.map((r) => <tr key={r.id}>
          <td className={hrCell}><Badge variant="neutral">{categoryLabel[r.category]}</Badge></td>
          <td className={`${hrCell} max-w-xs text-muted-foreground`}>{r.reason}</td>
          <td className={hrCell}><Badge variant={r.urgency === "urgent" ? "warning" : "neutral"}>{r.urgency}</Badge></td>
          <td className={hrCell}><HrStatus status={r.status === "issued" ? "approved" : r.status === "rejected" ? "rejected" : r.status === "requested" ? "pending" : "review"} /><p className="mt-0.5 text-[10px] text-muted-foreground">{statusLabel[r.status]}</p></td>
          <td className={hrCell}>{hrDate(r.requestedAt)}</td>
        </tr>)}
      </HrTable> : <HrEmpty>You have not requested any assets. Click &quot;New request&quot; to submit one.</HrEmpty>}
    </HrPanel>

    {decides && <HrPanel title="Approval queue" description="Asset requests pending manager or HR approval. Approved requests are forwarded to IT for issuance.">
      {pendingApproval.length ? <HrTable headings={["Employee", "Category", "Reason", "Urgency", "Requested", ""]}>
        {pendingApproval.map((r) => <tr key={r.id}>
          <td className={`${hrCell} font-medium`}>{r.employeeName}</td>
          <td className={hrCell}><Badge variant="neutral">{categoryLabel[r.category]}</Badge></td>
          <td className={`${hrCell} max-w-xs text-muted-foreground`}>{r.reason}</td>
          <td className={hrCell}><Badge variant={r.urgency === "urgent" ? "warning" : "neutral"}>{r.urgency}</Badge></td>
          <td className={hrCell}>{hrDate(r.requestedAt)}</td>
          <td className={hrCell}>{sample ? "—" : <div className="flex gap-1"><Button size="sm" onClick={() => decide(r, "manager_approved")}>Approve</Button><Button size="sm" variant="outline" onClick={() => decide(r, "rejected")}>Reject</Button></div>}</td>
        </tr>)}
      </HrTable> : <HrEmpty>No requests pending approval.</HrEmpty>}
    </HrPanel>}

    {hr && <HrPanel title="All requests" description="Complete log of asset requests and their approval status.">
      {requests.length ? <HrTable headings={["Employee", "Category", "Urgency", "Status", "Requested", "Approved by"]}>
        {requests.map((r) => <tr key={r.id}>
          <td className={`${hrCell} font-medium`}>{r.employeeName}</td>
          <td className={hrCell}><Badge variant="neutral">{categoryLabel[r.category]}</Badge></td>
          <td className={hrCell}><Badge variant={r.urgency === "urgent" ? "warning" : "neutral"}>{r.urgency}</Badge></td>
          <td className={hrCell}><HrStatus status={r.status === "issued" ? "approved" : r.status === "rejected" ? "rejected" : r.status === "requested" ? "pending" : "review"} /><p className="mt-0.5 text-[10px] text-muted-foreground">{statusLabel[r.status]}</p></td>
          <td className={hrCell}>{hrDate(r.requestedAt)}</td>
          <td className={hrCell}>{r.approvedBy ? <span>{nameOf(r.approvedBy)} · {r.approvedAt ? hrDate(r.approvedAt) : ""}</span> : <span className="text-muted-foreground">—</span>}</td>
        </tr>)}
      </HrTable> : <HrEmpty>No requests yet.</HrEmpty>}
    </HrPanel>}

    {adding && actor && <RequestAssetDialog onClose={() => setAdding(false)} onSubmit={(asked) => {
      const id = `areq-${crypto.randomUUID()}`;
      put("assetRequests", { ...asked, id, employeeId: actor.id, employeeName: actor.name, status: "requested", requestedAt: hrToday(), approvedBy: null, approvedAt: null });
      void whenSaved("asset_request", id, () => toast.success("Request sent for approval"));
      setAdding(false);
    }} />}
  </div>;
}

function RequestAssetDialog({ onClose, onSubmit }: { onClose: () => void; onSubmit: (r: Pick<HrAssetRequest, "category" | "reason" | "urgency">) => void }) {
  const [category, setCategory] = React.useState<HrAssetRequest["category"]>("laptop");
  const [reason, setReason] = React.useState("");
  const [urgency, setUrgency] = React.useState<HrAssetRequest["urgency"]>("normal");
  const error = reason.trim().length < 5 ? "Explain why you need this asset." : "";

  return <HrModal open onOpenChange={(v) => !v && onClose()} title="Request an asset" description="Your request will be sent to your manager or HR for approval. Once approved, IT will issue the asset.">
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!error) onSubmit({ category, reason: reason.trim(), urgency }); }}>
      <HrField label="Asset category"><select className={hrInputClass} value={category} onChange={(e) => setCategory(e.target.value as HrAssetRequest["category"])}>{(Object.keys(categoryLabel) as HrAssetRequest["category"][]).map((c) => <option key={c} value={c}>{categoryLabel[c]}</option>)}</select></HrField>
      <HrField label="Why do you need this?"><Input value={reason} maxLength={200} onChange={(e) => setReason(e.target.value)} className="rounded-none" placeholder="e.g. Current laptop is 4 years old and slow" /></HrField>
      <HrField label="Urgency"><select className={hrInputClass} value={urgency} onChange={(e) => setUrgency(e.target.value as HrAssetRequest["urgency"])}><option value="normal">Normal</option><option value="urgent">Urgent</option></select></HrField>
      {error && reason.length > 0 && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={Boolean(error)}>Submit request</Button></div>
    </form>
  </HrModal>;
}
