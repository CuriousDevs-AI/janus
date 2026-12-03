"use client";

import * as React from "react";
import { Input } from "@/components/ui/input";

/** A typed rupee amount as the API takes it ("2,40,000" or "₹ 240000.5" → "240000.5"), or null. */
export function parseMoney(text: string): string | null {
  const plain = text.replace(/[₹,\s]/g, "");
  return /^\d+(\.\d{1,2})?$/.test(plain) ? plain : null;
}

/** The amount with Indian grouping (2,40,000.50); text that is not an amount stays as typed. */
function groupMoney(text: string): string {
  const plain = parseMoney(text);
  if (plain === null) return text;
  const [whole, paise] = plain.split(".");
  return new Intl.NumberFormat("en-IN").format(BigInt(whole)) + (paise ? `.${paise}` : "");
}

/**
 * A rupee amount typed the way people write it, with commas or without; shown back grouped. The
 * form gets the plain number under `name` (a hidden field), so a form read with FormData works as
 * with a number box.
 */
export function MoneyInput({ name, defaultValue = "", onBlur, ...props }: Omit<React.ComponentProps<typeof Input>, "type" | "defaultValue" | "value" | "onChange" | "name"> & { name: string; defaultValue?: string }) {
  const [text, setText] = React.useState(() => groupMoney(defaultValue));
  return (
    <>
      <Input
        {...props}
        type="text"
        inputMode="decimal"
        autoComplete="off"
        pattern="\s*₹?\s*[0-9][0-9,]*(\.[0-9]{1,2})?\s*"
        title="An amount in rupees, like 2,40,000 or 240000.50"
        value={text}
        onChange={(event) => setText(event.target.value)}
        onBlur={(event) => { setText(groupMoney(text)); onBlur?.(event); }}
      />
      <input type="hidden" name={name} value={parseMoney(text) ?? ""} />
    </>
  );
}
