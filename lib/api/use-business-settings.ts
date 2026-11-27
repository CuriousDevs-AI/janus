"use client";
import { useCallback, useRef, useState } from "react";
import { toast } from "sonner";
import { api, message } from "./client";
import { useApi } from "./use-api";

type SettingsResponse = { category: string; settings: Record<string, unknown>; updatedAt: string | null };

export function useBusinessSettings(category: string) {
  const { data, error, loading, reload } = useApi<SettingsResponse>(`/business/settings/${category}`);
  const [saving, setSaving] = useState(false);
  const pending = useRef<Record<string, unknown> | null>(null);

  const save = useCallback(
    async (next: Record<string, unknown>) => {
      pending.current = next;
      setSaving(true);
      try {
        await api(`/business/settings/${category}`, {
          method: "PUT",
          body: JSON.stringify({ settings: next }),
        });
        toast.success("Settings saved");
        reload();
      } catch (err) {
        toast.error(message(err));
      } finally {
        setSaving(false);
        pending.current = null;
      }
    },
    [category, reload],
  );

  const settings = (pending.current ?? data?.settings ?? {}) as Record<string, unknown>;
  return { settings, error, loading, saving, save, reload };
}
