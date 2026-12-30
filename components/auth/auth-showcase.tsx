"use client";

import * as React from "react";
import { Bot, Boxes, Building2, FolderKanban, Headset, IndianRupee, MonitorCog, Pause, Play, TrendingUp, Users, WalletCards } from "lucide-react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { cn } from "@/lib/utils";
import { MODULES, POINTS, type ModuleId, type PointId } from "./modules";
import styles from "./auth.module.css";

const MODULE_ICONS: Record<ModuleId, React.ElementType> = { sales: TrendingUp, finance: IndianRupee, hr: Users, projects: FolderKanban, inventory: Boxes, support: Headset, it: MonitorCog };
const POINT_ICONS: Record<PointId, React.ElementType> = { teams: Building2, payment: WalletCards, people: Users, ai: Bot };

const STEP = 360 / MODULES.length;
/** How high each small cube floats, so the ring does not look like a flat wheel. */
const LIFT = [-26, 34, -64, 18, -40, 44, -8];
const SPIN = 9; // degrees a second: about six seconds for each workspace
const START = { x: -22, y: -14 };

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
/** The turn nearest to `from` that brings workspace `index` to the front. */
const facing = (index: number, from: number) => {
  const wanted = -index * STEP;
  return wanted + Math.round((from - wanted) / 360) * 360;
};
const frontOf = (turn: number) => ((Math.round(-turn / STEP) % MODULES.length) + MODULES.length) % MODULES.length;

/** A box drawn by the browser itself (CSS 3D), so the sign-in page loads no 3D library. */
function Box({ w, h, d, className, children }: { w: number; h: number; d: number; className?: string; children?: React.ReactNode }) {
  const side = (width: number, height: number, transform: string): React.CSSProperties => ({ width, height, marginLeft: -width / 2, marginTop: -height / 2, transform });
  return (
    <div className={cn(styles.box, className)}>
      <span className={cn(styles.face, styles.bottom)} style={side(w, d, `rotateX(-90deg) translateZ(${h / 2}px)`)} />
      {[0, 90, 180, 270].map((turn) => (
        <span key={turn} className={cn(styles.face, turn % 180 ? styles.flank : styles.front)} style={side(turn % 180 ? d : w, h, `rotateY(${turn}deg) translateZ(${(turn % 180 ? w : d) / 2}px)`)}>{children}</span>
      ))}
      <span className={cn(styles.face, styles.top)} style={side(w, d, `rotateX(90deg) translateZ(${h / 2}px)`)} />
    </div>
  );
}

