import * as React from "react";
import { coIcon } from "@/lib/crm/custom-objects";

/** A custom object's icon by its name ("map-pin", "truck"…). */
export function CoIcon({ name, className }: { name: string; className?: string }) {
  return React.createElement(coIcon(name), { className, "aria-hidden": true });
}
