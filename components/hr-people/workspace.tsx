"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  CircleAlert,
  Clock3,
  FileText,
  IndianRupee,
  LockKeyhole,
  MoreHorizontal,
  Pencil,
  Plus,
  SearchX,
  ShieldCheck,
  Eye,
  UserPlus,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/components/shared/page-header";
import { EmptyState } from "@/components/shared/empty-state";
import { SectionCard } from "@/components/settings/section-ui";
import { HrPerformanceView } from "@/components/hr-people/performance";
import { HrReportsView } from "@/components/hr-people/reports";
import { HrExpensesView } from "@/components/hr-people/expenses";
import { HrApprovalsView } from "@/components/hr-people/approvals";
import { ArchiveEmployeeDialog, CareerHistory, EmployeeFormDialog } from "@/components/hr-people/employee-forms";
import { applyDueChanges } from "@/lib/hr/career";
import { HrCareerView } from "@/components/hr-people/career";
import { useCan } from "@/lib/hr/org-hooks";
import { HrOrganizationView } from "@/components/hr-people/organization";
import { HrEmployeeImport } from "@/components/hr-people/employee-import";
import { HrHomeView } from "@/components/hr-people/home";
import { HrEngageView } from "@/components/hr-people/engage";
import { HrLeaveApplyView, HrLeaveBalancesView, HrHolidayCalendarView } from "@/components/hr-people/leave-pages";
import { HrAttendanceInfoView, HrRegularizationView } from "@/components/hr-people/attendance-pages";
import { HrDocumentCenterView } from "@/components/hr-people/document-center";
import { HrSalaryView } from "@/components/hr-people/salary";
import { HrPolicyQaView } from "@/components/hr-people/policy-qa";
import { ApprovalAuthorityPanel, HrPolicyPanel, LeaveTypesPanel } from "@/components/hr-people/policy-settings";
import { HrAttendanceView } from "@/components/hr-people/attendance";
import { HrLeaveCalendarView } from "@/components/hr-people/leave-calendar";
import { HrLeaveView } from "@/components/hr-people/leave";
import { HrOnboardingView } from "@/components/hr-people/onboarding";
import { HrPayrollView } from "@/components/hr-people/payroll";
import { HrRecruitmentView } from "@/components/hr-people/recruitment";
import { HrTrainingView } from "@/components/hr-people/training";
import { HrOffboardingView } from "@/components/hr-people/offboarding";
import { HrAssetsView } from "@/components/hr-people/assets";
import { HrLoansView } from "@/components/hr-people/loans";
import { HrStatutoryView } from "@/components/hr-people/statutory";
import { HrCtcConfigView } from "@/components/hr-people/ctc-config";
import { HrShiftsView } from "@/components/hr-people/shifts";
import { HrDocumentsView, HrSignaturesView } from "@/components/hr-people/documents";
import { canOpenHrView, canSeeBusinessSummary, demoActorId, hrRoleLabels, salaryVisible, setSignedInEmployee, setSignedInName, visibleEmployees } from "@/lib/hr/people-access";
import { useSession } from "@/components/auth/session-provider";
import { can as checkPermission } from "@/lib/permissions";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrServerSync } from "@/lib/stores/hr-server-sync";
import { OlderRecordsDialog } from "@/components/hr-people/older-records";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import type { HrDemoRole, HrEmployee } from "@/lib/types";
import { companyDay, formatDate, formatMoney } from "@/lib/format";
import { ownValue } from "@/lib/utils";

const hrMoneyWhole = (value: number) => formatMoney(value, { decimals: 0 });
const dateLabel = (value: string) => formatDate(value);


function statusVariant(status: string): "success" | "warning" | "danger" | "info" | "neutral" {
  if (["active", "present", "approved", "signed", "done", "delivered", "accepted", "current", "locked"].includes(status)) return "success";
  if (["onboarding", "late", "pending", "review", "sent", "viewed", "in_progress", "offer", "expiring", "notice"].includes(status)) return "warning";
  if (["absent", "rejected", "missing", "open", "expired"].includes(status)) return "danger";
  if (["interview", "screening", "partially_signed"].includes(status)) return "info";
  return "neutral";
}

const selfServiceViews = new Set(["my-home", "engage", "leave-apply", "leave-balances", "holiday-calendar", "attendance-info", "my-regularization", "document-center", "my-documents", "my-payslips", "my-requests", "my-onboarding", "my-profile", "policy-qa"]);

