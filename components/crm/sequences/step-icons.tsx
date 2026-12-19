import type { StepKind } from "@/lib/api/sequences-types";
import { KIND } from "./format";

/** The steps of a sequence as a small row of channel icons. */
export function StepIcons({ kinds }: { kinds: StepKind[] }) {
  if (!kinds.length) return <span className="text-xs text-muted-foreground">No steps yet</span>;
  return (
    <span className="flex flex-wrap items-center gap-1" aria-label={kinds.map((k) => KIND[k].label).join(", ")}>
      {kinds.map((k, i) => {
        const Icon = KIND[k].icon;
        return (
          <span key={i} className="flex items-center gap-1">
            {i > 0 && <span className="h-px w-2 bg-border" aria-hidden />}
            <span className="inline-flex size-6 items-center justify-center border border-border bg-surface-2" title={KIND[k].label}>
              <Icon className={`size-3.5 ${KIND[k].tone}`} />
            </span>
          </span>
        );
      })}
    </span>
  );
}
