import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";

test("every permission a menu asks for is one the server grants", () => {
  const server = new URL("../backend/janus_api/", import.meta.url);
  const known = readdirSync(server, { recursive: true }).filter((file) => file.endsWith(".py")).map((file) => readFileSync(new URL(file, server), "utf8")).join("\n");
  const asked = [...new Set([...readFileSync(new URL("./nav-config.ts", import.meta.url), "utf8").matchAll(/requiredPermission: "([^"]+)"/g)].map((match) => match[1]))];
  assert.ok(asked.length > 5);
  assert.deepEqual(asked.filter((permission) => !known.includes(`"${permission}"`)), []);
});
