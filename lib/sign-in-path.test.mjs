// Run with: node --test lib/sign-in-path.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { samePath, signInFor } from "./sign-in-path.ts";

test("a page of this site is kept, with its query", () => {
  assert.equal(samePath("/leads/9296"), "/leads/9296");
  assert.equal(samePath("/deals?stage=won#top"), "/deals?stage=won#top");
  assert.equal(signInFor("/leads/9296?tab=notes"), "/login?next=%2Fleads%2F9296%3Ftab%3Dnotes");
});

test("another site, or no path, is never a place to return to", () => {
  for (const next of ["https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "javascript:alert(1)", "leads", "", null, undefined]) {
    assert.equal(samePath(next), null, String(next));
  }
  assert.equal(signInFor("//evil.example"), "/login");
  assert.equal(signInFor("/"), "/login");
});
