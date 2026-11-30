import type { MetadataRoute } from "next";

/**
 * Janus as an installable app (Android, iPhone, desktop). It opens at /launch, which goes on to the
 * workspace home this person used last on the device; the shortcuts are a rep's daily four.
 * Colours follow the design tokens in app/globals.css (--background, --foreground).
 */
export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/launch",
    name: "Janus",
    short_name: "Janus",
    description: "Leads, follow-ups, chats and your team's work in one place, with today's tasks and recent leads readable offline.",
    start_url: "/launch",
    scope: "/",
    display: "standalone",
    orientation: "any",
    background_color: "#ffffff",
    theme_color: "#ffffff",
    categories: ["business", "productivity"],
    lang: "en-IN",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/maskable-192.png", sizes: "192x192", type: "image/png", purpose: "maskable" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
    shortcuts: [
      { name: "Add lead", short_name: "Add lead", url: "/leads?new=1", icons: [{ src: "/icons/icon-96.png", sizes: "96x96", type: "image/png" }] },
      { name: "Leads", url: "/leads", icons: [{ src: "/icons/icon-96.png", sizes: "96x96", type: "image/png" }] },
      { name: "Activities", url: "/activities", icons: [{ src: "/icons/icon-96.png", sizes: "96x96", type: "image/png" }] },
      { name: "Chats", url: "/inbox", icons: [{ src: "/icons/icon-96.png", sizes: "96x96", type: "image/png" }] },
    ],
  };
}
