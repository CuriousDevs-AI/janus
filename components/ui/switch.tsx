"use client";

import * as React from "react";
import * as SwitchPrimitive from "@radix-ui/react-switch";
import { cn } from "@/lib/utils";

/** The id of the text a switch sits beside (SettingRow), which names it unless it has its own name. */
const SwitchNameContext = React.createContext<string | undefined>(undefined);

function Switch({ className, ...props }: React.ComponentProps<typeof SwitchPrimitive.Root>) {
  const beside = React.useContext(SwitchNameContext);
  const named = props["aria-label"] || props["aria-labelledby"] || props.id;
  return (
    <SwitchPrimitive.Root
      aria-labelledby={named ? undefined : beside}
      className={cn(
        "peer inline-flex h-4.5 w-8 shrink-0 items-center rounded-full border border-transparent transition-colors outline-none",
        "data-[state=checked]:bg-accent data-[state=unchecked]:bg-surface-3 data-[state=unchecked]:border-border",
        "focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-40",
        className
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb
        className={cn(
          "pointer-events-none block size-3.5 rounded-full bg-white shadow-sm ring-0 transition-transform",
          "data-[state=checked]:translate-x-[15px] data-[state=unchecked]:translate-x-0.5"
        )}
      />
    </SwitchPrimitive.Root>
  );
}

export { Switch, SwitchNameContext };