export function HrPeopleWorkspace() {
  // Employees, leave and attendance come from the server, which decides what this person may see.
  const synced = useHrServerSync();
  const params = useSearchParams();
  const router = useRouter();
  const view = params.get("view") ?? "overview";
  const session = useSession();
  // A real person's HR access comes from their account's permissions, never from a shared browser setting.
  // Everyone holds hr:self with their membership, so every member gets their own HR without anyone granting it.
  const can = (permission: string) => checkPermission(session, permission);
  const role: HrDemoRole = can("billing:manage") && can("hr:manage") ? "owner"
    : can("hr:manage") || can("members:manage") ? "hr_manager"
    : can("hr:payroll") ? "payroll_admin"
    : can("hr:team") || can("hr:approve") ? "reporting_manager"
    : "employee";
  const employees = useHrPeopleStore((state) => state.employees);
  // The person signed in acts as the employee record with their email; a real account's owner adds that record first.
  setSignedInEmployee(employees.find((item) => item.email.toLowerCase() === (session.user.email ?? "").toLowerCase())?.id ?? "");
  setSignedInName(session.user.name ?? "");
  const employeeRows = visibleEmployees(role, employees);
  // An employee lands on Home, not the HR dashboard.
  const landing = role === "employee" ? "my-home" : role === "payroll_admin" ? "payroll" : null;
  const shown = landing && view === "overview" ? landing : view;
  React.useEffect(() => { if (landing && view === "overview") router.replace(`/workspace/hr-people?view=${landing}&workspace=hr-people`); }, [landing, view, router]);
  const title = viewTitle(shown);

  const blocked = !canOpenHrView(role, view);
  // Engage (announcements, kudos, polls and events) is part of Team Chat on real accounts.
  React.useEffect(() => { if (view === "engage") router.replace("/team?workspace=team-chat"); }, [view, router]);
  // Approved changes start on their date, so catch up whenever someone opens the workspace.
  React.useEffect(() => { applyDueChanges(demoActorId(role)); }, [role]);

  return (
    <div className="mx-auto flex max-w-[1320px] flex-col">
      <PageHeader
        title={title}
        description={selfServiceViews.has(shown) ? "Your work, time off, pay and documents in one place." : "Employee records, approvals and people operations in one permission-aware workspace."}
        actions={<div className="flex flex-wrap items-center gap-2"></div>}
      />
      <OlderRecordsDialog company={session.tenant.name} companyId={session.tenant.id} />
      <div className="px-6 pb-10">
        {!synced ? <p className="py-10 text-center text-sm text-muted-foreground" role="status">Loading HR records…</p> : !Object.hasOwn(VIEW_TITLES, shown) ? <UnknownView home={landing ?? "overview"} /> : blocked ? <AccessNotice role={role} /> : (
          <>
            {shown === "my-home" && <HrHomeView role={role} actorId={demoActorId(role)} />}
            {shown === "engage" && <HrEngageView role={role} actorId={demoActorId(role)} />}
            {shown === "leave-apply" && <HrLeaveApplyView actorId={demoActorId(role)} />}
            {shown === "leave-balances" && <HrLeaveBalancesView actorId={demoActorId(role)} />}
            {shown === "holiday-calendar" && <HrHolidayCalendarView role={role} actorId={demoActorId(role)} />}
            {shown === "attendance-info" && <HrAttendanceInfoView actorId={demoActorId(role)} />}
            {shown === "my-regularization" && <HrRegularizationView actorId={demoActorId(role)} />}
            {shown === "document-center" && <HrDocumentCenterView role={role} actorId={demoActorId(role)} />}
            {shown === "overview" && <Overview role={role} employees={employeeRows} onNavigate={(next) => router.push(`/workspace/hr-people?view=${next}&workspace=hr-people`)} />}
            {view === "employees" && <EmployeesView role={role} employees={employeeRows} />}
            {view === "attendance" && <HrAttendanceView role={role} actorId={demoActorId(role)} />}
            {view === "leave" && <HrLeaveView role={role} actorId={demoActorId(role)} />}
            {view === "my-requests" && <HrLeaveView role={role} actorId={demoActorId(role)} personal />}
            {view === "leave-calendar" && <HrLeaveCalendarView role={role} actorId={demoActorId(role)} />}
            {view === "documents" && <HrDocumentsView role={role} actorId={demoActorId(role)} />}
            {view === "my-documents" && <HrDocumentsView key={params.get("tab") ?? "mine"} role={role} actorId={demoActorId(role)} personal />}
            {view === "onboarding" && <HrOnboardingView role={role} actorId={demoActorId(role)} />}
            {view === "my-onboarding" && <HrOnboardingView role={role} actorId={demoActorId(role)} personal />}
            {view === "offboarding" && <HrOffboardingView role={role} actorId={demoActorId(role)} />}
            {view === "recruitment" && <HrRecruitmentView role={role} actorId={demoActorId(role)} />}
            {view === "payroll" && <HrPayrollView role={role} actorId={demoActorId(role)} />}
            {view === "my-payslips" && <HrSalaryView key={params.get("tab") ?? "payslips"} role={role} actorId={demoActorId(role)} />}
            {view === "team" && <TeamView role={role} />}
            {view === "approvals" && <HrApprovalsView role={role} actorId={demoActorId(role)} />}
            {view === "my-profile" && <MyProfileView role={role} />}
            {view === "performance" && <HrPerformanceView role={role} actorId={demoActorId(role)} />}
            {view === "training" && <HrTrainingView role={role} actorId={demoActorId(role)} />}
            {view === "reports" && <HrReportsView role={role} />}
            {view === "expenses" && <HrExpensesView role={role} actorId={demoActorId(role)} />}
            {view === "compliance" && <ComplianceView role={role} />}
            {view === "signatures" && <HrSignaturesView role={role} actorId={demoActorId(role)} />}
            {view === "policy-qa" && <HrPolicyQaView role={role} actorId={demoActorId(role)} />}
            {view === "organization" && <HrOrganizationView role={role} actorId={demoActorId(role)} />}
            {view === "assets" && <HrAssetsView role={role} actorId={demoActorId(role)} />}
            {view === "loans" && <HrLoansView role={role} actorId={demoActorId(role)} />}
            {view === "statutory" && <HrStatutoryView role={role} actorId={demoActorId(role)} />}
            {view === "ctc" && <HrCtcConfigView role={role} actorId={demoActorId(role)} />}
            {view === "shifts" && <HrShiftsView role={role} actorId={demoActorId(role)} />}
            {view === "promotions" && <HrCareerView role={role} actorId={demoActorId(role)} />}
            {view === "settings" && <div className="flex flex-col gap-4"><LeaveTypesPanel role={role} actorId={demoActorId(role)} /><ApprovalAuthorityPanel role={role} actorId={demoActorId(role)} /><HrPolicyPanel role={role} actorId={demoActorId(role)} /><HrSettingsView role={role} /></div>}
          </>
        )}
      </div>
    </div>
  );
}

