import type { Metadata } from "next";
import { OfflineLists } from "@/components/pwa/offline-lists";

export const metadata: Metadata = {
  title: "Offline lists · Janus",
  description: "Today's tasks and recent leads kept on this device.",
  robots: { index: false },
};

/**
 * Today's tasks and recent leads from this device's copy: opens with no connection (the service
 * worker keeps this page's shell; the data is in IndexedDB). Outside the signed-in app's layout on
 * purpose, since that needs the server to answer before it shows anything.
 */
export default function OfflinePage() {
  return <OfflineLists />;
}
