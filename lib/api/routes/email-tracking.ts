/**
 * API paths the browser may call for email open and click tracking (backend
 * crm/email_tracking_router.py), on top of the main allowlist in app/api/backend/[...path]/route.ts.
 *
 * The pixel and the link redirect in customers' emails do not go through this signed-in bridge:
 * they are the public routes app/e/o/[token] and app/e/c/[token].
 */
export const emailTrackingRoutes: RegExp[] = [
  /^email-tracking\/settings$/,
  /^email-tracking\/records\/(lead|deal|customer)\/\d+$/,
  /^email-tracking\/customers\/\d+$/,
  /^email-tracking\/templates\/\d+$/,
];
