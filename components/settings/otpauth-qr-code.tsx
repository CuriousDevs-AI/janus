"use client";

import * as React from "react";
import { otpauthQr } from "@/lib/security/otpauth-qr";

/** Modules of white space around the code; scanners need four. */
const QUIET_ZONE = 4;

/**
 * The QR code an authenticator app scans to add Janus. Drawn here as SVG from the exact link the
 * server returned, black on white whatever the theme so phones can read it in dark mode.
 */
export function OtpauthQrCode({ uri }: { uri: string }) {
  const qr = React.useMemo(() => { try { return otpauthQr(uri); } catch { return null; } }, [uri]);
  if (!qr) return <p className="text-xs text-muted-foreground">The QR code could not be drawn. Enter the key below instead.</p>;
  const box = qr.size + QUIET_ZONE * 2;
  return <svg
    viewBox={`0 0 ${box} ${box}`}
    width={200}
    height={200}
    role="img"
    aria-label="QR code for adding Janus to your authenticator app"
    shapeRendering="crispEdges"
    className="block size-[200px] max-w-full shrink-0 border border-border bg-white"
  >
    <rect width={box} height={box} fill="#ffffff" />
    <path d={qr.path} transform={`translate(${QUIET_ZONE} ${QUIET_ZONE})`} fill="#000000" />
  </svg>;
}
