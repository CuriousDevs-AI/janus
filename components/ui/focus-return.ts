import * as React from "react";

type Handlers = { onOpenAutoFocus?: (event: Event) => void; onCloseAutoFocus?: (event: Event) => void };

/** The last few controls used, newest first. A field with autoFocus takes the focus before a
 * dialog can ask who had it, and Safari does not focus a clicked button at all, so the opener is
 * looked up here. */
let lately: HTMLElement[] = [];
const CONTROL = "button, a[href], input, select, textarea, [tabindex]";
function used(event: Event) {
  const control = event.target instanceof Element ? event.target.closest<HTMLElement>(CONTROL) : null;
  if (control) lately = [control, ...lately.filter((item) => item !== control)].slice(0, 5);
}
if (typeof document !== "undefined")
  for (const name of ["focusin", "pointerdown", "keydown"]) document.addEventListener(name, used, true);

/**
 * After a dialog or a side panel closes, focus goes back to the control that opened it. Radix does
 * this only for its own Trigger; most of Janus opens them from a button's state.
 */
export function useFocusReturn({ onOpenAutoFocus, onCloseAutoFocus }: Handlers): Required<Handlers> {
  const opener = React.useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus: (event) => {
      const content = event.target instanceof Node ? event.target : null;
      const at = document.activeElement;
      opener.current = content?.contains(at) ? lately.find((item) => !content.contains(item)) ?? null
        : at instanceof HTMLElement && at !== document.body ? at : lately.find((item) => !content?.contains(item)) ?? null;
      onOpenAutoFocus?.(event);
    },
    onCloseAutoFocus: (event) => {
      onCloseAutoFocus?.(event);
      // Gone from the page (a menu item, a deleted row): the browser's own choice stands.
      if (event.defaultPrevented || !opener.current?.isConnected) return;
      event.preventDefault();
      opener.current.focus({ preventScroll: true });
    },
  };
}
