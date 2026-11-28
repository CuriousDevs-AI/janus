import type { ActivityKind } from "@/lib/api/types";
import { istDay, istToIso } from "@/lib/today";

/** What one typed line means: "call @Rahul tomorrow 4pm remind 15m !high". */
export interface QuickAdd {
  kind: ActivityKind;
  subject: string;
  /** The words after @, to find the customer by. */
  customer: string | null;
  /** India day, YYYY-MM-DD, or null for no date. */
  day: string | null;
  /** "16:00", or null for all day. */
  time: string | null;
  /** Minutes before it is due. */
  remindBefore: number | null;
  priority: "low" | "normal" | "high";
}

const KIND_WORDS: Record<string, ActivityKind> = {
  call: "call", phone: "call", ring: "call",
  meet: "meeting", meeting: "meeting", visit: "meeting", demo: "meeting",
  email: "email", mail: "email",
  task: "task", todo: "task", send: "task", follow: "call",
};
const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

function weekdayOf(day: string): number {
  return new Date(`${day}T12:00:00+05:30`).getUTCDay();
}

/** Reads one line. Recognised words are taken out of the subject; the rest is the subject. */
export function parseQuickAdd(line: string, now: Date = new Date()): QuickAdd {
  let text = ` ${line.trim()} `;
  const take = (pattern: RegExp): RegExpMatchArray | null => {
    const match = text.match(pattern);
    if (match) text = text.replace(match[0], " ");
    return match;
  };

  const today = istDay(now);
  let day: string | null = null;
  let time: string | null = null;
  let remindBefore: number | null = null;
  let priority: QuickAdd["priority"] = "normal";

  const high = take(/\s(!high|!!|urgent)(?=\s)/i);
  if (high) priority = "high";
  else if (take(/\s!low(?=\s)/i)) priority = "low";

  const remind = take(/\sremind(?:\s+me)?\s+(\d+)\s*(m|mins?|minutes?|h|hrs?|hours?|d|days?)\b(?:\s+before)?/i);
  if (remind) {
    const unit = remind[2].toLowerCase()[0];
    remindBefore = Number(remind[1]) * (unit === "h" ? 60 : unit === "d" ? 1440 : 1);
  }

  // "@Neha Sharma": the customer to link; the name stays in the subject ("Call Neha Sharma").
  const customer = text.match(/\s@([^\s@]+(?:\s+[A-Z][^\s@]*)?)(?=\s)/);
  if (customer) text = text.replace(`@${customer[1]}`, customer[1]);

  if (take(/\s(today|tonight)(?=\s)/i)) day = today;
  else if (take(/\s(tomorrow|tmrw|kal)(?=\s)/i)) day = istDay(now, 1);
  else {
    const inDays = take(/\sin\s+(\d{1,3})\s+days?(?=\s)/i);
    const weekday = !inDays && take(/\s(?:next\s+|on\s+)?(sun|mon|tue|wed|thu|fri|sat)[a-z]*(?=\s)/i);
    const dated = !inDays && !weekday && take(/\s(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?=\s)/i);
    if (inDays) day = istDay(now, Number(inDays[1]));
    else if (weekday) {
      const target = WEEKDAYS.indexOf(weekday[1].toLowerCase());
      const ahead = (target - weekdayOf(today) + 7) % 7 || 7;
      day = istDay(now, ahead);
    } else if (dated) {
      const month = MONTHS.indexOf(dated[2].toLowerCase());
      const [year] = today.split("-").map(Number);
      const candidate = `${year}-${String(month + 1).padStart(2, "0")}-${String(Number(dated[1])).padStart(2, "0")}`;
      day = candidate < today ? `${year + 1}${candidate.slice(4)}` : candidate;
    }
  }

  const clock = take(/\s(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)(?=\s)/i) ?? take(/\s(?:at\s+)?([01]?\d|2[0-3]):([0-5]\d)(?=\s)/);
  if (clock) {
    let hour = Number(clock[1]);
    const minute = clock[2] ? Number(clock[2]) : 0;
    const half = clock[3]?.toLowerCase();
    if (half === "pm" && hour < 12) hour += 12;
    if (half === "am" && hour === 12) hour = 0;
    if (hour <= 23 && minute <= 59) {
      time = `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
      day ??= today;
    }
  }

  const words = text.trim().replace(/\s+/g, " ");
  const first = words.split(" ")[0]?.toLowerCase() ?? "";
  const kind = KIND_WORDS[first] ?? "task";
  const subject = words;
  return {
    kind,
    subject: subject.charAt(0).toUpperCase() + subject.slice(1),
    customer: customer ? customer[1] : null,
    day,
    time,
    remindBefore,
    priority,
  };
}

/** The due instant for a parsed line (10 AM India time when no time was given). */
export function quickDueIso(q: QuickAdd): string | null {
  return q.day ? istToIso(q.day, q.time ?? "10:00") : null;
}
