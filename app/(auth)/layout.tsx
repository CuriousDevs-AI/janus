import Link from "next/link";
import { Bot, Building2, IndianRupee, Users } from "lucide-react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";

/** Every sign-in page: the brand and what Janus does on the left (wide screens), the form on the
 * right. On a phone it is one column with the logo on top. */
const POINTS = [
  { icon: Building2, title: "Every team in one place", text: "Sales, finance, HR, projects, inventory and support share one login, and each person sees only what their role allows." },
  { icon: IndianRupee, title: "From enquiry to payment", text: "Leads from IndiaMART, Meta, WhatsApp and calls become deals, GST quotes and invoices, with payments and expenses tracked." },
  { icon: Users, title: "People and daily work", text: "Attendance, leave, payroll, tasks and approvals, with changes kept in the audit log." },
  { icon: Bot, title: "AI that helps, you decide", text: "Ask in English or Hinglish. Janus answers from your customer records and documents, and prepares the next step for you to approve." },
];

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="grid min-h-dvh flex-1 bg-background lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]">
      <aside className="relative hidden overflow-hidden border-r border-border bg-surface-2 lg:flex lg:flex-col lg:justify-between lg:p-12 xl:p-16">
        <div className="bg-grid pointer-events-none absolute inset-0 opacity-70 [mask-image:radial-gradient(ellipse_80%_70%_at_30%_40%,black,transparent)]" aria-hidden />
        <div className="pointer-events-none absolute -left-24 top-1/3 h-[420px] w-[520px] rounded-full opacity-[0.14] blur-[120px]" style={{ background: "radial-gradient(circle, #2563EB 0%, transparent 70%)" }} aria-hidden />

        <Link href="/login" className="relative z-10 flex items-center gap-2.5" aria-label="CuriousDevs Janus">
          <CuriousdevsLogo className="size-8 text-accent" />
          <span className="flex flex-col leading-none">
            <span className="text-[15px] font-semibold text-foreground">Curious<span className="text-accent">Devs</span></span>
            <span className="mt-0.5 text-[11px] text-muted-foreground">Janus</span>
          </span>
        </Link>

        <div className="relative z-10 max-w-lg">
          <CuriousdevsLogo className="mb-8 size-20 text-accent" loading />
          <h2 className="text-[34px] font-semibold leading-[1.15] tracking-tight text-foreground xl:text-[40px]">
            Your whole business,
            <br />
            <span className="text-accent">with intelligence built in.</span>
          </h2>
          <ul className="mt-10 grid gap-5">
            {POINTS.map(({ icon: Icon, title, text }) => (
              <li key={title} className="flex gap-3.5">
                <span className="flex size-9 shrink-0 items-center justify-center border border-border bg-surface text-accent"><Icon className="size-4" aria-hidden /></span>
                <span>
                  <span className="block text-sm font-semibold text-foreground">{title}</span>
                  <span className="mt-0.5 block text-[13px] leading-5 text-muted-foreground">{text}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>

        <p className="relative z-10 text-xs text-muted-foreground">Built for Indian businesses · CRM, finance, HR and operations in one place</p>
      </aside>

      <div className="relative flex flex-col items-center justify-center px-4 py-10 sm:px-8">
        <div className="bg-grid pointer-events-none absolute inset-0 opacity-60 [mask-image:radial-gradient(ellipse_70%_50%_at_50%_20%,black,transparent)] lg:hidden" aria-hidden />
        <Link href="/login" className="relative z-10 mb-8 flex items-center gap-2.5 lg:hidden" aria-label="CuriousDevs Janus">
          <CuriousdevsLogo className="size-9 text-accent" loading />
          <span className="flex flex-col leading-none">
            <span className="text-[15px] font-semibold text-foreground">Curious<span className="text-accent">Devs</span></span>
            <span className="mt-0.5 text-[11px] text-muted-foreground">Janus</span>
          </span>
        </Link>
        <main className="relative z-10 w-full max-w-[400px]">{children}</main>
      </div>
    </div>
  );
}
