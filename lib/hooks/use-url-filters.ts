"use client";

import { useCallback, useMemo } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

/**
 * A list's filters kept in the page link (?stage=new&owner=me…), so a filtered list can be shared,
 * bookmarked, opened from Notifications, and the back button returns to the filters before.
 * A filter at its default value is left out of the link. Other parameters (workspace, crm) stay.
 */
export function useUrlFilters<K extends string>(defaults: Record<K, string>) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const key = params.toString();

  const values = useMemo(() => {
    const read = new URLSearchParams(key);
    const out = {} as Record<K, string>;
    for (const name of Object.keys(defaults) as K[]) out[name] = read.get(name) ?? defaults[name];
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- defaults is a constant per page
  }, [key]);

  /** Change some filters. Typing in a search box replaces the history entry instead of adding one. */
  const setFilters = useCallback(
    (patch: Partial<Record<K, string | null>>, options: { replace?: boolean } = {}) => {
      const next = new URLSearchParams(key);
      for (const [name, value] of Object.entries(patch) as [K, string | null][]) {
        if (value === null || value === "" || value === defaults[name]) next.delete(name);
        else next.set(name, value);
      }
      const query = next.toString();
      const href = query ? `${pathname}?${query}` : pathname;
      if (options.replace) router.replace(href, { scroll: false });
      else router.push(href, { scroll: false });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- defaults is a constant per page
    [key, pathname, router],
  );

  const clear = useCallback(() => {
    setFilters(Object.fromEntries(Object.keys(defaults).map((name) => [name, null])) as Partial<Record<K, null>>);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- defaults is a constant per page
  }, [setFilters]);

  const active = (Object.keys(defaults) as K[]).some((name) => values[name] !== defaults[name]);
  return { filters: values, setFilters, clear, active };
}

/** Query-string pieces for the API from filter values, leaving out empty ones. */
export function apiQuery(parts: Record<string, string | number | boolean | null | undefined>): string {
  const out = new URLSearchParams();
  for (const [name, value] of Object.entries(parts)) {
    if (value === null || value === undefined || value === "" || value === false) continue;
    out.set(name, String(value));
  }
  return out.toString();
}
