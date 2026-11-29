import {
  Bot, Calendar, FileSpreadsheet, Globe, Key, Mail, Megaphone, MessageCircle, Phone, Plug, ShoppingBag,
  ShoppingCart, Wallet, Webhook, type LucideIcon,
} from "lucide-react";
import type { Health, PluginAvailability } from "@/lib/api/plugins-types";
import { cn } from "@/lib/utils";

const CATEGORY_ICONS: Record<string, LucideIcon> = {
  Marketplaces: ShoppingBag,
  Ads: Megaphone,
  Messaging: MessageCircle,
  Email: Mail,
  "Forms & sheets": Globe,
  Telephony: Phone,
  "Automation tools": Webhook,
  "Bring your data": FileSpreadsheet,
  Finance: Wallet,
  Productivity: Calendar,
  Commerce: ShoppingCart,
};

const PLUGIN_ICONS: Record<string, LucideIcon> = { rest_api: Key, zapier: Bot, make: Bot, pabbly: Bot };

export function pluginIcon(plugin: string, category: string): LucideIcon {
  return PLUGIN_ICONS[plugin] ?? CATEGORY_ICONS[category] ?? Plug;
}

export const AVAILABILITY_LABEL: Record<PluginAvailability, string> = {
  available: "Available",
  needs_approval: "Waiting for approval",
  coming_next: "Coming next",
  later: "Later",
};

export const HEALTH_LABEL: Record<Health, string> = {
  connected: "Connected",
  needs_attention: "Needs attention",
  disconnected: "Disconnected",
};

export function HealthDot({ health, className }: { health: Health; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-block size-2 shrink-0",
        health === "connected" ? "bg-success" : health === "needs_attention" ? "bg-warning" : "bg-muted-foreground/40",
        className,
      )}
    />
  );
}

export function IndiaBadge() {
  return <span className="border border-border px-1 py-px text-[10px] font-medium uppercase tracking-wide text-muted-foreground">India</span>;
}
