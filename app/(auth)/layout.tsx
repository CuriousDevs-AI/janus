import Link from "next/link";
import { AuthShowcase } from "@/components/auth/auth-showcase";
import styles from "@/components/auth/auth.module.css";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { cn } from "@/lib/utils";

/** The brand, as on every sign-in page. */
function Brand({ className }: { className?: string }) {
  return (
    <Link href="/login" className={cn("relative z-10 flex w-fit items-center gap-3", className)} aria-label="CuriousDevs Janus">
      <CuriousdevsLogo className="size-9 text-accent" loading />
      <span className="text-[19px] font-semibold tracking-tight text-foreground">Curious<span className="text-accent">Devs</span></span>
      <span className="h-8 w-px bg-accent" aria-hidden />
      <span className="text-[24px] font-semibold tracking-tight text-foreground">Janus</span>
    </Link>
  );
}

/** Every sign-in page. Wide screens: what Janus does, the cube of workspaces, then the form. Smaller
 * windows drop the cube, and a phone shows only the logo and the form. The form comes first in the
 * page, so the keyboard and screen readers reach it before the rest. */
export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className={cn(styles.root, "relative grid min-h-dvh flex-1 overflow-x-clip lg:grid-cols-[minmax(0,580px)_minmax(0,460px)] lg:justify-center xl:grid-cols-[minmax(0,1fr)_minmax(0,460px)] xl:px-[max(0px,calc((100vw-1460px)/2))] 2xl:grid-cols-[minmax(0,1fr)_minmax(0,490px)]")}>
      <svg className={styles.waves} viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice" aria-hidden>
        <defs>
          <linearGradient id="auth-wave-1" x1="0" y1="0" x2="1" y2="1"><stop offset="0" /><stop offset="1" /></linearGradient>
          <linearGradient id="auth-wave-2" x1="0" y1="1" x2="1" y2="0"><stop offset="0" /><stop offset="1" /></linearGradient>
        </defs>
        <path d="M640 0H960C820 110 790 230 800 330C700 260 620 130 640 0Z" fill="url(#auth-wave-1)" />
        <path d="M600 900C700 760 860 720 980 600C1040 540 1080 470 1090 400C1230 560 1130 800 960 900Z" fill="url(#auth-wave-2)" />
      </svg>

      <div className="relative z-10 flex flex-col items-center justify-center px-4 py-10 sm:px-8 lg:order-2">
        <Brand className="mb-8 lg:hidden" />
        <main className={cn(styles.card, "w-full max-w-[440px]")}>{children}</main>
      </div>

      <aside className={cn(styles.side, "relative hidden flex-col justify-between gap-6 self-center p-10 lg:order-1 lg:flex xl:pl-12 xl:pr-0")}>
        <Brand className="px-2.5" />
        <div className="grid items-center gap-x-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] 2xl:grid-cols-[minmax(0,480px)_minmax(0,1fr)]">
          <div className={cn(styles.intro, "relative z-10 mb-4 max-w-[540px] self-end px-2.5")}>
            <h2 className="whitespace-nowrap text-[34px] font-semibold leading-[1.15] tracking-tight text-foreground xl:text-[31px] min-[1440px]:text-[36px] 2xl:text-[41px]">
              Your whole business,
              <br />
              <span className="text-accent">with intelligence built in.</span>
            </h2>
            <p className="mt-4 max-w-[440px] text-[15px] font-medium leading-6 text-muted-foreground">
              Follow one enquiry all the way to a paid invoice, with the people, stock and projects behind it in the same place.
            </p>
          </div>
          <AuthShowcase />
        </div>
        <div className={cn(styles.foot, "relative z-10 flex max-w-[520px] items-center justify-between border-t border-border px-2.5 pt-4 text-xs text-muted-foreground")}>
          <span className="font-semibold text-foreground">CuriousDevs <span className="text-accent">•</span> Janus</span>
          <span className="italic">Think Deeper. Build Smarter.</span>
        </div>
      </aside>
    </div>
  );
}
