import Link from "next/link";
import {
  CalendarClock, Clock, Eye, MoreHorizontal, Phone, User,
} from "lucide-react";
import { cn, formatCurrencyINR, formatRelativeTime } from "@/lib/utils";
import type { Deal } from "@/lib/api/types";
import type { PipelineStage } from "@/lib/hooks/use-pipeline-config";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { formatDate } from "@/lib/format";
import { formatPhone } from "@/lib/phone";

export function DealCard({ deal, writable, busy, today, sessionUserId, sessionUserName, stageColor, stages, onEdit, onMove, onDragStart, onDragEnd }: {
  deal: Deal; writable: boolean; busy: boolean; today: string;
  sessionUserId: string; sessionUserName: string; stageColor: string;
  stages: PipelineStage[];
  onEdit: () => void; onMove: (stage: string) => void;
  onDragStart: (e: React.DragEvent) => void; onDragEnd: () => void;
}) {
  const overdue = deal.expectedCloseAt && deal.expectedCloseAt < today && !["won", "lost"].includes(deal.stage);
  const ownerDisplay = deal.ownerId === sessionUserId ? sessionUserName : deal.ownerName || "Unassigned";
  const customerDisplay = deal.company || deal.customerName || "";

  return (
    <article
      draggable={writable && !busy}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      className="group flex flex-col gap-1.5 border border-border bg-surface p-3 shadow-sm transition-shadow hover:shadow-md cursor-pointer"
      onClick={onEdit}
    >
      <div className="flex items-start justify-between gap-1.5">
        <div className="min-w-0 flex-1">
          <p className="truncate text-[13px] font-semibold text-foreground">{deal.name}</p>
          {customerDisplay && <p className="truncate text-[11px] text-muted-foreground">{customerDisplay}</p>}
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" onClick={(e) => e.stopPropagation()} className="shrink-0 p-0.5 text-muted-foreground/40 opacity-0 transition-opacity group-hover:opacity-100 hover:text-foreground">
              <MoreHorizontal className="size-3.5" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
            <DropdownMenuItem asChild><Link href={`/deals/${deal.id}`}><Eye className="size-3.5 mr-2" />View details</Link></DropdownMenuItem>
            {writable && (
              <>
                <DropdownMenuSeparator />
                {stages.filter((s) => s.key !== deal.stage).map((s) => (
                  <DropdownMenuItem key={s.key} onSelect={() => onMove(s.key)}>
                    <span className={cn("size-2 rounded-full mr-2", s.color)} />
                    Move to {s.label}
                  </DropdownMenuItem>
                ))}
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {deal.phone && (
        <div className="flex items-center gap-1.5 text-[11px] text-foreground/80">
          <Phone className="size-3 shrink-0 text-success" />
          <span className="tabular-nums">{formatPhone(deal.phone)}</span>
        </div>
      )}

      {deal.amount != null && <p className="text-sm font-bold tabular-nums">{formatCurrencyINR(Number(deal.amount), false)}</p>}

      {deal.nextStep && (
        <p className="line-clamp-2 text-[11px] text-foreground/80" title={deal.nextStep}>
          <span className="font-medium text-accent">Next: </span>{deal.nextStep}
        </p>
      )}

      {/* Expected close: plain text like the rest of the card; "overdue" says it in words. */}
      {deal.expectedCloseAt && (
        <div className={cn("flex items-center gap-1.5 text-[11px]", overdue ? "font-semibold text-danger" : "text-foreground/80")}>
          <CalendarClock className={cn("size-3 shrink-0", !overdue && "text-info")} />
          <span>
            Close {formatDate(deal.expectedCloseAt, { day: "numeric", month: "short" })}
            {overdue && " · overdue"}
          </span>
        </div>
      )}

      <div className="flex items-center justify-between gap-2 border-t border-border/40 pt-1.5">
        <div className={cn("flex items-center gap-1.5 min-w-0 text-[10px]", deal.ownerId ? "text-foreground/80" : "font-medium text-warning")}>
          <User className={cn("size-3.5 shrink-0", deal.ownerId && "text-violet-500 dark:text-violet-400")} />
          <span className="truncate">{ownerDisplay}</span>
        </div>
        <span className="flex items-center gap-0.5 text-[10px] text-muted-foreground shrink-0">
          <Clock className="size-2.5" />
          {formatRelativeTime(deal.updatedAt)}
        </span>
      </div>
    </article>
  );
}
