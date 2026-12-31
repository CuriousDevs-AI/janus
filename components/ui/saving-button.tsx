"use client";

import * as React from "react";
import { Button } from "@/components/ui/button";

/** A button for something that must happen once: it is off from the press until the save has answered. */
export function SavingButton({ onClick, disabled, ...props }: Omit<React.ComponentProps<typeof Button>, "onClick" | "asChild"> & { onClick: () => unknown }) {
  const [saving, setSaving] = React.useState(false);
  async function press() {
    setSaving(true);
    try {
      await onClick();
    } finally {
      setSaving(false);
    }
  }
  return <Button {...props} disabled={disabled || saving} aria-busy={saving || undefined} onClick={() => void press()} />;
}
