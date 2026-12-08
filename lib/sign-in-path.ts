/** A page of this site to come back to (`/leads/12?tab=notes`), or null for anything else. */
export function samePath(value: string | null | undefined): string | null {
  if (!value?.startsWith("/")) return null;
  // "//host" and "/\host" are other sites to a browser: the parsed origin tells.
  try {
    const url = new URL(value, "http://janus.invalid");
    return url.origin === "http://janus.invalid" ? url.pathname + url.search + url.hash : null;
  } catch {
    return null;
  }
}

/** The sign-in page, remembering the page that was asked for. */
export function signInFor(path: string) {
  const next = samePath(path);
  return next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
}
