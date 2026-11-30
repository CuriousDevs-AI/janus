import QRCode from "qrcode";

/** A QR code drawn as one SVG path, one unit per module, without the quiet zone. */
export type OtpauthQr = { size: number; version: number; path: string };

/**
 * Encodes an authenticator-app link (otpauth://…) as a QR code, entirely in this browser. The
 * link holds the two-step secret, so it never goes to a QR service or any other URL, and it is
 * never logged. Dark modules are merged into horizontal runs to keep the path short.
 */
export function otpauthQr(uri: string): OtpauthQr {
  if (!uri.startsWith("otpauth://")) throw new Error("Not an authenticator link.");
  const qr = QRCode.create(uri, { errorCorrectionLevel: "M" });
  const { size, data } = qr.modules;
  let path = "";
  for (let row = 0; row < size; row++) {
    let col = 0;
    while (col < size) {
      if (!data[row * size + col]) { col++; continue; }
      const startCol = col;
      while (col < size && data[row * size + col]) col++;
      const run = col - startCol;
      path += `M${startCol} ${row}h${run}v1h-${run}z`;
    }
  }
  return { size, version: qr.version, path };
}
