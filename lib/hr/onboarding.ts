import type { HrOnboardingTask } from "@/lib/types";

/**
 * The standard joiner checklist, each task due a number of days from the joining date: paperwork
 * and the offer before the first day, the laptop and access on it, payroll in the first week. A
 * task due before today shows overdue, so a late start is visible instead of moving the dates.
 */
export const standardTasks: { title: string; ownerRole: HrOnboardingTask["ownerRole"]; fromJoining: number }[] = [
  { title: "Send offer and employment agreement", ownerRole: "hr", fromJoining: -7 },
  { title: "Upload identity and bank account proof", ownerRole: "employee", fromJoining: -3 },
  { title: "Sign NDA and policy acknowledgements", ownerRole: "employee", fromJoining: -1 },
  { title: "Assign reporting manager and first-week plan", ownerRole: "manager", fromJoining: -1 },
  { title: "Set up laptop, email and workspace access", ownerRole: "it", fromJoining: 0 },
  { title: "Create payroll profile", ownerRole: "finance", fromJoining: 7 },
];

/** A joiner's standard checklist, dated from their joining date (YYYY-MM-DD). */
export function standardChecklist(employee: { id: string; name: string; joiningDate: string }): HrOnboardingTask[] {
  return standardTasks.map((item) => {
    const due = new Date(`${employee.joiningDate}T12:00:00`);
    due.setDate(due.getDate() + item.fromJoining);
    return { id: `onb-${crypto.randomUUID()}`, employeeId: employee.id, employeeName: employee.name, title: item.title, ownerRole: item.ownerRole, status: "todo", dueAt: due.toLocaleDateString("en-CA") };
  });
}
