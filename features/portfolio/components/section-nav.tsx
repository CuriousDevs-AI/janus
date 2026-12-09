"use client";

import * as React from "react";

export type NavSection = { id: string; label: string };

/** A row of links that stays at the top of a long Portfolio page: each jumps to its part of the
 * page, and the part on screen is marked. Parts that are not on the page are left out. */
export function SectionNav({ sections, label = "On this page" }: { sections: NavSection[]; label?: string }) {
  const [present, setPresent] = React.useState<NavSection[]>([]);
  const [current, setCurrent] = React.useState<string | null>(null);
  const row = React.useRef<HTMLUListElement>(null);
  // The part a button asked for stays marked until the person scrolls, clicks or types: the smooth
  // scroll it starts, and a page too short to bring a later part to the top, must not move it.
  const asked = React.useRef<string | null>(null);
  const key = sections.map((section) => section.id).join(",");

  React.useEffect(() => {
    // Some parts only show when there is something in them, so ask the page which are there.
    const seen = new Set<string>();
    const found = sections.filter((section) => { if (seen.has(section.id)) return false; seen.add(section.id); return (document.getElementById(section.id)?.childElementCount ?? 0) > 0; });
    // The part on screen is the last one whose top has passed just below the bar; at the very end
    // of the page, the last part. Scrolling happens in the app's main pane, so listen for any scroll.
    const mark = () => {
      if (asked.current) return;
      const tops = found.map((section) => ({ id: section.id, top: document.getElementById(section.id)?.getBoundingClientRect().top ?? Infinity }));
      const scroller = document.querySelector("main");
      const atEnd = scroller ? scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4 : false;
      const passed = tops.filter((entry) => entry.top <= 160);
      setCurrent(atEnd && passed.length ? tops[tops.length - 1].id : passed.length ? passed[passed.length - 1].id : tops[0]?.id ?? null);
    };
    let raf = 0;
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; mark(); }); };
    // A link to a part (/portfolio?view=analytics#an-kept) lands on it, from another page or a load.
    const named = window.location.hash.slice(1);
    let release = () => {};
    const frame = window.setTimeout(() => {
      setPresent(found);
      if (found.some((section) => section.id === named)) { release = holdInView(named); setCurrent(named); } else mark();
    }, 0);
    const letGo = () => { asked.current = null; };
    const inputs = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
    inputs.forEach((name) => document.addEventListener(name, letGo, { capture: true, passive: true }));
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => {
      window.clearTimeout(frame); release(); cancelAnimationFrame(raf);
      inputs.forEach((name) => document.removeEventListener(name, letGo, true));
      document.removeEventListener("scroll", onScroll, { capture: true });
    };
    // The list of ids is the dependency; a new array with the same ids changes nothing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  // On a phone the row is wider than the screen: bring the marked part's button into it, also when
  // the screen turns or narrows. Sideways only, on the row itself, so the page never moves.
  React.useEffect(() => {
    const list = row.current;
    if (!list) return;
    const show = () => {
      const chip = list.querySelector<HTMLElement>('[aria-current="location"]');
      if (!chip) return;
      const box = list.getBoundingClientRect();
      const at = chip.getBoundingClientRect();
      const left = at.left - box.left + list.scrollLeft;
      const right = left + at.width;
      const target = left < list.scrollLeft ? left : right > list.scrollLeft + list.clientWidth ? right - list.clientWidth : null;
      if (target !== null) list.scrollTo({ left: target, behavior: "smooth" });
    };
    const observer = new ResizeObserver(show);
    observer.observe(list);
    return () => observer.disconnect();
  }, [current, present]);

  if (present.length < 2) return null;
  const jump = (id: string) => { asked.current = id; setCurrent(id); document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" }); };
  return <nav aria-label={label} className="sticky top-0 z-20 -mx-6 border-b border-border bg-background/90 px-6 py-2 backdrop-blur print:hidden">
    <ul ref={row} className="flex gap-1 overflow-x-auto [scrollbar-width:none]">{present.map((section) => <li key={section.id} className="shrink-0">
      <button type="button" aria-current={current === section.id ? "location" : undefined} onClick={() => jump(section.id)} className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${current === section.id ? "bg-foreground text-background" : "text-muted-foreground hover:bg-surface-2 hover:text-foreground"}`}>{section.label}</button>
    </li>)}</ul>
  </nav>;
}

/** Scrolls a part to the top and keeps it there while the parts above it finish loading and grow,
 * until the person scrolls, clicks or types, or a few seconds pass. Returns how to let go early. */
function holdInView(id: string) {
  const element = document.getElementById(id);
  const page = element?.parentElement;
  if (!element || !page) return () => {};
  const align = () => element.scrollIntoView({ block: "start" });
  const observer = new ResizeObserver(align);
  const events = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
  const release = () => { observer.disconnect(); window.clearTimeout(timer); events.forEach((name) => document.removeEventListener(name, release, true)); };
  const timer = window.setTimeout(release, 5000);
  events.forEach((name) => document.addEventListener(name, release, { capture: true, passive: true }));
  observer.observe(page);
  return release;
}

/** A part of a long page that the section links can jump to, clear of the bar above it. */
export function Section({ id, children }: { id: string; children: React.ReactNode }) {
  return <div id={id} className="flex scroll-mt-16 flex-col gap-6 empty:hidden">{children}</div>;
}
