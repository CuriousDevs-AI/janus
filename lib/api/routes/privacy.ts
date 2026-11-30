/**
 * Business → Privacy & DPDP (backend/janus_api/privacy/router.py): settings, data principal
 * requests, their export and erasure, and the consent log; plus the public request form a company
 * puts on its website (public/privacy/..., no account). Matched against the whole path after
 * /api/backend/ (no leading slash).
 */
export const privacyRoutes: RegExp[] = [
  /^privacy\/(settings|summary|members|requests(\/\d{1,18}(\/(export|erasure-preview|erase))?)?|people(\/\d{1,18}\/consent)?)$/,
  /^public\/privacy\/(verify\/[A-Za-z0-9_-]{30,80}|[A-Za-z0-9_-]{16,40})$/,
];

/** Paths a visitor without an account may call: the request form and its email confirmation. */
export const publicPrivacyRoute = (route: string) => route.startsWith("public/privacy/");
