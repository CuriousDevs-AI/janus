/**
 * The small, safe slice of markdown an AI answer uses: bold, italic, inline code, links, lists,
 * tables, headings and code blocks. It parses into plain data that the chat draws with React
 * elements, so no text from a model ever becomes HTML. Raw HTML in an answer stays visible text.
 *
 * Links: one inside Janus ("/leads/76") opens in the app; one outside only if it is http(s), and
 * the chat then shows where it goes. Anything else (javascript:, data:, "//host") stays text.
 */

export type Inline =
  | { type: "text"; text: string }
  | { type: "strong"; children: Inline[] }
  | { type: "em"; children: Inline[] }
  | { type: "code"; text: string }
  | { type: "link"; href: string; external: boolean; children: Inline[] }
  | { type: "br" };

export type ListItem = { content: Inline[]; sub?: Block };

export type Block =
  | { type: "p"; content: Inline[] }
  | { type: "h"; level: number; content: Inline[] }
  | { type: "ul"; items: ListItem[] }
  | { type: "ol"; start: number; items: ListItem[] }
  | { type: "table"; head: Inline[][]; rows: Inline[][][] }
  | { type: "code"; text: string }
  | { type: "hr" };

/** Where a link may go: "internal" for a path in Janus, "external" for http(s), else null. */
export function safeHref(raw: string): { href: string; external: boolean } | null {
  const href = raw.trim();
  // A path inside the app; "//host" and "/\host" would leave it.
  if (/^\/(?![/\\])/.test(href) && !/[\s<>"']/.test(href)) return { href, external: false };
  if (!/^https?:\/\//i.test(href)) return null;
  try {
    const url = new URL(href);
    if ((url.protocol !== "http:" && url.protocol !== "https:") || !url.hostname || url.username || url.password) return null;
    return { href: url.href, external: true };
  } catch {
    return null;
  }
}

const INLINE = [
  { kind: "escape", re: /\\([\\`*_[\]()#+\-.!|~>])/ },
  { kind: "code", re: /`([^`\n]+)`/ },
  { kind: "link", re: /\[([^\]\n]+)\]\(\s*<?([^()\s<>]+)>?(?:\s+"[^"\n]*")?\s*\)/ },
  { kind: "strong", re: /\*\*(?=\S)([\s\S]+?)(?<=\S)\*\*|__(?=\S)([\s\S]+?)(?<=\S)__(?!\w)/ },
  { kind: "em", re: /\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*|(?<![\w\\])_(?=\S)([^_\n]+?)(?<=\S)_(?!\w)/ },
] as const;

/** One line or cell of text into its bold, italic, code and link parts. */
export function parseInline(source: string, depth = 0): Inline[] {
  const out: Inline[] = [];
  const pushText = (text: string) => {
    if (!text) return;
    const last = out[out.length - 1];
    if (last && last.type === "text") last.text += text;
    else out.push({ type: "text", text });
  };
  let rest = source;
  while (rest) {
    let best: { kind: string; match: RegExpExecArray } | null = null;
    if (depth < 6) {
      for (const { kind, re } of INLINE) {
        const match = re.exec(rest);
        if (match && (!best || match.index < best.match.index)) best = { kind, match };
      }
    }
    if (!best) { pushText(rest); break; }
    const { kind, match } = best;
    pushText(rest.slice(0, match.index));
    rest = rest.slice(match.index + match[0].length);
    if (kind === "escape") pushText(match[1]);
    else if (kind === "code") out.push({ type: "code", text: match[1] });
    else if (kind === "strong") out.push({ type: "strong", children: parseInline(match[1] ?? match[2], depth + 1) });
    else if (kind === "em") out.push({ type: "em", children: parseInline(match[1] ?? match[2], depth + 1) });
    else {
      const target = safeHref(match[2]);
      // Labels hold no further links: "[a [b](/x)](/y)" is not something a model needs.
      const children = parseInline(match[1], depth + 1).map((part) => part.type === "link" ? { type: "text" as const, text: plainInline(part.children) } : part);
      if (target) out.push({ type: "link", href: target.href, external: target.external, children });
      else pushText(plainInline(children));
    }
  }
  return out;
}

const BULLET = /^(\s*)[-*+•]\s+(.*)$/;
const NUMBER = /^(\s*)(\d{1,4})[.)]\s+(.*)$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const FENCE = /^\s*(```|~~~)/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function cells(line: string): string[] {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
  // "\|" is a pipe inside a cell.
  return row.split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

const isTableStart = (lines: string[], at: number) =>
  lines[at].includes("|") && at + 1 < lines.length && TABLE_RULE.test(lines[at + 1]) && lines[at + 1].includes("-");

function startsBlock(lines: string[], at: number): boolean {
  const line = lines[at];
  return !line.trim() || BULLET.test(line) || NUMBER.test(line) || HEADING.test(line) || FENCE.test(line) || RULE.test(line) || isTableStart(lines, at);
}

/** A whole answer into blocks. */
export function parseMarkdown(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let at = 0;
  while (at < lines.length) {
    const line = lines[at];
    if (!line.trim()) { at += 1; continue; }

    if (FENCE.test(line)) {
      const fence = line.trim().slice(0, 3);
      const body: string[] = [];
      at += 1;
      while (at < lines.length && !lines[at].trim().startsWith(fence)) { body.push(lines[at]); at += 1; }
      at += 1;
      blocks.push({ type: "code", text: body.join("\n") });
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ type: "h", level: heading[1].length, content: parseInline(heading[2]) });
      at += 1;
      continue;
    }

    if (RULE.test(line)) { blocks.push({ type: "hr" }); at += 1; continue; }

    if (isTableStart(lines, at)) {
      const head = cells(line).map((cell) => parseInline(cell));
      const rows: Inline[][][] = [];
      at += 2;
      while (at < lines.length && lines[at].includes("|") && lines[at].trim()) {
        const row = cells(lines[at]).map((cell) => parseInline(cell));
        // Every row as wide as the header, so the columns line up.
        while (row.length < head.length) row.push([]);
        rows.push(row.slice(0, Math.max(head.length, 1)));
        at += 1;
      }
      blocks.push({ type: "table", head, rows });
      continue;
    }

    if (BULLET.test(line) || NUMBER.test(line)) {
      const ordered = !BULLET.test(line);
      const first = ordered ? NUMBER.exec(line)! : null;
      const list: Block = ordered ? { type: "ol", start: Number(first![2]), items: [] } : { type: "ul", items: [] };
      const baseIndent = (BULLET.exec(line) ?? NUMBER.exec(line))![1].length;
      while (at < lines.length) {
        const current = lines[at];
        const bullet = BULLET.exec(current);
        const number = NUMBER.exec(current);
        const marker = bullet ?? number;
        if (marker) {
          const indent = marker[1].length;
          const text = bullet ? bullet[2] : number![3];
          const last = list.items[list.items.length - 1];
          if (indent > baseIndent && last) {
            // One level of nesting: a deeper item goes under the item before it.
            const nestedOrdered = !bullet;
            if (!last.sub) last.sub = nestedOrdered ? { type: "ol", start: Number(number![2]), items: [] } : { type: "ul", items: [] };
            if (last.sub.type === "ul" || last.sub.type === "ol") last.sub.items.push({ content: parseInline(text) });
            at += 1;
            continue;
          }
          if (Boolean(bullet) === ordered) break; // the other kind of list starts here
          list.items.push({ content: parseInline(text) });
          at += 1;
          continue;
        }
        // A wrapped line carries on the item before it; a blank line or a new block ends the list.
        if (!current.trim() || startsBlock(lines, at)) break;
        const last = list.items[list.items.length - 1];
        last.content.push({ type: "br" }, ...parseInline(current.trim()));
        at += 1;
      }
      blocks.push(list);
      continue;
    }

    // A paragraph: the lines up to the next blank line or block, line breaks kept.
    const content: Inline[] = [];
    while (at < lines.length && (content.length === 0 || !startsBlock(lines, at))) {
      if (content.length) content.push({ type: "br" });
      content.push(...parseInline(lines[at].trim()));
      at += 1;
    }
    blocks.push({ type: "p", content });
  }
  return blocks;
}

function plainInline(parts: Inline[]): string {
  return parts.map((part) => {
    if (part.type === "text" || part.type === "code") return part.text;
    if (part.type === "br") return "\n";
    if (part.type === "link") {
      const label = plainInline(part.children);
      return part.external && label !== part.href ? `${label} (${part.href})` : label;
    }
    return plainInline(part.children);
  }).join("");
}

function plainList(block: Block, indent: string): string[] {
  if (block.type !== "ul" && block.type !== "ol") return [];
  return block.items.flatMap((item, index) => [
    `${indent}${block.type === "ol" ? `${block.start + index}.` : "-"} ${plainInline(item.content)}`,
    ...(item.sub ? plainList(item.sub, `${indent}  `) : []),
  ]);
}

/** The answer as plain text, for "Copy answer": no ** or [](), an outside link's address kept. */
export function markdownToPlain(source: string): string {
  return parseMarkdown(source).map((block) => {
    switch (block.type) {
      case "p": case "h": return plainInline(block.content);
      case "code": return block.text;
      case "hr": return "";
      case "ul": case "ol": return plainList(block, "").join("\n");
      case "table": return [block.head, ...block.rows].map((row) => row.map(plainInline).join(" | ")).join("\n");
    }
  }).join("\n\n").trim();
}
