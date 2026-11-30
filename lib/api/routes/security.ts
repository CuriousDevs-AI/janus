/**
 * Extra API paths the browser may call for two-step sign-in, sessions and the security policy, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const securityRoutes: RegExp[] = [
  // The second step of signing in (public: it carries the challenge from auth/login).
  /^auth\/two-step$/,
  /^me\/two-step(\/(setup|confirm|disable|recovery-codes))?$/,
  /^security\/(policy|networks|sessions(\/\d+)?|members\/\d+\/sign-out)$/,
  // Single sign-on and SCIM provisioning (Business → Sign-in & security).
  /^security\/(sso(\/domains(\/\d+(\/check)?)?)?|scim-tokens(\/\d+)?)$/,
  // Continue with SSO, and finishing it on /sso/callback (public: no session yet).
  /^auth\/sso\/(start|finish)$/,
];
