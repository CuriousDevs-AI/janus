// For tests of files that import through "@/", or without an ending ("./core"), which Node does not know: import this first, then
// the file under test with `await import(...)`.
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";

const root = new URL("../", import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    const own = specifier.startsWith("@/");
    if (!own && !/^\.\.?\//.test(specifier)) return next(specifier, context);
    const [path, from] = own ? [specifier.slice(2), root] : [specifier, context.parentURL];
    const file = [".ts", ".tsx", "/index.ts"].map((end) => new URL(path + end, from)).find((url) => existsSync(url));
    return next(file?.href ?? specifier, context);
  },
});
