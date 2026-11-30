"use client";

import { useSyncExternalStore } from "react";

/**
 * Installing Janus as an app. Chrome, Edge and Android offer a prompt the page can open
 * (beforeinstallprompt); iPhone and iPad never do, so there the person is told to use Share → Add to
 * Home Screen. Nothing here pretends a browser can install when it cannot.
 */
interface InstallPromptEvent extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

let deferred: InstallPromptEvent | null = null;
let installedNow = false;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());

if (typeof window !== "undefined") {
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferred = event as InstallPromptEvent;
    notify();
  });
  window.addEventListener("appinstalled", () => {
    deferred = null;
    installedNow = true;
    notify();
  });
}

export type InstallState = "installed" | "prompt" | "ios" | "unsupported";
export type Device = "phone" | "desktop";

function standalone() {
  return window.matchMedia("(display-mode: standalone)").matches || (navigator as Navigator & { standalone?: boolean }).standalone === true;
}

function isIos() {
  const ua = navigator.userAgent;
  return /iPad|iPhone|iPod/.test(ua) || (ua.includes("Macintosh") && navigator.maxTouchPoints > 1);
}

function snapshot(): string {
  const state: InstallState = installedNow || standalone() ? "installed" : deferred ? "prompt" : isIos() ? "ios" : "unsupported";
  const device: Device = window.matchMedia("(max-width: 767px)").matches ? "phone" : "desktop";
  return `${state}|${device}`;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  const media = window.matchMedia("(max-width: 767px)");
  media.addEventListener("change", listener);
  return () => { listeners.delete(listener); media.removeEventListener("change", listener); };
}

export function useInstall() {
  const value = useSyncExternalStore(subscribe, snapshot, () => "unsupported|desktop");
  const [state, device] = value.split("|") as [InstallState, Device];
  return { state, device, install };
}

/** Opens the browser's own install dialog. Returns whether the person installed. */
export async function install(): Promise<boolean> {
  const event = deferred;
  if (!event) return false;
  await event.prompt();
  const choice = await event.userChoice.catch(() => ({ outcome: "dismissed" as const }));
  deferred = null;
  notify();
  return choice.outcome === "accepted";
}
