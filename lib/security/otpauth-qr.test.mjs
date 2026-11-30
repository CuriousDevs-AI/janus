// Run with: node --test lib/security/otpauth-qr.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import QRCode from "qrcode";
import { otpauthQr } from "./otpauth-qr.ts";

const uri = "otpauth://totp/Janus:asha.verma%40example.in?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=Janus&algorithm=SHA1&digits=6&period=30";

/** Redraws the matrix from the path, to compare it module by module with the library's own. */
function fromPath(path, size) {
  const cells = new Uint8Array(size * size);
  for (const [, col, row, run] of path.matchAll(/M(\d+) (\d+)h(\d+)v1h-\d+z/g)) {
    for (let c = Number(col); c < Number(col) + Number(run); c++) cells[Number(row) * size + c] = 1;
  }
  return cells;
}

test("encodes exactly the otpauth link the server returned", () => {
  const qr = otpauthQr(uri);
  const reference = QRCode.create(uri, { errorCorrectionLevel: "M" });
  const text = reference.segments.map((segment) => typeof segment.data === "string" ? segment.data : new TextDecoder().decode(Uint8Array.from(segment.data))).join("");
  assert.equal(text, uri);
  assert.equal(qr.version, reference.version);
  assert.equal(qr.size, 4 * qr.version + 17);
  assert.deepEqual(fromPath(qr.path, qr.size), Uint8Array.from(reference.modules.data, Number));
});

test("a typical link fits a small, easily scanned code", () => {
  const qr = otpauthQr(uri);
  assert.ok(qr.version >= 5 && qr.version <= 10, `version ${qr.version}`);
});

test("refuses anything that is not an authenticator link", () => {
  assert.throws(() => otpauthQr("https://example.com/?secret=ABC"));
});
