"use client";

import { useState } from "react";
import { Variable } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { CRM_VARIABLES } from "./constants";

export function VariablePicker({ onInsert }: { onInsert: (variable: string) => void }) {
  const [open, setOpen] = useState(false);
  const groups = CRM_VARIABLES.reduce<Record<string, typeof CRM_VARIABLES>>((acc, v) => {
    (acc[v.group] ??= []).push(v);
    return acc;
  }, {});

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" className="gap-1.5 text-xs">
          <Variable className="size-3.5" /> Insert Variable
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-64 p-0" align="start">
        <div className="max-h-72 overflow-auto p-1">
          {Object.entries(groups).map(([group, vars]) => (
            <div key={group}>
              <div className="px-2 py-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{group}</div>
              {vars.map((v) => (
                <button
                  key={v.key}
                  className="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-xs hover:bg-surface-2"
                  onClick={() => { onInsert(`{{${v.key}}}`); setOpen(false); }}
                >
                  <span className="font-mono text-[10px] text-accent">{`{{${v.key}}}`}</span>
                  <span className="text-muted-foreground">{v.label}</span>
                </button>
              ))}
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}
