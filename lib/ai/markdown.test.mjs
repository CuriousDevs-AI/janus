// Run with: node --test lib/ai/markdown.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { markdownToPlain, parseInline, parseMarkdown, safeHref } from "./markdown.ts";

test("bold, italic, code and an internal link", () => {
  assert.deepEqual(parseInline("**[QA AI Ramesh Gupta](/leads/76)** is *new*, see `deal 27`"), [
    { type: "strong", children: [{ type: "link", href: "/leads/76", external: false, children: [{ type: "text", text: "QA AI Ramesh Gupta" }] }] },
    { type: "text", text: " is " },
    { type: "em", children: [{ type: "text", text: "new" }] },
    { type: "text", text: ", see " },
    { type: "code", text: "deal 27" },
  ]);
});

test("unsafe links stay text, and nothing becomes HTML", () => {
  for (const href of ["javascript:alert(1)", "data:text/html,hi", "//evil.example/x", "/\\evil.example", "ftp://x.example/f", "https://user:pw@x.example/"]) {
    assert.equal(safeHref(href), null, href);
  }
  assert.deepEqual(parseInline("[click](javascript:alert(1))"), [{ type: "text", text: "[click](javascript:alert(1))" }]);
  const parts = parseInline("[click](javascript:alert)");
  assert.deepEqual(parts, [{ type: "text", text: "click" }]);
  assert.deepEqual(parseInline("<img src=x onerror=alert(1)>"), [{ type: "text", text: "<img src=x onerror=alert(1)>" }]);
  assert.deepEqual(safeHref("https://example.com/a?b=1"), { href: "https://example.com/a?b=1", external: true });
});

test("citations, rupees and snake_case are left alone", () => {
  assert.deepEqual(parseInline("Sales ₹1,92,920 [F3] from lead_source_web, 2 * 3"), [{ type: "text", text: "Sales ₹1,92,920 [F3] from lead_source_web, 2 * 3" }]);
});

test("lists, nested items, tables and paragraphs", () => {
  const blocks = parseMarkdown([
    "**Money collected this month:** ₹0 [F5]",
    "Owed: ₹2,02,566",
    "",
    "- Arjun: ₹2.6L",
    "  - deal 24",
    "- Rohan: ₹3.67L",
    "",
    "1. Call Ramesh",
    "2. Send quote",
    "",
    "| Rep | Won |",
    "|---|---:|",
    "| Priya | ₹6.13L |",
    "| Arjun |",
  ].join("\n"));
  assert.deepEqual(blocks.map((block) => block.type), ["p", "ul", "ol", "table"]);
  assert.deepEqual(blocks[0].content.map((part) => part.type), ["strong", "text", "br", "text"]);
  assert.equal(blocks[1].items.length, 2);
  assert.equal(blocks[1].items[0].sub.items[0].content[0].text, "deal 24");
  assert.equal(blocks[2].start, 1);
  assert.equal(blocks[2].items.length, 2);
  assert.equal(blocks[3].head.length, 2);
  assert.equal(blocks[3].rows.length, 2);
  assert.equal(blocks[3].rows[1].length, 2);
});

test("copy gives plain text", () => {
  const plain = markdownToPlain("**Lead:** [Ramesh](/leads/76), see [site](https://example.com)\n\n- one\n- *two*\n\n| a | b |\n|--|--|\n| 1 | 2 |");
  assert.equal(plain, "Lead: Ramesh, see site (https://example.com/)\n\n- one\n- two\n\na | b\n1 | 2");
});
