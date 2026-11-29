"use client";

import { useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Bookmark, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

type View = { id: string; list: string; name: string; query: string };
const PLACE = new Set(["workspace", "crm", "after", "new", "open"]);

/** The list's filters as they are in the link, without where the page is. */
function filtersOf(params: URLSearchParams): string {
  const out = new URLSearchParams();
  for (const [key, value] of params.entries()) if (!PLACE.has(key)) out.set(key, value);
  return out.toString();
}

/**
 * Your own named views of a list (filters and sort), kept on the server so they open on any
 * device. Opening one puts its filters in the link; the CRM chosen at the top stays as it is.
 */
export function SavedViews({ list }: { list: "leads" | "deals" | "customers" | "activities" | "quotes" }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const views = useApi<View[]>(`/crm/views?list=${list}`);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const current = filtersOf(new URLSearchParams(params.toString()));
  const active = (views.data ?? []).find((v) => v.query === current && current !== "");

  const apply = (query: string) => {
    const keep = new URLSearchParams();
    for (const key of ["workspace", "crm"]) { const value = params.get(key); if (value) keep.set(key, value); }
    const next = new URLSearchParams(query);
    keep.forEach((value, key) => next.set(key, value));
    router.push(`${pathname}?${next.toString()}`, { scroll: false });
    setOpen(false);
  };

  async function save() {
    if (!name.trim()) return;
    setSaving(true);
    try {
      await api("/crm/views", { method: "POST", body: JSON.stringify({ list, name: name.trim(), query: current }) });
      toast.success(`View "${name.trim()}" saved`);
      setName("");
      views.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setSaving(false);
    }
  }

  async function remove(view: View) {
    try {
      await api(`/crm/views/${view.id}`, { method: "DELETE" });
      views.reload();
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button type="button" className={`inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors ${active ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
          <Bookmark className="size-3" />{active ? active.name : "Views"}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 p-0">
        <div className="border-b border-border px-3 py-2"><p className="text-xs font-semibold">Your saved views</p></div>
        <ul className="max-h-60 overflow-y-auto p-1">
          {(views.data ?? []).length === 0 && <li className="px-2 py-1.5 text-xs text-muted-foreground">None yet. Filter the list, then save it here.</li>}
          {(views.data ?? []).map((view) => (
            <li key={view.id} className="group flex items-center gap-1">
              <button type="button" onClick={() => apply(view.query)} className={`flex-1 truncate px-2 py-1.5 text-left text-xs hover:bg-surface-2 ${view.id === active?.id ? "font-semibold" : ""}`}>{view.name}</button>
              <button type="button" aria-label={`Remove ${view.name}`} onClick={() => void remove(view)} className="p-1 text-muted-foreground opacity-60 hover:text-danger group-hover:opacity-100"><Trash2 className="size-3" /></button>
            </li>
          ))}
        </ul>
        <form className="flex gap-1.5 border-t border-border p-2" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={current ? "Name these filters" : "Filter the list first"} disabled={!current} maxLength={60} className="h-8 text-xs" aria-label="View name" />
          <Button type="submit" size="sm" disabled={!current || !name.trim() || saving}>Save</Button>
        </form>
      </PopoverContent>
    </Popover>
  );
}
