// Unit checks for lib/format.ts, the one place Janus writes dates, times, money and numbers.
// Run: node --test scripts/check-format.mjs   (Node 23.6+ reads the TypeScript file directly)
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import {
  setFormatSettings, formatSettings, formatDate, formatDateTime, formatTime, formatMoney, formatNumber,
  formatRelative, currencySymbol, companyDay, companyTimeToIso, companyOffset, companyWeekday, companyTimeValue,
} from "../lib/format.ts";

// 30 Nov 2026, 15:45 in India = 10:15 UTC.
const AT = "2026-11-30T10:15:00Z";

beforeEach(() => setFormatSettings(null));

test("defaults are Indian: en-IN, India time, rupees, day first", () => {
  assert.deepEqual(formatSettings(), { locale: "en-IN", timeZone: "Asia/Kolkata", currency: "INR", dateFormat: "DD/MM/YYYY" });
  assert.equal(formatDate(AT), "30 Nov 2026");
  assert.equal(formatTime(AT), "3:45 pm");
  assert.equal(formatDateTime(AT), "30 Nov 2026, 3:45 pm");
  assert.equal(formatDate(AT, { day: "numeric", month: "numeric", year: "numeric" }), "30/11/2026");
  assert.equal(formatDate(AT, { weekday: "short", day: "numeric", month: "short" }), "Mon, 30 Nov");
});

test("unknown or missing settings fall back to the defaults", () => {
  setFormatSettings({ locale: "hi-IN", timeZone: "Mars/Base", currency: "rupees", dateFormat: "D MMM" });
  assert.deepEqual(formatSettings(), { locale: "en-IN", timeZone: "Asia/Kolkata", currency: "INR", dateFormat: "DD/MM/YYYY" });
});

test("Indian grouping by lakh and crore stays for en-IN", () => {
  assert.equal(formatNumber(1234567), "12,34,567");
  assert.equal(formatMoney(1234567.5), "₹12,34,567.50");
  assert.equal(formatMoney(185000), "₹1,85,000");
  assert.equal(formatMoney(185000, { decimals: 2 }), "₹1,85,000.00");
  assert.equal(formatMoney(4200000, { compact: true }), "₹42L");
  assert.equal(formatMoney(13000000, { compact: true }), "₹1.3Cr");
  assert.equal(formatMoney(-350000, { compact: true }), "-₹3.5L");
  assert.equal(currencySymbol(), "₹");
});

test("other number styles group in thousands", () => {
  setFormatSettings({ locale: "en-GB" });
  assert.equal(formatNumber(1234567), "1,234,567");
  assert.equal(formatMoney(1234567.5), "₹1,234,567.50");
  assert.equal(formatMoney(4200000, { compact: true }), "₹4.2m");
  setFormatSettings({ locale: "en-US" });
  assert.equal(formatMoney(4200000, { compact: true }), "₹4.2M");
});

test("the date pattern sets the order of day, month and year", () => {
  setFormatSettings({ dateFormat: "MM/DD/YYYY" });
  assert.equal(formatDate(AT), "Nov 30, 2026");
  assert.equal(formatDate(AT, { day: "2-digit", month: "2-digit", year: "numeric" }), "11/30/2026");
  assert.equal(formatDate(AT, { day: "numeric", month: "short" }), "Nov 30");
  setFormatSettings({ dateFormat: "YYYY-MM-DD" });
  assert.equal(formatDate(AT, { day: "numeric", month: "numeric", year: "numeric" }), "2026-11-30");
  assert.equal(formatDate(AT), "2026 Nov 30");
  assert.equal(formatDate(AT, { month: "short", year: "numeric" }), "2026 Nov");
});

test("the company's time zone decides the day and the clock", () => {
  setFormatSettings({ timeZone: "America/New_York" });
  assert.equal(formatDateTime("2026-12-01T02:00:00Z"), "30 Nov 2026, 9:00 pm");
  assert.equal(companyDay(new Date("2026-12-01T02:00:00Z")), "2026-11-30");
  assert.equal(companyWeekday(new Date("2026-12-01T02:00:00Z")), 1);
  assert.equal(companyTimeValue(new Date("2026-12-01T02:00:00Z")), "21:00");
  assert.equal(companyOffset("2026-11-30"), "-05:00");
  assert.equal(companyTimeToIso("2026-11-30", "15:00"), "2026-11-30T20:00:00.000Z");
});

test("a bare day never slips, whatever the zone", () => {
  setFormatSettings({ timeZone: "America/Los_Angeles" });
  assert.equal(formatDate("2026-11-30"), "30 Nov 2026");
  setFormatSettings({ timeZone: "Pacific/Kiritimati" });
  assert.equal(formatDate("2026-11-30"), "30 Nov 2026");
});

test("India time helpers", () => {
  assert.equal(companyOffset("2026-11-30"), "+05:30");
  assert.equal(companyTimeToIso("2026-11-30", "15:00"), "2026-11-30T09:30:00.000Z");
  assert.equal(companyDay(new Date(AT), 2), "2026-12-02");
});

test("empty and bad values give the fallback, never 'Invalid Date' or NaN", () => {
  assert.equal(formatDate(null), "");
  assert.equal(formatDate("not a date", undefined, "—"), "—");
  assert.equal(formatMoney(undefined, {}, "—"), "—");
  assert.equal(formatMoney("abc"), "");
  assert.equal(formatNumber(""), "");
  assert.equal(formatMoney("2500.5"), "₹2,500.50");
});

test("relative times", () => {
  const now = new Date(AT);
  assert.equal(formatRelative(new Date(now.getTime() - 20_000), now), "just now");
  assert.equal(formatRelative(new Date(now.getTime() - 5 * 60_000), now), "5m ago");
  assert.equal(formatRelative(new Date(now.getTime() - 3 * 3_600_000), now), "3h ago");
  assert.equal(formatRelative(new Date(now.getTime() + 2 * 86_400_000), now), "in 2d");
  assert.equal(formatRelative("2026-11-01T10:00:00Z", now), "1 Nov");
  assert.equal(formatRelative("2025-11-01T10:00:00Z", now), "1 Nov 2025");
});
