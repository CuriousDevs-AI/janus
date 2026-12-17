const BASE = "http://janus.invalid";

/** A page of this site to come back to (`/leads/12?tab=notes`), or null for anything else. */
export function samePath(value: string | null | undefined): string | null {
  // Backslashes and control characters are read as "/" or dropped by browsers: never a path of ours.
  if (!value?.startsWith("/") || /[\\\u0000-\u001f\u007f]/.test(value)) return null;
  try {
    // Parsing removes dot segments ("/./", "/%2e/", "/x/.."), so the result is what is checked:
    // it must start with a single "/" and read back as the same page of this site.
    const url = new URL(value, BASE);
    const path = url.pathname + url.search + url.hash;
    if (url.origin !== BASE || path.startsWith("//")) return null;
    const again = new URL(path, BASE);
    return again.origin === BASE && again.href === url.href ? path : null;
  } catch {
    return null;
  }
}

/** The sign-in page, remembering the page that was asked for. */
export function signInFor(path: string) {
  const next = samePath(path);
  return next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
}
