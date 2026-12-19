"use client";
import { useCallback, useSyncExternalStore } from "react";

/**
 * A remembered open/closed choice (the sidebar, the chat's customer panel). Kept per browser in
 * localStorage; each key has its own default, so Chats can start compact while other pages
 * keep the full sidebar.
 */
const listeners = new Set<() => void>();

function read(key: string, fallback: boolean): boolean {
  try {
    const value = window.localStorage.getItem(key);
    return value === null ? fallback : value === "1";
  } catch {
    return fallback;
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export function useCollapsed(key: string, fallback: boolean): [boolean, () => void] {
  const value = useSyncExternalStore(subscribe, () => read(key, fallback), () => fallback);
  const toggle = useCallback(() => {
    try {
      window.localStorage.setItem(key, read(key, fallback) ? "0" : "1");
    } catch {
      /* private mode: the choice lasts until reload */
    }
    listeners.forEach((listener) => listener());
  }, [key, fallback]);
  return [value, toggle];
}
