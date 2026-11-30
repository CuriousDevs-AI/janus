"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";

/** People are individual customers; companies group the people who buy for one business. */
export function CustomerViewSwitch() {
  const path = usePathname();
  const companies = path.startsWith("/customers/companies");
  const tab = (href: string, label: string, active: boolean) => (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "border px-3 py-1.5 text-xs font-medium",
        active ? "border-primary bg-primary text-primary-foreground" : "border-border bg-surface-2 text-muted-foreground hover:bg-surface-3",
      )}
    >
      {label}
    </Link>
  );
  return (
    <div className="flex gap-1 px-4 pb-3 md:px-6">
      {tab("/customers", "People", !companies)}
      {tab("/customers/companies", "Companies", companies)}
    </div>
  );
}
