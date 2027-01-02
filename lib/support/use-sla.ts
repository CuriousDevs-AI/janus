"use client";

import * as React from "react";
import { slaStateAt } from "@/lib/support/sla";
import type { Ticket } from "@/lib/types";

/** The time now, moving on by itself, so a count-down on the screen counts down. */
export function useNow(everySeconds = 20): number {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), everySeconds * 1000);
    return () => window.clearInterval(timer);
  }, [everySeconds]);
  return now;
}

/** Whether a ticket is late, due soon or on track, kept current while the page is open. */
export function useSlaState() {
  const now = useNow();
  return React.useCallback((ticket: Ticket) => slaStateAt(ticket, now), [now]);
}
