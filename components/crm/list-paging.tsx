"use client";

import { useCallback, useState } from "react";
import { ChevronLeft, ChevronRight, Download } from "lucide-react";
import { toast } from "sonner";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { formatNumber } from "@/lib/format";
import { apiFetch } from "@/lib/api/client";

/**
 * Pages of a list the API pages by cursor (`after_id`): a stack of where each page started, so
 * Previous goes back exactly. Starts again at page one whenever `resetKey` (the filters) changes.
 */
export function useCursorPages(resetKey: string) {
  const [state, setState] = useState<{ key: string; stack: string[] }>({ key: resetKey, stack: ["0"] });
  const stack = state.key === resetKey ? state.stack : ["0"];
  const next = useCallback((cursor: string) => setState({ key: resetKey, stack: [...stack, cursor] }), [resetKey, stack]);
  const prev = useCallback(() => setState({ key: resetKey, stack: stack.length > 1 ? stack.slice(0, -1) : stack }), [resetKey, stack]);
  const first = useCallback(() => setState({ key: resetKey, stack: ["0"] }), [resetKey]);
  return { after: stack[stack.length - 1], page: stack.length, next, prev, first };
}

/**
 * "26–50 of 1,240" with Previous and Next. `before`, when the server says how many rows come
 * before this page, places the range even after rows on earlier pages have gone.
 */
export function ListPager({
  page,
  perPage,
  shown,
  total,
  before,
  noun,
  onPrev,
  onNext,
  prevDisabled,
  nextDisabled,
  className,
  children,
}: {
  page: number;
  perPage: number;
  shown: number;
  total: number | null;
  before?: number | null;
  noun: [string, string];
  onPrev: () => void;
  onNext: () => void;
  prevDisabled?: boolean;
  nextDisabled?: boolean;
  className?: string;
  children?: React.ReactNode;
}) {
  const offset = before ?? (page - 1) * perPage;
  const start = shown === 0 ? 0 : offset + 1;
  const end = offset + shown;
  const more = total !== null ? end < total : shown === perPage;
  const word = (total ?? shown) === 1 ? noun[0] : noun[1];
  return (
    <div className={cn("flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2 sm:px-6", className)}>
      <div className="flex items-center gap-2 text-[11px] tabular-nums text-muted-foreground">
        {children}
        <span>
          {shown === 0 ? `No ${noun[1]}` : total !== null ? `${formatNumber(start)}–${formatNumber(end)} of ${formatNumber(total)} ${word}` : `${start}–${end} ${word}`}
        </span>
      </div>
      <div className="flex items-center gap-1">
        <button type="button" disabled={page <= 1 || prevDisabled} onClick={onPrev} className="inline-flex items-center gap-1 px-2 py-1 text-xs text-muted-foreground transition-colors enabled:hover:bg-surface-2 enabled:hover:text-foreground disabled:opacity-30">
          <ChevronLeft className="size-3" /> Previous
        </button>
        <button type="button" disabled={!more || nextDisabled} onClick={onNext} className="inline-flex items-center gap-1 px-2 py-1 text-xs font-medium text-muted-foreground transition-colors enabled:hover:bg-surface-2 enabled:hover:text-foreground disabled:opacity-30">
          Next <ChevronRight className="size-3" />
        </button>
      </div>
    </div>
  );
}

/**
 * Fetch a list export and save it, then say how many rows went out, or warn when the server
 * stopped at its row limit (the API's X-Export-Rows / X-Export-Truncated). Never throws: a
 * failure is a toast.
 */
export async function downloadExport(path: string, fallbackName: string, noun: string): Promise<void> {
  try {
    const response = await apiFetch(path);
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(body?.error?.message || "The export could not be made. Please try again.");
    }
    const blob = await response.blob();
    const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "")?.[1] || fallbackName;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
    const rows = response.headers.get("x-export-rows");
    const cut = response.headers.get("x-export-truncated");
    if (cut) toast.warning(`Exported the first ${formatNumber(Number(cut))} rows. Narrow the filters to export the rest.`);
    else toast.success(`Exported ${formatNumber(Number(rows ?? 0))} ${noun}`);
  } catch (error) {
    toast.error(error instanceof Error ? error.message : "The export could not be made.");
  }
}

/**
 * Download the list as it is filtered, as CSV or Excel. The server applies the same filters and
 * the same reach as the list, so the file holds every matching row, not just this page.
 */
export function ExportMenu({ kind, query, total }: { kind: "leads" | "deals" | "customers" | "activities" | "quotes"; query: string; total?: number | null }) {
  const [busy, setBusy] = useState(false);
  const download = async (format: "csv" | "xlsx") => {
    setBusy(true);
    await downloadExport(`/crm/exports/${kind}?${query}${query ? "&" : ""}format=${format}`, `janus-${kind}.${format}`, kind);
    setBusy(false);
  };
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button size="sm" variant="ghost" disabled={busy} className="gap-1.5 text-muted-foreground hover:text-foreground">
          <Download className="size-3.5" />
          {busy ? "Exporting…" : "Export"}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <p className="px-2 py-1.5 text-[11px] text-muted-foreground">
          {total != null ? `All ${formatNumber(total)} matching ${kind}, with these filters` : `Every matching row, with these filters`}
        </p>
        <DropdownMenuItem onSelect={() => void download("csv")}>CSV (.csv)</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void download("xlsx")}>Excel (.xlsx)</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