export function AuthShowcase() {
  const [active, setActive] = React.useState(0);
  const [point, setPoint] = React.useState<PointId | null>(null);
  const [paused, setPaused] = React.useState(false);
  const stage = React.useRef<HTMLDivElement>(null);
  // Where the scene is turned, read and written on every frame, so it stays out of React state.
  const motion = React.useRef({ x: START.x, y: START.y, target: null as number | null, held: false, paused: false, drag: null as null | { id: number; x: number; y: number; moved: boolean } });

  React.useEffect(() => { motion.current.paused = paused; }, [paused]);

  React.useEffect(() => {
    const element = stage.current;
    if (!element) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    let last = 0;
    const tick = (time: number) => {
      const now = motion.current;
      const seconds = last ? Math.min(0.05, (time - last) / 1000) : 0;
      last = time;
      if (!now.drag) {
        if (now.target !== null) now.y = still.matches ? now.target : now.y + (now.target - now.y) * (1 - Math.exp(-6 * seconds));
        else if (!now.held && !now.paused && !still.matches) now.y -= SPIN * seconds;
      }
      element.style.setProperty("--ry", `${now.y.toFixed(2)}deg`);
      element.style.setProperty("--rx", `${now.x.toFixed(2)}deg`);
      setActive(frontOf(now.target ?? now.y));
      frame = requestAnimationFrame(tick);
    };
    // It costs nothing while it is not on screen (phones and small windows hide it).
    const seen = new IntersectionObserver(([entry]) => {
      cancelAnimationFrame(frame);
      last = 0;
      if (entry.isIntersecting) frame = requestAnimationFrame(tick);
    });
    seen.observe(element);
    return () => { seen.disconnect(); cancelAnimationFrame(frame); };
  }, []);

  const bring = (index: number) => { motion.current.target = facing(index, motion.current.y); };
  const release = () => { motion.current.held = false; motion.current.target = null; };

  function pointAt(id: PointId | null) {
    setPoint(id);
    const first = POINTS.find((item) => item.id === id)?.modules[0];
    // The first point is about every workspace, so it lights them all and turns nothing.
    if (id && id !== "teams" && first) bring(MODULES.findIndex((module) => module.id === first));
    else motion.current.target = null;
  }

  function down(event: React.PointerEvent) {
    if (event.button !== 0) return;
    motion.current.drag = { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
  }
  function move(event: React.PointerEvent<HTMLDivElement>) {
    const now = motion.current;
    if (!now.drag || now.drag.id !== event.pointerId) return;
    const dx = event.clientX - now.drag.x;
    const dy = event.clientY - now.drag.y;
    if (!now.drag.moved) {
      if (Math.abs(dx) + Math.abs(dy) < 4) return;
      now.drag.moved = true;
      now.target = null;
      event.currentTarget.setPointerCapture(event.pointerId);
    }
    now.y += dx * 0.45;
    now.x = clamp(now.x - dy * 0.3, -50, -6);
    now.drag.x = event.clientX;
    now.drag.y = event.clientY;
  }
  function up() {
    const now = motion.current;
    // Let go: settle on the workspace nearest the front.
    if (now.drag?.moved) now.target = facing(frontOf(now.y), now.y);
    now.drag = null;
  }

  const lit = point ? POINTS.find((item) => item.id === point)!.modules : [MODULES[active].id];

  return (
    <>
      <ul className="relative z-10 grid max-w-[500px] gap-0.5 xl:col-start-1">
        {POINTS.map(({ id, title, text }) => {
          const Icon = POINT_ICONS[id];
          return (
            <li key={id} onPointerEnter={() => pointAt(id)} onPointerLeave={() => pointAt(null)} className={cn(styles.point, "flex gap-3.5 px-2.5 py-2")} data-on={point === id || undefined}>
              <span className={cn(styles.pointIcon, "flex size-10 shrink-0 items-center justify-center text-accent")}><Icon className="size-[18px]" aria-hidden /></span>
              <span>
                <span className="block text-[15px] font-semibold text-foreground">{title}</span>
                <span className="mt-0.5 block text-[13px] leading-5 text-muted-foreground">{text}</span>
              </span>
            </li>
          );
        })}
      </ul>

      <section aria-label="Workspaces in Janus" className={cn(styles.sceneArea, "relative z-0 hidden flex-col items-center xl:flex")}>
        <div
          ref={stage}
          className={styles.stage}
          onPointerEnter={() => { motion.current.held = true; }}
          onPointerLeave={() => { if (!motion.current.drag) release(); }}
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={() => { up(); release(); }}
          onFocus={() => { motion.current.held = true; }}
          onBlur={release}
        >
          <div className={styles.glow} aria-hidden />
          <div className={styles.world}>
            <div className={styles.at} style={{ transform: "translateY(150px)" }} aria-hidden><Box w={300} h={16} d={300} className={styles.slab} /></div>
            <div className={styles.at} style={{ transform: "translateY(122px)" }} aria-hidden><Box w={228} h={20} d={228} className={styles.slabMid} /></div>
            <div className={styles.at} style={{ transform: "translateY(96px)" }} aria-hidden><Box w={176} h={18} d={176} className={styles.slab} /></div>
            <div className={styles.at} aria-hidden><div className={styles.float}><Box w={148} h={148} d={148} className={styles.core}><CuriousdevsLogo className="size-[88px]" /></Box></div></div>
            <div className={styles.at} aria-hidden><span className={styles.orbit} /></div>
            {MODULES.map(({ id, name }, index) => {
              const Icon = MODULE_ICONS[id];
              return (
                <div key={id} className={styles.at} style={{ transform: `rotateY(${index * STEP}deg) translate3d(0, ${LIFT[index]}px, 218px)`, "--turn": `${index * STEP}deg` } as React.CSSProperties} data-lit={lit.includes(id) || undefined}>
                  <div aria-hidden><Box w={42} h={42} d={42} className={styles.small}><Icon className="size-5" /></Box></div>
                  {/* Always faces the reader, so the name stays readable and the whole cube is one easy target. */}
                  <button type="button" className={styles.tag} aria-pressed={active === index} onFocus={() => bring(index)} onClick={() => bring(index)}><span>{name}</span></button>
                </div>
              );
            })}
          </div>
        </div>
        <div className={cn(styles.caption, "relative z-10 flex w-full max-w-[340px] items-start gap-3 px-4 py-3")}>
          <p className="min-h-[58px] flex-1">
            <span className="block text-[13px] font-semibold text-foreground">{MODULES[active].name}</span>
            <span className="mt-0.5 block text-[12px] leading-[18px] text-muted-foreground">{MODULES[active].text}</span>
          </p>
          <button type="button" onClick={() => setPaused((value) => !value)} aria-label={paused ? "Start the animation" : "Pause the animation"} className={cn(styles.pause, "flex size-7 shrink-0 items-center justify-center text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-accent")}>
            {paused ? <Play className="size-3.5" aria-hidden /> : <Pause className="size-3.5" aria-hidden />}
          </button>
        </div>
      </section>
    </>
  );
}
