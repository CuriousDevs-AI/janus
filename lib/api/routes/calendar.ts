/**
 * API paths for personal calendars (My account → Calendar) and booking links (CRM & Sales), plus
 * the customer's booking page, which has no account (public/booking/...). Matched against the
 * whole path after /api/backend/ (no leading slash).
 */
export const calendarRoutes: RegExp[] = [
  /^me\/calendar(\/(connect\/(google|microsoft)|oauth\/(google|microsoft)\/finish|disconnect|sync|feed))?$/,
  /^booking-pages(\/(options|\d+(\/bookings)?))?$/,
  /^public\/booking\/[a-z0-9][a-z0-9-]{3,39}(\/(slots|book))?$/,
  /^public\/booking\/manage\/[A-Za-z0-9_-]{30,80}(\/(cancel|reschedule))?$/,
];

/** Paths a visitor without an account may call: the booking page and its reschedule / cancel link. */
export const publicBookingRoute = (route: string) => route.startsWith("public/booking/");
