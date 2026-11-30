"use client";

import * as React from "react";
import Link from "next/link";
import { Download, Share, SquarePlus, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/settings/section-ui";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { useInstall } from "@/lib/pwa/install";

/** My account → Profile: install Janus on this device, in the words that fit this browser. */
export function InstallJanusCard() {
  const { state, install } = useInstall();
  const run = async () => {
    const ok = await install();
    if (ok) toast.success("Janus is installed. Open it from your home screen or app list.");
  };
  return (
    <SectionCard
      title="Install Janus"
      description="Open Janus from your home screen or dock like an app. Today's tasks and your recent leads stay readable when the signal drops, and changes you make offline are sent when you're back."
      action={state === "prompt" ? <Button size="sm" onClick={() => void run()}><Download aria-hidden />Install Janus</Button> : undefined}
    >
      <div className="flex flex-col gap-3 text-[13px]">
        {state === "installed" && <p>Janus is installed on this device.</p>}
        {state === "prompt" && <p className="text-muted-foreground">Your browser can install Janus. It takes no space beyond a normal website and you can remove it like any app.</p>}
        {state === "ios" && <IosSteps />}
        {state === "unsupported" && (
          <p className="text-muted-foreground">
            This browser does not offer installing from the page. In Chrome or Edge, use the install icon in the address bar or the menu&apos;s &ldquo;Install Janus&rdquo;. On Android use Chrome; on iPhone or iPad use Safari&apos;s Share → Add to Home Screen. In Safari on a Mac, use File → Add to Dock.
          </p>
        )}
        <p className="text-muted-foreground">
          Your offline lists: <Link href="/offline" className="text-accent hover:underline">today&apos;s tasks and recent leads on this device</Link>. They are deleted from this device when you sign out.
        </p>
      </div>
    </SectionCard>
  );
}

function IosSteps() {
  return (
    <ol className="flex flex-col gap-1.5 text-foreground">
      <li className="flex items-center gap-2"><span className="text-muted-foreground">1.</span> In Safari, tap <Share className="size-4 text-accent" aria-label="Share" /> <strong>Share</strong>.</li>
      <li className="flex items-center gap-2"><span className="text-muted-foreground">2.</span> Tap <SquarePlus className="size-4 text-accent" aria-hidden /> <strong>Add to Home Screen</strong>, then <strong>Add</strong>.</li>
    </ol>
  );
}

const BANNER_KEY = "janus.pwa.banner-dismissed";

/** A small, dismissible bar on phones only, when this browser can install Janus. */
export function InstallBanner() {
  const { state, device, install } = useInstall();
  const [dismissed, setDismissed] = React.useState(true);
  React.useEffect(() => {
    let value: string | null = null;
    try { value = window.localStorage.getItem(BANNER_KEY); } catch { /* private mode */ }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from this browser after mount
    setDismissed(Boolean(value));
  }, []);
  if (dismissed || device !== "phone" || (state !== "prompt" && state !== "ios")) return null;
  const close = () => {
    setDismissed(true);
    try { window.localStorage.setItem(BANNER_KEY, String(Date.now())); } catch { /* private mode */ }
  };
  return (
    <div role="region" aria-label="Install Janus" className="fixed inset-x-0 bottom-0 z-40 border-t border-border bg-surface px-4 pt-3 shadow-lg" style={{ paddingBottom: "max(12px, env(safe-area-inset-bottom))" }}>
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center bg-[#0a1424] text-white" aria-hidden><CuriousdevsLogo className="size-6" /></span>
        <div className="min-w-0 flex-1 text-[13px]">
          <p className="font-medium">Install Janus on this phone</p>
          {state === "ios"
            ? <p className="text-muted-foreground">Tap <Share className="inline size-3.5 align-[-2px]" aria-label="Share" /> Share, then Add to Home Screen.</p>
            : <p className="text-muted-foreground">One tap from your home screen, with today&apos;s tasks offline.</p>}
        </div>
        {state === "prompt" && <Button size="sm" onClick={() => void install().then((ok) => { if (ok) close(); })}>Install</Button>}
        <Button size="icon" variant="ghost" aria-label="Not now" onClick={close}><X aria-hidden /></Button>
      </div>
    </div>
  );
}
