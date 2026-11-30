"use client";

import { useMemo } from "react";
import { useApi } from "@/lib/api/use-api";
import type { PluginCategory } from "@/lib/api/plugins-types";
import type { TemplateChannel } from "@/lib/api/types";
import { CHANNELS } from "./constants";

/** The plugin each channel needs before its templates can be sent. Email and WhatsApp are always offered. */
const NEEDS: Partial<Record<TemplateChannel, string>> = { instagram: "instagram_dm" };

/**
 * The template channels to offer, read from the plugin catalog (not hard-coded): Instagram shows
 * only once its plugin can be connected, not while it waits for Meta's approval. A channel that
 * already has templates (`kept`) stays, so nothing made earlier is hidden.
 */
export function useTemplateChannels(kept: TemplateChannel[] = []) {
  const catalog = useApi<PluginCategory[]>("/plugins/catalog");
  const key = kept.join(",");
  return useMemo(() => {
    const plugins = new Map((catalog.data ?? []).flatMap((c) => c.plugins).map((p) => [p.key, p]));
    const have = new Set(key ? key.split(",") : []);
    return CHANNELS.filter((c) => {
      const plugin = NEEDS[c.value];
      if (!plugin || have.has(c.value)) return true;
      return plugins.get(plugin)?.availability === "available";
    });
  }, [catalog.data, key]);
}
