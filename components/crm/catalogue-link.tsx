"use client";

import Link from "next/link";
import { Package } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";

/** Where the product catalogue lives: /products, opened from Quote Settings → Products & prices. */
export const PRODUCTS_HREF = "/products?workspace=crm-sales";

/**
 * Who may change the catalogue and its prices: the same rule as the products API
 * (crm/router.py _pricing_manager): people who run settings or approve discounts.
 */
export function useCanEditCatalogue(): boolean {
  const session = useSession();
  return can(session, "settings:manage") || can(session, "quotes:approve");
}

/**
 * Beside a quote's or deal's line items: a way to the catalogue for people who can change it, and,
 * when the catalogue is empty, what to do about it.
 */
export function CatalogueLink({ count, loading }: { count: number; loading?: boolean }) {
  const canEdit = useCanEditCatalogue();
  if (loading) return null;
  if (count === 0) {
    return canEdit ? (
      <p className="text-xs text-muted-foreground">
        Your product catalogue is empty, so every line is typed in.{" "}
        <Link href={PRODUCTS_HREF} className="font-medium text-foreground underline underline-offset-2">Add products and prices</Link>{" "}
        to pick them here with their HSN/SAC and GST rate.
      </p>
    ) : (
      <p className="text-xs text-muted-foreground">
        No products in the catalogue yet, so type each line in. A manager adds products in Quote Settings → Products &amp; prices.
      </p>
    );
  }
  if (!canEdit) return null;
  return (
    <Link href={PRODUCTS_HREF} className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground">
      <Package className="size-3.5" /> Manage products
    </Link>
  );
}