/** Every HR page, by its ?view= name. */
const VIEW_TITLES: Record<string, string> = { overview: "HR Overview", employees: "Employees", attendance: "Attendance", leave: "Leave Management", "leave-calendar": "Leave Calendar", "my-requests": "My requests", documents: "Documents", "my-documents": "My documents", onboarding: "Onboarding", "my-onboarding": "My onboarding", offboarding: "Offboarding", recruitment: "Recruitment", payroll: "Payroll", "my-payslips": "Payslips", team: "My Team", approvals: "Pending Approvals", "my-profile": "My profile", performance: "Performance & Reviews", training: "Training & Development", assets: "My Assets & Requests", loans: "Loans & Advances", ctc: "CTC & Salary Structure", shifts: "Shift & Roster Management", reports: "HR Reports", expenses: "Expenses & Reimbursements", compliance: "HR Compliance", signatures: "Signature & Audit", settings: "HR Settings", "policy-qa": "Ask about policy", promotions: "Promotions & changes", organization: "Departments & roles", "my-home": "Home", engage: "Engage", "leave-apply": "Leave Apply", "leave-balances": "Leave Balances", "holiday-calendar": "Holiday Calendar", "attendance-info": "Attendance Info", "my-regularization": "Regularization & Permission", "document-center": "Document Center", statutory: "Statutory Compliance" };

function viewTitle(view: string) {
  return ownValue(VIEW_TITLES, view) ?? "HR & People";
}

/** An address with a ?view= that is no HR page (an old or mistyped link): say so, and where to go. */
function UnknownView({ home }: { home: string }) {
  return <EmptyState icon={SearchX} title="This HR page does not exist" description="The link may be old or mistyped." action={<Button asChild size="sm"><Link href={`/workspace/hr-people?view=${home}&workspace=hr-people`}>Go to {viewTitle(home)}</Link></Button>} />;
}

function AccessNotice({ role }: { role: HrDemoRole }) {
  return <Card><CardContent className="flex flex-col items-center gap-3 py-14 text-center"><LockKeyhole className="size-8 text-muted-foreground" /><div><p className="text-sm font-semibold">This view is restricted</p><p className="mt-1 max-w-md text-xs leading-5 text-muted-foreground">{hrRoleLabels[role]} access only includes records and actions assigned to this role. Ask HR or the business owner for access.</p></div><Badge variant="neutral">Permission-aware preview</Badge></CardContent></Card>;
}

