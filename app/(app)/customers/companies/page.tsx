"use client";

import Link from "next/link";
import { useState } from "react";
import { Building2 } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import { PageHeader } from "@/components/shared/page-header";
import { SearchInput } from "@/components/shared/search-input";
import { EmptyState } from "@/components/shared/empty-state";
import { CustomerViewSwitch } from "@/components/crm/customer-view-switch";
import { formatCurrencyINR, formatRelativeTime } from "@/lib/utils";

interface CompanyRow {
  id: string;
  name: string;
  gstin: string | null;
  ownerName: string | null;
  contacts: number;
  openDeals: number;
  openValue: string;
  wonValue: string;
  lastActivityAt: string | null;
}

const PAGE = 50;

/** Company customers: the businesses buying, with their people, open deals and won value. */
export default function CompaniesPage() {
  const [query, setQuery] = useState("");
  const [after, setAfter] = useState<string[]>([]);
  const cursor = after.at(-1) ?? "0";
  const rows = useApi<CompanyRow[]>(`/accounts?limit=${PAGE}&after_id=${cursor}${query ? `&q=${encodeURIComponent(query)}` : ""}`);
  const list = rows.data ?? [];

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Customers" description="Companies you sell to, with everyone who buys for them." />
      <CustomerViewSwitch />
      <div className="flex items-center gap-3 border-b border-border px-4 pb-3 md:px-6">
        <SearchInput
          value={query}
          onChange={(value) => { setQuery(value); setAfter([]); }}
          placeholder="Search by company or GSTIN…"
          className="w-full sm:w-72"
        />
      </div>
      {rows.error && <p role="alert" className="mx-4 mt-3 text-sm text-danger md:mx-6">{rows.error}</p>}
      <div className="flex-1 overflow-auto">
        {!rows.data && !rows.error ? (
          <p className="px-6 py-8 text-sm text-muted-foreground">Loading…</p>
        ) : list.length === 0 ? (
          <EmptyState icon={Building2} title="No companies yet" description="Add a company name to a customer and they are grouped here." />
        ) : (
          <>
            {/* Phones: cards */}
            <div className="space-y-2 p-4 md:hidden">
              {list.map((c) => (
                <Link key={c.id} href={`/customers/companies/${c.id}`} className="block border border-border bg-surface p-3">
                  <p className="font-medium">{c.name}</p>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {c.contacts} {c.contacts === 1 ? "person" : "people"} · {c.openDeals} open · {formatCurrencyINR(Number(c.openValue))}
                  </p>
                </Link>
              ))}
            </div>
            {/* Larger screens: table */}
            <table className="hidden w-full text-left text-[13px] md:table">
              <thead className="sticky top-0 border-b border-border bg-surface text-[11px] text-muted-foreground">
                <tr>
                  <th className="px-6 py-2 font-medium">Company</th>
                  <th className="px-3 py-2 font-medium">GSTIN</th>
                  <th className="px-3 py-2 text-right font-medium">People</th>
                  <th className="px-3 py-2 text-right font-medium">Open deals</th>
                  <th className="px-3 py-2 text-right font-medium">Open value</th>
                  <th className="px-3 py-2 text-right font-medium">Won</th>
                  <th className="px-3 py-2 font-medium">Owner</th>
                  <th className="px-6 py-2 font-medium">Activity</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {list.map((c) => (
                  <tr key={c.id} className="hover:bg-surface-2/60">
                    <td className="px-6 py-2.5">
                      <Link href={`/customers/companies/${c.id}`} className="font-medium hover:underline">{c.name}</Link>
                    </td>
                    <td className="px-3 py-2.5 font-mono text-xs text-muted-foreground">{c.gstin ?? "—"}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums">{c.contacts}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums">{c.openDeals}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums">{formatCurrencyINR(Number(c.openValue))}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums">{formatCurrencyINR(Number(c.wonValue))}</td>
                    <td className="px-3 py-2.5 text-muted-foreground">{c.ownerName ?? "—"}</td>
                    <td className="px-6 py-2.5 text-muted-foreground">{c.lastActivityAt ? formatRelativeTime(c.lastActivityAt) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="flex items-center justify-end gap-2 px-6 py-3 text-xs">
              <button type="button" disabled={!after.length} onClick={() => setAfter((a) => a.slice(0, -1))} className="border border-border px-3 py-1 disabled:opacity-40">Previous</button>
              <button type="button" disabled={list.length < PAGE} onClick={() => setAfter((a) => [...a, list[list.length - 1].id])} className="border border-border px-3 py-1 disabled:opacity-40">Next</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
