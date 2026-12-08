import { useMemo } from "react";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { activeTypes, leaveBalance, limitedTypes, typeLabel, typeName } from "@/lib/hr-leave";
import { todayIst } from "@/lib/hr-import";

/** Leave types, names and balances for the current settings, requests and HR adjustments. */
export function useLeaveTypes() {
  const settings = useHrOperationsStore((state) => state.settings);
  const adjustments = useHrOperationsStore((state) => state.leaveAdjustments);
  const requests = useHrPeopleStore((state) => state.leaveRequests);
  const employees = useHrPeopleStore((state) => state.employees);
  return useMemo(() => ({
    settings,
    adjustments,
    name: (id: string) => typeName(settings, id),
    label: (id: string) => typeLabel(settings, id),
    active: activeTypes(settings),
    limited: limitedTypes(settings),
    balance: (employeeId: string, type: string, ignoreId?: string) => {
      const emp = employees.find((item) => item.id === employeeId);
      return leaveBalance(requests, employeeId, type, settings, todayIst(), ignoreId, adjustments, emp?.joiningDate);
    },
  }), [settings, adjustments, requests, employees]);
}