function Overview({ role, employees, onNavigate }: { role: HrDemoRole; employees: HrEmployee[]; onNavigate: (view: string) => void }) {
  const allLeaveRequests = useHrPeopleStore((state) => state.leaveRequests);
  const allAttendance = useHrPeopleStore((state) => state.attendance);
  const allIssues = useHrPeopleStore((state) => state.payrollIssues);
  const allOnboarding = useHrPeopleStore((state) => state.onboardingTasks);
  const candidates = useHrPeopleStore((state) => state.candidates);
  const expenseClaims = useHrPeopleStore((state) => state.expenseClaims);
  // Only records of people on this person's employee list, for every role, as the Leave,
  // Attendance and Onboarding pages show them: a leave or task left behind for someone with no
  // employee record is counted nowhere (hr/overview.py does the same on the server).
  const visibleIds = new Set(employees.map((employee) => employee.id));
  const leaveRequests = allLeaveRequests.filter((request) => visibleIds.has(request.employeeId));
  const attendance = allAttendance.filter((record) => visibleIds.has(record.employeeId));
  const issues = allIssues.filter((issue) => visibleIds.has(issue.employeeId));
  const onboarding = allOnboarding.filter((task) => visibleIds.has(task.employeeId));
  const canShowIndividualAttention = role === "owner" || role === "hr_manager" || role === "reporting_manager" || role === "payroll_admin";
  const pendingLeave = leaveRequests.filter((request) => request.status === "pending" || request.status === "needs_clarification").length;
  const todayIst = companyDay();
  const dayList = [...new Set(attendance.map((record) => record.date))].filter((day) => day <= todayIst).sort();
  const latestDay = dayList[dayList.length - 1];
  const latestRecords = attendance.filter((record) => record.date === latestDay);
  const present = latestRecords.filter((record) => record.status === "present" || record.status === "late").length;
  const trend = dayList.slice(-6).map((day) => { const records = attendance.filter((record) => record.date === day); return { day, label: formatDate(day, { weekday: "short", day: "numeric" }), present: records.filter((record) => record.status === "present" || record.status === "late").length, absent: records.filter((record) => record.status === "absent" || Boolean(record.anomaly)).length }; });
  const trendMax = Math.max(1, ...trend.map((point) => point.present + point.absent));
  const departmentCounts = [...employees.reduce((map, employee) => map.set(employee.department, (map.get(employee.department) ?? 0) + 1), new Map<string, number>())].sort((a, b) => b[1] - a[1]);
  const openIssues = issues.filter((issue) => issue.status === "open").length;
  const onboardedTasks = onboarding.filter((task) => task.status !== "done").length;
  const onboardingPeople = employees.filter((e) => e.status === "onboarding");
  const noticePeople = employees.filter((e) => e.status === "notice");
  const empTypes = { full_time: 0, part_time: 0, contract: 0 };
  employees.forEach((e) => { empTypes[e.employmentType] = (empTypes[e.employmentType] ?? 0) + 1; });
  const activeCandidates = candidates.filter((c) => !["accepted", "rejected"].includes(c.stage)).length;
  const pendingExpenses = expenseClaims.filter((c) => visibleIds.has(c.employeeId) && !["paid", "rejected"].includes(c.status)).length;
  const outToday = leaveRequests.filter((r) => r.status === "approved" && r.from <= todayIst && todayIst <= r.to).length;
  return <div className="flex flex-col gap-5">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <MetricCard label="Headcount" value={String(employees.length)} detail={`${empTypes.full_time} full-time · ${empTypes.part_time + empTypes.contract} others`} icon={<Users className="size-4" />} />
      <MetricCard label="Present today" value={latestRecords.length ? `${present}/${latestRecords.length}` : "—"} detail={outToday > 0 ? `${outToday} on leave today` : latestDay ? `On ${dateLabel(latestDay)}` : "No attendance recorded yet"} icon={<CheckCircle2 className="size-4" />} tone="success" />
      <MetricCard label="Pending approvals" value={String(pendingLeave + pendingExpenses)} detail={`${pendingLeave} leave · ${pendingExpenses} expenses`} icon={<Clock3 className="size-4" />} tone={pendingLeave + pendingExpenses > 0 ? "warning" : "accent"} />
      <MetricCard label="Payroll attention" value={String(openIssues)} detail={openIssues === 0 && onboardedTasks === 0 ? "Nothing needs attention" : `${onboardedTasks} onboarding tasks open`} icon={<CircleAlert className="size-4" />} tone={openIssues > 0 ? "danger" : onboardedTasks > 0 ? "warning" : "accent"} />
    </div>
    <div className="grid gap-4 xl:grid-cols-[1.35fr_1fr]">
      <SectionCard title="Attendance trend" description="Recent days with attendance records"><div role="img" aria-label={trend.length ? `Attendance for the last ${trend.length} days: ${trend.map((point) => `${point.label} ${point.present} present, ${point.absent} absent or flagged`).join("; ")}` : "No attendance data yet"}>{trend.length > 1 ? <div className="flex h-48 items-end gap-3 px-2 pt-5">{trend.map((point) => <div key={point.day} className="flex min-w-0 flex-1 flex-col items-center gap-2"><div className="flex h-32 w-full max-w-10 items-end gap-1"><div className="w-1/2 rounded-t bg-accent" style={{ height: `${(point.present / trendMax) * 100}%` }} /><div className="w-1/2 rounded-t bg-warning/60" style={{ height: `${(Math.max(point.absent, 0) / trendMax) * 100}%` }} /></div><span className="text-center text-[10px] text-muted-foreground">{point.label}</span></div>)}</div> : <p className="py-12 text-center text-xs text-muted-foreground">The trend appears once attendance exists for two or more days.</p>}</div><div className="mt-3 flex gap-4 text-[11px] text-muted-foreground"><span className="flex items-center gap-1.5"><i className="size-2 rounded-full bg-accent" />Present</span><span className="flex items-center gap-1.5"><i className="size-2 rounded-full bg-warning/60" />Absent / flagged</span></div></SectionCard>
      <SectionCard title="Department snapshot" description="Headcount across active teams">{departmentCounts.length ? <div className="flex flex-col gap-3">{departmentCounts.map(([label, value]) => <div key={label} className="flex items-center gap-3"><span className="w-24 truncate text-xs text-muted-foreground">{label}</span><div className="h-2 flex-1 overflow-hidden rounded-full bg-surface-3"><div className="h-full rounded-full bg-accent" style={{ width: `${(value / departmentCounts[0][1]) * 100}%` }} /></div><span className="w-5 text-right text-xs font-medium">{value}</span></div>)}</div> : <p className="py-8 text-center text-xs text-muted-foreground">No people in your view yet.</p>}</SectionCard>
    </div>
    {(onboardingPeople.length > 0 || noticePeople.length > 0 || activeCandidates > 0) && <div className="grid gap-4 xl:grid-cols-3">
      {onboardingPeople.length > 0 && <SectionCard title={`Onboarding · ${onboardingPeople.length}`} description="New joiners in progress"><div className="flex flex-col gap-2">{onboardingPeople.map((e) => <button key={e.id} type="button" onClick={() => onNavigate("onboarding")} className="flex items-center gap-3 rounded-md p-2 text-left hover:bg-surface-2"><span className="flex size-8 items-center justify-center rounded-full bg-accent-muted text-[10px] font-semibold text-accent">{e.name.split(" ").map((p) => p[0]).join("").slice(0, 2)}</span><span className="min-w-0 flex-1"><span className="block truncate text-sm font-medium">{e.name}</span><span className="block text-xs text-muted-foreground">{e.title}</span></span><span className="text-xs font-medium">{e.onboardingPercent}%</span></button>)}</div></SectionCard>}
      {noticePeople.length > 0 && <SectionCard title={`On notice · ${noticePeople.length}`} description="Employees serving notice period"><div className="flex flex-col gap-2">{noticePeople.map((e) => <button key={e.id} type="button" onClick={() => onNavigate("offboarding")} className="flex items-center gap-3 rounded-md p-2 text-left hover:bg-surface-2"><span className="flex size-8 items-center justify-center rounded-full bg-warning-muted text-[10px] font-semibold text-warning">{e.name.split(" ").map((p) => p[0]).join("").slice(0, 2)}</span><span className="min-w-0 flex-1"><span className="block truncate text-sm font-medium">{e.name}</span><span className="block text-xs text-muted-foreground">{e.department}</span></span><Badge variant="warning">notice</Badge></button>)}</div></SectionCard>}
      {activeCandidates > 0 && <SectionCard title={`Recruitment · ${activeCandidates}`} description="Active candidates in pipeline"><div className="flex flex-col gap-2">{([["Screening", candidates.filter((c) => c.stage === "screening").length], ["Interview", candidates.filter((c) => c.stage === "interview").length], ["Offer", candidates.filter((c) => c.stage === "offer").length]] as const).filter(([, n]) => n > 0).map(([stage, n]) => <button key={stage} type="button" onClick={() => onNavigate("recruitment")} className="flex items-center justify-between rounded-md border border-border p-3 text-left hover:bg-surface-2"><span className="text-sm font-medium">{stage}</span><span className="text-sm font-semibold">{n}</span></button>)}</div></SectionCard>}
    </div>}
    <div className="grid gap-4 xl:grid-cols-[1.2fr_1fr]">
      <SectionCard title="Owner attention" description={canShowIndividualAttention ? "The work that needs a human decision now" : "Your assigned work and status updates"}><div className="divide-y divide-border">{canShowIndividualAttention ? <>{issues.filter((issue) => issue.status === "open").map((issue) => <button type="button" key={issue.id} onClick={() => onNavigate("payroll")} className="flex w-full items-center gap-3 py-3 text-left hover:bg-surface-2"><span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-danger/10 text-danger"><CircleAlert className="size-4" /></span><span className="min-w-0 flex-1"><span className="block text-sm font-medium">{issue.title}</span><span className="block truncate text-xs text-muted-foreground">{issue.employeeName} · {issue.detail}</span></span><ChevronRight className="size-4 text-muted-foreground" /></button>)}{pendingLeave > 0 && <button type="button" onClick={() => onNavigate("leave")} className="flex w-full items-center gap-3 py-3 text-left hover:bg-surface-2"><span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-warning/10 text-warning"><Clock3 className="size-4" /></span><span className="min-w-0 flex-1"><span className="block text-sm font-medium">{pendingLeave} leave request{pendingLeave > 1 ? "s" : ""} need approval</span><span className="block text-xs text-muted-foreground">Requests route to the reporting manager first.</span></span><ChevronRight className="size-4 text-muted-foreground" /></button>}</> : <div className="flex items-center gap-3 py-4 text-xs text-muted-foreground"><ShieldCheck className="size-4 text-success" />Sensitive HR details are hidden for this role. Open My requests for your own status.</div>}</div></SectionCard>
      <SectionCard title="Quick actions" description="Common people operations"><div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-1"><QuickAction label="Add employee" icon={<UserPlus className="size-4" />} onClick={() => onNavigate("employees")} /><QuickAction label="Review attendance" icon={<Clock3 className="size-4" />} onClick={() => onNavigate("attendance")} /><QuickAction label="Approve leave" icon={<CheckCircle2 className="size-4" />} onClick={() => onNavigate("leave")} /><QuickAction label="Start payroll review" icon={<IndianRupee className="size-4" />} onClick={() => onNavigate("payroll")} /><QuickAction label="Open HR reports" icon={<FileText className="size-4" />} onClick={() => onNavigate("reports")} /></div></SectionCard>
    </div>
    <SectionCard title="Permission boundary" description="What this role can see"><div className="flex flex-wrap items-center gap-2"><Badge variant="success">{hrRoleLabels[role]}</Badge><span className="text-xs text-muted-foreground">{role === "employee" ? "Self-service only" : role === "reporting_manager" ? "Direct reports only" : role === "business_manager" ? "Authorised company summaries" : "HR operations in assigned scope"}</span></div></SectionCard>
  </div>;
}

function MetricCard({ label, value, detail, icon, tone = "accent" }: { label: string; value: string; detail: string; icon: React.ReactNode; tone?: "accent" | "success" | "warning" | "danger" }) {
  const toneClass = tone === "success" ? "bg-success-muted text-success" : tone === "warning" ? "bg-warning-muted text-warning" : tone === "danger" ? "bg-danger-muted text-danger" : "bg-accent-muted text-accent";
  return <Card><CardContent className="p-4"><div className="flex items-start justify-between gap-2"><span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span><span className={`flex size-8 items-center justify-center rounded-md ${toneClass}`}>{icon}</span></div><p className="mt-3 text-2xl font-semibold tracking-tight">{value}</p><p className="mt-1 text-xs text-muted-foreground">{detail}</p></CardContent></Card>;
}

function QuickAction({ label, icon, onClick }: { label: string; icon: React.ReactNode; onClick: () => void }) {
  return <Button variant="secondary" className="justify-start" onClick={onClick}>{icon}{label}<ArrowRight className="ml-auto size-3.5 text-muted-foreground" /></Button>;
}

function EmployeesView({ role, employees }: { role: HrDemoRole; employees: HrEmployee[] }) {
  const canManage = useCan(role, "employees.manage");
  const [query, setQuery] = React.useState("");
  const [formFor, setFormFor] = React.useState<HrEmployee | "new" | null>(null);
  const [archiving, setArchiving] = React.useState<HrEmployee | null>(null);
  const [showArchived, setShowArchived] = React.useState(false);
  const allEmployees = useHrPeopleStore((state) => state.employees);
  const [importOpen, setImportOpen] = React.useState(false);
  const [selectedEmployee, setSelectedEmployee] = React.useState<HrEmployee | null>(null);
  const updateEmployee = useHrPeopleStore((state) => state.updateEmployee);
  const filtered = (showArchived && canManage ? allEmployees : employees).filter((employee) => `${employee.name} ${employee.department} ${employee.title}`.toLowerCase().includes(query.toLowerCase()));
  return <div className="flex flex-col gap-4"><SectionCard title="Employee directory" description="One employee record shared across HR, Business Management and permitted workspaces. Sign-in and roles are set under Business Management → People & Access." action={canManage ? <div className="flex gap-2"><Button size="sm" variant="outline" onClick={() => setImportOpen(true)}>Import</Button><Button size="sm" onClick={() => setFormFor("new")}><Plus className="size-3.5" />Add employee</Button></div> : undefined}><div className="mb-4 flex flex-wrap items-center gap-2"><Input aria-label="Search people, teams or roles" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search people, teams or roles" className="max-w-sm" /><Badge variant="neutral">{filtered.length} visible</Badge>{canManage && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={showArchived} onChange={(event) => setShowArchived(event.target.checked)} />Show archived</label>}</div><div className="overflow-x-auto"><div className="min-w-[880px]"><div className="grid grid-cols-[1.4fr_1.2fr_1fr_1fr_0.9fr_0.8fr_80px] gap-3 border-b border-border px-2 py-2 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground"><span>Employee</span><span>Role</span><span>Department</span><span>Manager</span><span>Status</span><span>{salaryVisible(role) ? "Monthly pay" : "Onboarding"}</span><span /></div>{filtered.map((employee) => <div key={employee.id} className="grid grid-cols-[1.4fr_1.2fr_1fr_1fr_0.9fr_0.8fr_80px] items-center gap-3 border-b border-border px-2 py-3 text-xs last:border-0"><div className="flex items-center gap-2"><span className="flex size-8 items-center justify-center rounded-full bg-accent-muted text-[10px] font-semibold text-accent">{employee.name.split(" ").map((part) => part[0]).join("").slice(0, 2)}</span><span className="min-w-0"><span className="block truncate font-medium">{employee.name}</span><span className="block truncate text-[11px] text-muted-foreground">{employee.email}</span></span></div><span className="truncate">{employee.title}</span><span>{employee.department}</span><span className="truncate text-muted-foreground">{employee.managerName ?? "—"}</span><Badge variant={statusVariant(employee.status)}>{employee.status}</Badge><span>{salaryVisible(role) ? hrMoneyWhole(employee.salaryMonthly) : `${employee.onboardingPercent}% complete`}</span><div className="flex gap-1"><Button size="icon" variant="ghost" aria-label={`Open ${employee.name}`} onClick={() => setSelectedEmployee(employee)}><Eye className="size-3.5" /></Button>{canManage && <Button size="icon" variant="ghost" aria-label={`Edit ${employee.name}`} onClick={() => setFormFor(employee)}><Pencil className="size-3.5" /></Button>}{canManage && employee.status !== "archived" && <Button size="icon" variant="ghost" aria-label={`Archive ${employee.name}`} onClick={() => setArchiving(employee)}><MoreHorizontal className="size-3.5" /></Button>}{canManage && employee.status === "archived" && <Button size="sm" variant="outline" onClick={() => { updateEmployee(employee.id, { status: "active" }); toast.success(`${employee.name} restored`); }}>Restore</Button>}</div></div>)}</div>{!filtered.length && <p className="px-2 py-8 text-center text-sm text-muted-foreground">{query ? "No one matches your search." : "No employees in your view yet."}</p>}</div></SectionCard>{importOpen && <HrEmployeeImport actorId={demoActorId(role)} onClose={() => setImportOpen(false)} />}{formFor && <EmployeeFormDialog employee={formFor === "new" ? undefined : formFor} actorId={demoActorId(role)} onClose={() => setFormFor(null)} />}{archiving && <ArchiveEmployeeDialog employee={archiving} actorId={demoActorId(role)} onClose={() => setArchiving(null)} />}<EmployeeRecordDialog employee={selectedEmployee} canManage={canManage} showPay={salaryVisible(role)} onEdit={(employee) => { setSelectedEmployee(null); setFormFor(employee); }} onOpenChange={(open) => { if (!open) setSelectedEmployee(null); }} /></div>;
}

function EmployeeRecordDialog({ employee, canManage, showPay, onEdit, onOpenChange }: { employee: HrEmployee | null; canManage: boolean; showPay: boolean; onEdit: (employee: HrEmployee) => void; onOpenChange: (open: boolean) => void }) {
  const documents = useHrPeopleStore((state) => state.documents).filter((document) => document.employeeId === employee?.id);
  const tasks = useHrPeopleStore((state) => state.onboardingTasks).filter((task) => task.employeeId === employee?.id);
  const leave = useHrPeopleStore((state) => state.leaveRequests).filter((request) => request.employeeId === employee?.id);
  if (!employee) return null;
  return <Dialog open={Boolean(employee)} onOpenChange={onOpenChange}><DialogContent className="max-w-2xl"><DialogHeader><DialogTitle>{employee.name} · {employee.id.toUpperCase()}</DialogTitle><DialogDescription>{employee.title} · {employee.department} · {employee.branch} · reporting to {employee.managerName ?? "Business Owner"}</DialogDescription></DialogHeader><div className="grid gap-4 sm:grid-cols-2"><SectionCard title="Employment" description="One connected employee record"><div className="grid gap-2"><Detail label="Status" value={employee.status} /><Detail label="Joined" value={dateLabel(employee.joiningDate)} /><Detail label="Work email" value={employee.email} /><Detail label="Phone" value={employee.phone} /></div></SectionCard><SectionCard title="Lifecycle status" description="Onboarding to offboarding"><div className="grid gap-2"><Detail label="Onboarding" value={`${employee.onboardingPercent}% complete`} /><Detail label="Documents due" value={String(employee.documentsDue)} /><Detail label="Leave requests" value={String(leave.length)} /><Detail label="Manager" value={employee.managerName ?? "—"} /></div></SectionCard></div><SectionCard title="Linked records" description="The employee ID connects every HR record."><div className="flex flex-wrap gap-2"><Badge variant="info">{documents.length} documents</Badge><Badge variant="warning">{tasks.filter((task) => task.status !== "done").length} onboarding tasks open</Badge><Badge variant="neutral">{leave.length} leave requests</Badge></div><div className="mt-4 grid gap-2 sm:grid-cols-3"><div><p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Documents</p>{documents.slice(0, 4).map((document) => <p key={document.id} className="truncate text-xs">{document.name} · <span className="text-muted-foreground">{document.signatureStatus}</span></p>)}{documents.length > 4 && <p className="text-xs text-muted-foreground">+{documents.length - 4} more</p>}</div><div><p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Onboarding</p>{tasks.slice(0, 4).map((task) => <p key={task.id} className="truncate text-xs">{task.title} · <span className="text-muted-foreground">{task.status.replace("_", " ")}</span></p>)}{tasks.length > 4 && <p className="text-xs text-muted-foreground">+{tasks.length - 4} more</p>}</div><div><p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Requests</p>{leave.slice(0, 4).map((request) => <p key={request.id} className="truncate text-xs">{request.type} leave · <span className="text-muted-foreground">{request.status}</span></p>)}{leave.length > 4 && <p className="text-xs text-muted-foreground">+{leave.length - 4} more</p>}</div></div></SectionCard><SectionCard title="Career history" description="Promotions, transfers and pay changes that are in effect."><CareerHistory employee={employee} showPay={showPay} /></SectionCard><DialogFooter className="gap-2">{canManage && <><Button variant="outline" asChild><Link href="/workspace/hr-people?view=promotions&workspace=hr-people">Promote or change role</Link></Button><Button variant="outline" onClick={() => onEdit(employee)}>Edit record</Button></>}<Button onClick={() => onOpenChange(false)}>Close</Button></DialogFooter></DialogContent></Dialog>;
}

function TeamView({ role }: { role: HrDemoRole }) {
  const employees = useHrPeopleStore((state) => state.employees).filter((employee) => role === "reporting_manager" ? employee.managerId === demoActorId(role) : employee.managerId !== null);
  const leaveRequests = useHrPeopleStore((state) => state.leaveRequests);
  const attendance = useHrPeopleStore((state) => state.attendance);
  const todayIst = companyDay();
  const teamIds = new Set(employees.map((e) => e.id));
  const outToday = leaveRequests.filter((r) => r.status === "approved" && teamIds.has(r.employeeId) && r.from <= todayIst && todayIst <= r.to);
  const outIds = new Set(outToday.map((r) => r.employeeId));
  const pendingLeave = leaveRequests.filter((r) => teamIds.has(r.employeeId) && (r.status === "pending" || r.status === "needs_clarification")).length;
  const todayAttendance = attendance.filter((r) => teamIds.has(r.employeeId) && r.date === todayIst);
  const presentToday = todayAttendance.filter((r) => r.status === "present" || r.status === "late").length;
  return <div className="flex flex-col gap-5">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {[["Team size", employees.length, `${employees.filter((e) => e.status === "active").length} active`],
        ["Present today", todayAttendance.length ? `${presentToday}/${todayAttendance.length}` : "—", todayAttendance.length ? `${Math.round((presentToday / todayAttendance.length) * 100)}%` : "No records"],
        ["On leave today", outIds.size, outIds.size ? [...outIds].map((id) => employees.find((e) => e.id === id)?.name?.split(" ")[0]).filter(Boolean).join(", ") : "Everyone is in"],
        ["Pending approvals", pendingLeave, "Leave requests from your team"],
      ].map(([label, value, hint]) => <div key={label as string} className="border border-border bg-surface p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-2 text-2xl font-semibold tracking-tight">{value}</p><p className="mt-1 text-xs text-muted-foreground">{hint}</p></div>)}
    </div>
    <SectionCard title="My Team" description="The reporting hierarchy controls which people and approvals are visible."><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{employees.map((employee) => { const isOut = outIds.has(employee.id); const att = todayAttendance.find((r) => r.employeeId === employee.id); return <div key={employee.id} className="rounded-lg border border-border bg-surface-2 p-3"><div className="flex items-center gap-3"><span className={`flex size-9 items-center justify-center rounded-full text-xs font-semibold ${isOut ? "bg-warning-muted text-warning" : "bg-accent-muted text-accent"}`}>{employee.name.split(" ").map((part) => part[0]).join("").slice(0, 2)}</span><span className="min-w-0 flex-1"><span className="block truncate text-sm font-medium">{employee.name}</span><span className="block truncate text-xs text-muted-foreground">{employee.title}</span></span><Badge variant={isOut ? "warning" : statusVariant(employee.status)}>{isOut ? "on leave" : employee.status}</Badge></div><div className="mt-3 flex items-center justify-between text-xs text-muted-foreground"><span>{employee.department}</span>{att ? <span className={att.status === "present" ? "text-success" : att.status === "late" ? "text-warning" : "text-muted-foreground"}>{att.checkIn ? `In ${att.checkIn}` : att.status}</span> : <span>{employee.onboardingPercent < 100 ? `${employee.onboardingPercent}% onboarded` : employee.location || employee.branch}</span>}</div></div>; })}</div></SectionCard>
  </div>;
}

function RuleRow({ label, value }: { label: string; value: string }) { return <div className="flex items-center justify-between gap-3 border-b border-border/60 py-2 last:border-0"><span className="text-xs text-muted-foreground">{label}</span><span className="text-xs font-medium">{value}</span></div>; }

function MyProfileView({ role }: { role: HrDemoRole }) {
  const employee = useHrPeopleStore((state) => state.employees).find((item) => item.id === demoActorId(role));
  const documents = useHrPeopleStore((state) => state.documents).filter((document) => document.employeeId === employee?.id);
  const tasks = useHrPeopleStore((state) => state.onboardingTasks).filter((task) => task.employeeId === employee?.id);
  if (!employee) return <EmptyCard text="This account is not linked to an employee record. Ask HR to link your account." />;
  return <div className="flex flex-col gap-4"><p className="text-xs text-muted-foreground">This is your employee record. Your name, phone, password and the emails Janus sends you are in <Link href="/account?tab=profile&workspace=hr-people" className="font-medium text-accent hover:underline">My account</Link>, the same in every workspace.</p><SectionCard title={`${employee.name} · ${employee.id.toUpperCase()}`} description="Your single employee record connects personal details, documents, requests, payroll and lifecycle status. To change these details, ask HR."><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4"><Detail label="Work email" value={employee.email} /><Detail label="Phone" value={employee.phone} /><Detail label="Role" value={employee.title} /><Detail label="Department" value={employee.department} /><Detail label="Branch" value={employee.branch} /><Detail label="Joining date" value={dateLabel(employee.joiningDate)} /><Detail label="Reporting manager" value={employee.managerName ?? "Business Owner"} /><Detail label="Employment status" value={employee.status} /><Detail label="PAN" value={employee.pan ?? "Not added"} /><Detail label="UAN" value={employee.uan ?? "Not added"} /><Detail label="Salary account" value={employee.bankAccountLast4 ? `${employee.bankName ?? "Account"} ending ${employee.bankAccountLast4}` : "Not added"} /><Detail label="Tax regime" value={employee.taxRegime === "old" ? "Old" : "New"} /></div></SectionCard><div className="grid gap-4 lg:grid-cols-3"><SectionCard title="My documents" description="Only documents assigned to this employee."><div className="flex flex-col gap-2">{documents.length ? documents.map((document) => <div key={document.id} className="flex items-center gap-2 rounded-md border border-border p-2"><FileText className="size-4 text-accent" /><span className="min-w-0 flex-1"><span className="block truncate text-xs font-medium">{document.name}</span><span className="block text-[11px] text-muted-foreground">{document.signatureStatus.replace("_", " ")}</span></span><Badge variant={statusVariant(document.signatureStatus)}>{document.signatureStatus}</Badge></div>) : <EmptyCard text="No documents assigned." />}</div></SectionCard><SectionCard title="Onboarding progress" description="Tasks owned by you or your manager."><div className="flex items-center gap-3"><div className="h-2 flex-1 overflow-hidden rounded-full bg-surface-3"><div className="h-full rounded-full bg-accent" style={{ width: `${employee.onboardingPercent}%` }} /></div><span className="text-sm font-semibold">{employee.onboardingPercent}%</span></div><div className="mt-3 flex flex-col gap-2">{tasks.map((task) => <div key={task.id} className="flex items-center gap-2 text-xs"><span className={task.status === "done" ? "text-success" : "text-warning"}>{task.status === "done" ? "✓" : "•"}</span><span className="flex-1">{task.title}</span><span className="text-muted-foreground">{task.status.replace("_", " ")}</span></div>)}</div></SectionCard><SectionCard title="My access" description="Workspace access is assigned independently."><div className="flex flex-wrap gap-2"><Badge variant="success">HR & People</Badge>{canSeeBusinessSummary(role) && <Badge variant="info">Business Management</Badge>}<Badge variant="neutral">CRM by assignment</Badge></div><p className="mt-3 text-[11px] text-muted-foreground">Salary and restricted documents remain hidden unless explicitly authorised.</p></SectionCard></div></div>;
}

function ComplianceView({ role }: { role: HrDemoRole }) {
  const items = useHrPeopleStore((state) => state.complianceItems);
  const updateCompliance = useHrPeopleStore((state) => state.updateCompliance);
  const canAct = ["owner", "hr_manager", "payroll_admin"].includes(role as string);
  return <div className="flex flex-col gap-4"><SectionCard title="HR compliance calendar" description="Statutory checklist for PF, ESI, Professional Tax and TDS. Dates are review prompts until connected to a filing provider." action={<Badge variant="info">FY 2026–27 · India</Badge>}><div className="grid gap-3 sm:grid-cols-2">{items.map((item) => <div key={item.id} className="rounded-lg border border-border bg-surface-2 p-4"><div className="flex items-start gap-3"><span className={`flex size-8 shrink-0 items-center justify-center rounded-md ${item.status === "attention" ? "bg-danger/10 text-danger" : item.status === "due" ? "bg-warning-muted text-warning" : "bg-success-muted text-success"}`}><ShieldCheck className="size-4" /></span><div className="min-w-0 flex-1"><div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold">{item.title}</p><Badge variant={statusVariant(item.status)}>{item.status}</Badge></div><p className="mt-1 text-xs text-muted-foreground">{item.jurisdiction} · due {dateLabel(item.dueAt)}</p><p className="mt-2 text-xs leading-5 text-muted-foreground">{item.detail}</p><div className="mt-3 flex items-center justify-between"><span className="text-[11px] text-muted-foreground">Owner: {item.ownerName}</span>{canAct && item.status !== "filed" && <Button size="sm" variant="secondary" onClick={() => { updateCompliance(item.id, "filed"); toast.success(`${item.title} marked as filed`); }}>Mark filed</Button>}</div></div></div></div>)}</div></SectionCard><SectionCard title="Compliance controls" description="Permissions and evidence are kept with each filing record."><div className="grid gap-2 sm:grid-cols-3"><Detail label="Financial year" value="1 Apr – 31 Mar" /><Detail label="Payroll review" value="Human approval required" /><Detail label="Data retention" value="7 years · configurable" /></div></SectionCard></div>;
}

function HrSettingsView({ role }: { role: HrDemoRole }) {
  const settings = useHrOperationsStore((state) => state.settings);
  const chain = settings.approvalChain === "manager_hr" ? "Reporting manager → HR" : "Reporting manager";
  return <div className="grid gap-4 lg:grid-cols-2"><SectionCard title="Approval chains" description="Leave and expenses follow the chain in Time & leave policy above."><div className="flex flex-col gap-2"><RuleRow label="Leave" value={chain} /><RuleRow label="Attendance corrections" value="Reporting manager" /><RuleRow label="Expenses" value={`${chain} → Finance pays`} /><RuleRow label="Exit clearance" value="Manager, HR, Finance, IT, Operations" /></div></SectionCard><SectionCard title="Payroll & statutory defaults" description="Payroll works out provident fund, ESI, professional tax and TDS (new regime) for each month. Filing the returns is done outside Janus."><div className="grid gap-2 sm:grid-cols-2"><Detail label="Currency" value="INR (₹)" /><Detail label="Financial year" value="April – March" /><Detail label="Payroll day" value={`${settings.payrollDay}th of the month`} /><Detail label="Statutory filing" value="Not connected" /></div></SectionCard><SectionCard title="Employee privacy" description="Who can see sensitive information."><div className="flex flex-col gap-3"><RuleRow label="Salary & tax documents" value="Payroll admin, HR and owner" /><RuleRow label="Performance ratings" value="Employee (once completed), manager, HR" /><RuleRow label="Policy Q&A" value="Policy documents only. No personal records" /></div></SectionCard><SectionCard title="Notifications" description="How people hear about requests and decisions."><p className="text-sm text-muted-foreground">Updates appear inside Janus. WhatsApp and email notifications for HR aren&apos;t connected yet, so no messages are sent.</p><p className="mt-3 text-[11px] text-muted-foreground">Viewing as {hrRoleLabels[role]}. Change the rules above in Time &amp; leave policy.</p></SectionCard></div>;
}

function Detail({ label, value }: { label: string; value: string }) { return <div className="rounded-md border border-border bg-surface-2 p-3"><span className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span><p className="mt-1 text-sm font-medium">{value}</p></div>; }
function EmptyCard({ text }: { text: string }) { return <Card><CardContent className="py-14 text-center text-sm text-muted-foreground">{text}</CardContent></Card>; }
