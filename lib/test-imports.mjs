// For tests of files that import through "@/", which Node does not know: import this first, then
// the file under test with `await import(...)`.
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";

const root = new URL("../", import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    if (!specifier.startsWith("@/")) return next(specifier, context);
    const file = [".ts", ".tsx", "/index.ts"].map((end) => new URL(specifier.slice(2) + end, root)).find((url) => existsSync(url));
    return next(file?.href ?? specifier, context);
  },
});
