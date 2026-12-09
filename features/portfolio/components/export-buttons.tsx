"use client";

import Link from "next/link";
import { Download, Lock, Printer } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useSession } from "@/components/auth/session-provider";
import { usePlanLock } from "@/components/shared/plan-lock";
import { boardPack } from "@/features/portfolio/lib/board-pack";
import type { PortfolioCompany, PortfolioPeriod } from "@/features/portfolio/types";

export function ExportButtons({ list, period }: { list: PortfolioCompany[]; period: PortfolioPeriod }) {
  const plan = usePlanLock("board_pack");
  const owner = useSession().role === "owner";
  const download = () => {
    const blob = new Blob([boardPack(list, period)], { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `portfolio-${period.key}-${period.end}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  };
  const pack = !plan
    ? <Button size="sm" variant="outline" onClick={download}><Download className="mr-1 size-4" />Board pack (CSV)</Button>
    : owner
      ? <Button asChild size="sm" variant="outline"><Link href="/portfolio?view=billing"><Lock className="mr-1 size-4" />Board pack: upgrade to {plan}</Link></Button>
      : <Button size="sm" variant="outline" disabled title={`The board pack is in the ${plan} plan. Ask the Owner to upgrade.`}><Lock className="mr-1 size-4" />Board pack ({plan} plan)</Button>;
  return <div className="flex gap-2 print:hidden">{pack}<Button size="sm" variant="outline" onClick={() => window.print()}><Printer className="mr-1 size-4" />Print / Save PDF</Button></div>;
}
