"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarCheck, ChevronLeft, ChevronRight, Clock, Loader2, MapPin } from "lucide-react";
import type { ManagedBooking, PublicBookingPage, SlotsResponse } from "@/lib/api/booking-types";
import { zoneLabel } from "@/lib/api/booking-types";
import { formatDate, formatTime } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Checkbox } from "@/components/ui/checkbox";

const API = "/api/backend/public/booking";
const WEEK = 7;

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API}/${path}`, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) } });
  } catch {
    throw new Error("We could not reach the server. Check your connection and try again.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(data?.error?.message || "That did not go through. Please try again.");
  return data as T;
}

function addDays(day: string, count: number): string {
  const [y, m, d] = day.split("-").map(Number);
  const at = new Date(Date.UTC(y, m - 1, d + count));
  return at.toISOString().slice(0, 10);
}

function todayIn(zone: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
}

export function Shell({ company, children }: { company: string; children: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-xl flex-col gap-4 px-4 py-6 sm:py-10">
      <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{company}</p>
      {children}
      <p className="mt-auto pt-6 text-center text-[11px] text-muted-foreground">Booking by Janus</p>
    </main>
  );
}

export function Summary({ title, host, minutes, location, description }: { title: string; host: string; minutes: string; location: string; description?: string }) {
  return (
    <section className="flex flex-col gap-2 border border-border bg-surface p-4">
      <h1 className="text-lg font-semibold leading-6">{title}</h1>
      {host && <p className="text-sm text-muted-foreground">with {host}</p>}
      <p className="flex items-center gap-2 text-sm"><Clock className="size-4 text-muted-foreground" aria-hidden />{minutes}</p>
      <p className="flex items-start gap-2 text-sm"><MapPin className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />{location}</p>
      {description && <p className="whitespace-pre-line text-sm text-muted-foreground">{description}</p>}
    </section>
  );
}

/** Days and open times; the visitor picks one. */
export function SlotPicker({ slug, timezone, duration, chosen, onChoose }: {
  slug: string;
  timezone: string;
  duration: number;
  chosen: string | null;
  onChoose: (start: string) => void;
}) {
  const first = useMemo(() => todayIn(timezone), [timezone]);
  const [from, setFrom] = useState(first);
  const key = `${slug}/slots?from=${from}&days=${WEEK}&duration=${duration}`;
  const [loaded, setLoaded] = useState<{ key: string; data: SlotsResponse | null; error: string | null } | null>(null);
  const [day, setDay] = useState<string | null>(null);
  const loading = loaded?.key !== key;
  const data = loaded?.data ?? null;
  const error = loading ? null : loaded?.error ?? null;

  useEffect(() => {
    let live = true;
    call<SlotsResponse>(key)
      .then((result) => {
        if (!live) return;
        setLoaded({ key, data: result, error: null });
        setDay((current) => (current && result.days.some((d) => d.date === current && d.slots.length) ? current : result.days.find((d) => d.slots.length)?.date ?? null));
      })
      .catch((err: Error) => live && setLoaded((prev) => ({ key, data: prev?.data ?? null, error: err.message })));
    return () => { live = false; };
  }, [key]);

  const open = data?.days.find((d) => d.date === day);
  const canBack = from > first;
  const canNext = data ? addDays(from, WEEK) <= data.lastDay : false;

  return (
    <section className="flex flex-col gap-3 border border-border bg-surface p-4" aria-label="Pick a time">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Pick a day and time</h2>
        <div className="flex gap-1">
          <Button type="button" size="icon" variant="outline" aria-label="Earlier days" disabled={!canBack || loading} onClick={() => setFrom(addDays(from, -WEEK) < first ? first : addDays(from, -WEEK))}><ChevronLeft className="size-4" /></Button>
          <Button type="button" size="icon" variant="outline" aria-label="Later days" disabled={!canNext || loading} onClick={() => setFrom(addDays(from, WEEK))}><ChevronRight className="size-4" /></Button>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">Times are in {zoneLabel(timezone)}.</p>
      {error && <p role="alert" className="border border-danger/40 p-2 text-sm text-danger">{error}</p>}
      {loading && !data ? (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Finding open times…</p>
      ) : (
        <>
          <div className="-mx-1 flex gap-1 overflow-x-auto px-1 pb-1" role="listbox" aria-label="Day">
            {data?.days.map((d) => {
              const count = d.slots.length;
              const selected = d.date === day;
              return (
                <button key={d.date} type="button" role="option" aria-selected={selected} disabled={!count}
                  onClick={() => setDay(d.date)}
                  className={`flex min-w-[64px] shrink-0 flex-col items-center border px-2 py-2 text-xs transition-colors ${selected ? "border-accent bg-accent text-accent-foreground" : "border-border bg-background hover:border-accent"} disabled:cursor-not-allowed disabled:opacity-40`}>
                  <span>{formatDate(d.date, { weekday: "short" })}</span>
                  <span className="text-base font-semibold">{formatDate(d.date, { day: "numeric" })}</span>
                  <span>{formatDate(d.date, { month: "short" })}</span>
                </button>
              );
            })}
          </div>
          {data && !data.days.some((d) => d.slots.length) && <p className="text-sm text-muted-foreground">No open times these days. Try later days.</p>}
          {open && (
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-4" role="listbox" aria-label="Time">
              {open.slots.map((slot) => (
                <button key={slot} type="button" role="option" aria-selected={slot === chosen} onClick={() => onChoose(slot)}
                  className={`border px-2 py-2 text-sm tabular-nums transition-colors ${slot === chosen ? "border-accent bg-accent text-accent-foreground" : "border-border bg-background hover:border-accent"}`}>
                  {formatTime(slot, { timeZone: timezone })}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function whenText(start: string, zone: string) {
  return `${formatDate(start, { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: zone })}, ${formatTime(start, { timeZone: zone })}`;
}

export function BookingFlow({ slug, page }: { slug: string; page: PublicBookingPage }) {
  const [duration, setDuration] = useState(page.durations[0]);
  const [start, setStart] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [requirement, setRequirement] = useState("");
  const [website, setWebsite] = useState("");
  const [whatsapp, setWhatsapp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<ManagedBooking | null>(null);
  const opened = useRef(0);
  const formRef = useRef<HTMLFormElement>(null);

  useEffect(() => { opened.current = Date.now(); }, []);
  const choose = useCallback((slot: string) => {
    setStart(slot);
    setTimeout(() => formRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!start) return;
    setBusy(true);
    setError(null);
    try {
      const result = await call<ManagedBooking>(`${slug}/book`, {
        method: "POST",
        body: JSON.stringify({ start, duration, name: name.trim(), phone: phone.trim(), email: email.trim() || null, requirement: requirement.trim(), whatsappOptIn: whatsapp, website, elapsedMs: Date.now() - opened.current }),
      });
      setDone(result);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <section className="flex flex-col gap-3 border border-success/40 bg-surface p-4" role="status">
        <p className="flex items-center gap-2 font-semibold text-success"><CalendarCheck className="size-5" />You are booked</p>
        <p className="text-sm">{done.title} with {done.host}</p>
        <p className="text-sm font-medium">{whenText(done.startsAt, done.timezone)} ({done.duration} minutes, {zoneLabel(done.timezone)})</p>
        <p className="text-sm text-muted-foreground">{done.location}</p>
        <p className="text-sm text-muted-foreground">{email ? "We have emailed you the details. " : ""}To reschedule or cancel later, save <a className="text-accent underline" href={done.manageUrl}>this link</a>.</p>
      </section>
    );
  }

  const ask = page.questions;
  return (
    <>
      {page.durations.length > 1 && (
        <section className="flex flex-col gap-2 border border-border bg-surface p-4">
          <h2 className="text-sm font-semibold">How long?</h2>
          <div className="flex flex-wrap gap-2">
            {page.durations.map((d) => (
              <Button key={d} type="button" variant={d === duration ? "default" : "outline"} size="sm" aria-pressed={d === duration} onClick={() => { setDuration(d); setStart(null); }}>{d} minutes</Button>
            ))}
          </div>
        </section>
      )}
      <SlotPicker slug={slug} timezone={page.timezone} duration={duration} chosen={start} onChoose={choose} />
      {start && (
        <form ref={formRef} onSubmit={submit} className="flex flex-col gap-3 border border-border bg-surface p-4">
          <h2 className="text-sm font-semibold">Your details</h2>
          <p className="text-sm">{whenText(start, page.timezone)} · {duration} minutes</p>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="b-name">Your name</Label>
            <Input id="b-name" required minLength={2} maxLength={160} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="b-phone">Mobile number</Label>
            <div className="flex">
              <span className="flex items-center border border-r-0 border-border bg-surface-2 px-2 text-sm text-muted-foreground">+91</span>
              <Input id="b-phone" required type="tel" inputMode="tel" autoComplete="tel" placeholder="98765 43210" maxLength={24} value={phone} onChange={(e) => setPhone(e.target.value)} />
            </div>
            <p className="text-[11px] text-muted-foreground">10-digit Indian mobile, or a number with its country code.</p>
          </div>
          {ask.email !== "off" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="b-email">Email{ask.email === "optional" ? " (optional)" : ""}</Label>
              <Input id="b-email" type="email" autoComplete="email" required={ask.email === "required"} maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
          )}
          {ask.requirement !== "off" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="b-need">What do you need?{ask.requirement === "optional" ? " (optional)" : ""}</Label>
              <Textarea id="b-need" rows={3} maxLength={2000} required={ask.requirement === "required"} value={requirement} onChange={(e) => setRequirement(e.target.value)} />
            </div>
          )}
          {page.whatsappOffered && (
            <label className="flex items-start gap-2 text-sm">
              <Checkbox checked={whatsapp} onCheckedChange={(v) => setWhatsapp(v === true)} className="mt-0.5" />
              <span>Send my confirmation on WhatsApp too</span>
            </label>
          )}
          <div aria-hidden="true" className="absolute -left-[9999px] h-px w-px overflow-hidden">
            <label htmlFor="b-website">Website</label>
            <input id="b-website" tabIndex={-1} autoComplete="off" value={website} onChange={(e) => setWebsite(e.target.value)} />
          </div>
          {error && <p role="alert" className="border border-danger/40 p-2 text-sm text-danger">{error}</p>}
          <Button type="submit" disabled={busy}>{busy ? <Loader2 className="size-4 animate-spin" /> : null}Confirm booking</Button>
        </form>
      )}
    </>
  );
}

export function ManageBooking({ token, initial }: { token: string; initial: ManagedBooking }) {
  const [booking, setBooking] = useState(initial);
  const [mode, setMode] = useState<"view" | "move" | "cancel">("view");
  const [start, setStart] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function act(path: "reschedule" | "cancel", body: object, done: string) {
    setBusy(true);
    setError(null);
    try {
      const result = await call<ManagedBooking>(`manage/${token}/${path}`, { method: "POST", body: JSON.stringify(body) });
      setBooking(result);
      setMode("view");
      setStart(null);
      setNotice(done);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const cancelled = booking.status === "cancelled";
  return (
    <>
      <Summary title={booking.title} host={booking.host} minutes={`${booking.duration} minutes`} location={booking.location} />
      <section className={`flex flex-col gap-2 border p-4 ${cancelled ? "border-danger/40" : "border-border"} bg-surface`}>
        <p className="text-sm text-muted-foreground">Booked for {booking.name}</p>
        <p className={`text-base font-semibold ${cancelled ? "line-through text-muted-foreground" : ""}`}>{whenText(booking.startsAt, booking.timezone)}</p>
        <p className="text-xs text-muted-foreground">{zoneLabel(booking.timezone)}</p>
        {cancelled && <p className="text-sm text-danger">This booking is cancelled. <a className="text-accent underline" href={`/b/${booking.slug}`}>Book a new time</a></p>}
        {notice && <p role="status" className="text-sm text-success">{notice}</p>}
        {!cancelled && !booking.canChange && <p className="text-sm text-muted-foreground">This meeting has started or passed, so it can no longer be changed here.</p>}
        {booking.canChange && mode === "view" && (
          <div className="flex flex-wrap gap-2 pt-1">
            <Button type="button" onClick={() => { setMode("move"); setNotice(null); }}>Reschedule</Button>
            <Button type="button" variant="outline" onClick={() => { setMode("cancel"); setNotice(null); }}>Cancel booking</Button>
          </div>
        )}
      </section>
      {mode === "move" && (
        <>
          <SlotPicker slug={booking.slug} timezone={booking.timezone} duration={booking.duration} chosen={start} onChoose={setStart} />
          <div className="flex flex-wrap gap-2">
            <Button type="button" disabled={!start || busy} onClick={() => start && act("reschedule", { start }, "Moved. If you gave your email, the new time is on its way to you.")}>{start ? `Move to ${whenText(start, booking.timezone)}` : "Pick a new time"}</Button>
            <Button type="button" variant="outline" onClick={() => setMode("view")}>Keep the current time</Button>
          </div>
        </>
      )}
      {mode === "cancel" && (
        <section className="flex flex-col gap-2 border border-border bg-surface p-4">
          <Label htmlFor="b-reason">Reason (optional)</Label>
          <Textarea id="b-reason" rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="destructive" disabled={busy} onClick={() => act("cancel", { reason: reason.trim() }, "Cancelled.")}>Cancel the booking</Button>
            <Button type="button" variant="outline" onClick={() => setMode("view")}>Keep it</Button>
          </div>
        </section>
      )}
      {error && <p role="alert" className="border border-danger/40 p-2 text-sm text-danger">{error}</p>}
    </>
  );
}
