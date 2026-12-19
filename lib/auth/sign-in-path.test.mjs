// Run with: node --test lib/auth/sign-in-path.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { samePath, signInFor } from "./sign-in-path.ts";

test("a page of this site is kept, with its query", () => {
  assert.equal(samePath("/leads/9296"), "/leads/9296");
  assert.equal(samePath("/deals?stage=won#top"), "/deals?stage=won#top");
  assert.equal(samePath("/leads/./9296/../9296?tab=notes"), "/leads/9296?tab=notes");
  assert.equal(samePath("/settings?tab=workspace&view=overview&workspace=business"), "/settings?tab=workspace&view=overview&workspace=business");
  assert.equal(signInFor("/leads/9296?tab=notes"), "/login?next=%2Fleads%2F9296%3Ftab%3Dnotes");
  assert.equal(signInFor("/deals?stage=won#top"), "/login?next=%2Fdeals%3Fstage%3Dwon%23top");
});

test("another site, or no path, is never a place to return to", () => {
  for (const next of ["https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "javascript:alert(1)", "leads", "", null, undefined]) {
    assert.equal(samePath(next), null, String(next));
  }
  assert.equal(signInFor("//evil.example"), "/login");
  assert.equal(signInFor("/.//evil.example"), "/login");
  assert.equal(signInFor("/"), "/login");
});

test("a path that only becomes another site once its dot segments are read is refused", () => {
  for (const next of [
    "/.//evil.example", "/.//evil.example/", "/x/..//evil.example", "/%2e//evil.example", "/%2E//evil.example",
    "/./\\evil.example", "/x/../\\evil.example", "/%2e/\\evil.example", "/./%2e//evil.example", "/x/%2e%2e//evil.example",
    "/.//evil.example/leads?x=1", "/leads\\..", "/\n/evil.example", "/\r//evil.example", "/x\u0000",
  ]) {
    assert.equal(samePath(next), null, JSON.stringify(next));
  }
});
