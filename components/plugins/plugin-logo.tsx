import Image from "next/image";
import { createElement } from "react";
import {
  siGoogleads, siGooglecalendar, siGoogleforms, siGooglesheets, siHubspot, siInstagram, siMake, siMessenger, siMeta,
  siRazorpay, siShopify, siTata, siTypeform, siWhatsapp, siWoocommerce, siZapier, siZoho, type SimpleIcon,
} from "simple-icons";
import { cn } from "@/lib/utils";
import { pluginIcon } from "./plugin-meta";

/** Brands simple-icons (CC0) has, drawn in their own colour. */
const SIMPLE_ICONS: Record<string, SimpleIcon> = {
  meta_lead_ads: siMeta,
  messenger: siMessenger,
  instagram_dm: siInstagram,
  whatsapp: siWhatsapp,
  google_ads: siGoogleads,
  google_sheets: siGooglesheets,
  google_forms: siGoogleforms,
  google_calendar: siGooglecalendar,
  typeform: siTypeform,
  zapier: siZapier,
  make: siMake,
  hubspot: siHubspot,
  zoho_crm: siZoho,
  zoho_books: siZoho,
  razorpay: siRazorpay,
  shopify: siShopify,
  woocommerce: siWoocommerce,
  tata_tele: siTata,
};

/** Logos taken from each brand's own website, served from public/plugins/logos. */
const LOGO_FILES: Record<string, string> = {
  indiamart: "indiamart.png",
  justdial: "justdial.svg",
  tradeindia: "tradeindia.png",
  exportersindia: "exportersindia.png",
  sulekha: "sulekha.svg",
  "99acres": "99acres.png",
  magicbricks: "magicbricks.png",
  housing: "housing.png",
  shiksha: "shiksha.png",
  collegedekho: "collegedekho.png",
  linkedin_lead_gen: "linkedin_lead_gen.png",
  pabbly: "pabbly.svg",
  leadsquared: "leadsquared.png",
  salesforce: "salesforce.svg",
  pipedrive: "pipedrive.png",
  freshsales: "freshsales.png",
  bitrix24: "bitrix24.svg",
  kylas: "kylas.png",
  telecrm: "telecrm.png",
  meritto: "meritto.png",
  tally: "tally.png",
  tally_ledgers: "tally.png",
  cashfree: "cashfree.png",
  outlook_calendar: "outlook_calendar.png",
  slack: "slack.png",
  microsoft_teams: "microsoft_teams.png",
  amazon_seller: "amazon_seller.png",
  exotel: "exotel.png",
  myoperator: "myoperator.png",
  knowlarity: "knowlarity.png",
  ozonetel: "ozonetel.png",
};

const SIZES = {
  xs: { tile: "size-5", mark: "size-3.5", icon: "size-3" },
  sm: { tile: "size-8", mark: "size-5", icon: "size-4" },
  md: { tile: "size-9", mark: "size-6", icon: "size-4" },
  lg: { tile: "size-10", mark: "size-7", icon: "size-5" },
} as const;

/**
 * A plugin's brand logo on a white tile with a 1px border, so it reads in light and dark mode.
 * Plugins without a brand (webhook, CSV, website forms…) keep their category icon.
 */
export function PluginLogo({
  plugin,
  category,
  size = "md",
  className,
}: {
  plugin: string;
  category: string;
  size?: keyof typeof SIZES;
  className?: string;
}) {
  const s = SIZES[size];
  const simple = SIMPLE_ICONS[plugin];
  const file = LOGO_FILES[plugin];
  if (!simple && !file) {
    return (
      <span aria-hidden className={cn("flex shrink-0 items-center justify-center border border-border bg-surface-2 text-muted-foreground", s.tile, className)}>
        {createElement(pluginIcon(plugin, category), { className: s.icon })}
      </span>
    );
  }
  return (
    <span aria-hidden className={cn("flex shrink-0 items-center justify-center border border-border bg-white", s.tile, className)}>
      {simple ? (
        <svg viewBox="0 0 24 24" className={s.mark} fill={`#${simple.hex}`} xmlns="http://www.w3.org/2000/svg">
          <path d={simple.path} />
        </svg>
      ) : (
        <span className={cn("relative", s.mark)}>
          <Image src={`/plugins/logos/${file}`} alt="" fill unoptimized sizes="32px" className="object-contain" />
        </span>
      )}
    </span>
  );
}
