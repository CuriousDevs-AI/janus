#!/usr/bin/env node
/**
 * Every API path the web app calls must (1) pass the proxy allowlist in
 * app/api/backend/[...path]/route.ts and (2) exist in the FastAPI app. A path that fails either
 * is a button that can never work, so this check fails the build.
 *
 * Usage: node scripts/check-api-routes.mjs [--routes routes.json]
 *   routes.json: [{"path": "/v1/leads/{lead_id}", "methods": ["GET"]}, ...]
 *   When --routes is not given, the backend is asked through backend/.venv (python must work there).
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { join, relative } from "node:path";

const root = new URL("..", import.meta.url).pathname;
const SOURCE_DIRS = ["app", "components", "lib", "features"];

function walk(dir, out = []) {
  let entries = [];
  try { entries = readdirSync(dir); } catch { return out; }
  for (const name of entries) {
    if (name === "node_modules" || name.startsWith(".")) continue;
    const full = join(dir, name);
    if (statSync(full).isDirectory()) walk(full, out);
    else if (/\.(tsx?|jsx?|mjs)$/.test(name)) out.push(full);
  }
  return out;
}

// The proxy's allowlist, read from its source so the check never drifts from it.
const proxySource = readFileSync(join(root, "app/api/backend/[...path]/route.ts"), "utf8");
const regexSource = proxySource.match(/const allowed = \/(.+)\/;\n/)?.[1];
if (!regexSource) throw new Error("Could not find the allowlist in the proxy route.");
const mainList = new RegExp(regexSource);
// The per-area lists (lib/api/routes/*.ts) the proxy also accepts: one regex literal per line.
const areaRoutes = readdirSync(join(root, "lib/api/routes"))
  .filter((name) => name.endsWith(".ts"))
  .flatMap((name) => [...readFileSync(join(root, "lib/api/routes", name), "utf8").matchAll(/^\s*\/(\^.*\$)\/[a-z]*,?\s*$/gm)].map((match) => new RegExp(match[1])));
const allowed = { test: (route) => mainList.test(route) || areaRoutes.some((pattern) => pattern.test(route)) };

// FastAPI routes, as regexes over concrete paths.
function backendRoutes() {
  const flag = process.argv.indexOf("--routes");
  if (flag > -1) return JSON.parse(readFileSync(process.argv[flag + 1], "utf8"));
  const python = join(root, "backend/.venv/bin/python");
  // The OpenAPI schema lists every mounted route and its methods, however routers are nested.
  const code = "import json, janus_api.main as m\npaths = m.app.openapi()['paths']\nprint(json.dumps([{'path': p, 'methods': sorted(k.upper() for k in ops)} for p, ops in paths.items()]))";
  return JSON.parse(execFileSync(python, ["-c", code], { cwd: join(root, "backend"), encoding: "utf8", env: process.env }));
}
const routes = backendRoutes()
  .filter((r) => r.path.startsWith("/v1/"))
  .map((r) => ({ ...r, re: new RegExp("^" + r.path.slice(3).replace(/\{[^}]+\}/g, "[^/]+") + "$") }));

// Calls look like api(`/leads/${id}/notes`, { method: "POST" }) or useApi<T>("/leads?x=1").
const CALL = /\b(?:api|useApi|useAllRows|apiFetch)(?:<[^>()]*>)?\(\s*(`[^`]*`|"[^"]*"|'[^']*')(\s*,\s*\{[^}]*?method:\s*"([A-Z]+)")?/g;

/**
 * The literal as concrete paths to try. An interpolated whole segment may be an id or a word
 * (`/duplicates/${kind}`), so both are tried; one glued to text (`/leads${query}`) is a query or
 * suffix and is dropped. A path whose first segment is interpolated cannot be checked.
 */
function concrete(literal) {
  let path = literal.slice(1, -1);
  if (!path.startsWith("/") || path.startsWith("/${")) return [];
  path = path.replace(/([^/])\$\{[^}]*\}/g, "$1");
  path = path.split("?")[0].replace(/\/+$/, "");
  if (path === "") return [];
  return ["1", "contact"].map((word) => path.replace(/\$\{[^}]*\}/g, word));
}

const problems = [];
let checked = 0;
for (const dir of SOURCE_DIRS) {
  for (const file of walk(join(root, dir))) {
    const text = readFileSync(file, "utf8");
    for (const m of text.matchAll(CALL)) {
      const candidates = concrete(m[1]);
      if (!candidates.length || candidates[0].startsWith("/api/")) continue;
      const method = m[3] ?? "GET";
      const line = text.slice(0, m.index).split("\n").length;
      const where = `${relative(root, file)}:${line}`;
      checked += 1;
      const verdicts = candidates.map((path) => {
        if (!allowed.test(path.slice(1))) return "blocked by the proxy allowlist";
        const match = routes.filter((r) => r.re.test(path));
        if (!match.length) return "no backend route";
        if (!match.some((r) => r.methods.includes(method)))
          return `backend has ${[...new Set(match.flatMap((r) => r.methods))].join(", ")} only`;
        return null;
      });
      if (verdicts.every(Boolean)) problems.push(`${where}  ${method} ${candidates[0]}  — ${verdicts[0]}`);
    }
  }
}

if (problems.length) {
  console.log(`${problems.length} of ${checked} API calls cannot work:\n`);
  for (const p of problems) console.log("  " + p);
  process.exit(1);
}
console.log(`All ${checked} API calls pass the proxy and exist in the backend.`);
