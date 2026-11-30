import * as React from "react";
import Link from "next/link";
import { parseMarkdown, type Block, type Inline } from "@/lib/ai/markdown";
import { cn } from "@/lib/utils";

/**
 * An AI answer drawn from its markdown with React elements only: bold, italic, code, lists,
 * tables and links. Model text never becomes HTML. A link inside Janus opens in the app; one
 * outside opens in a new tab and shows its site, so nobody follows a link blind.
 */
export function Markdown({ text, className }: { text: string; className?: string }) {
  const blocks = React.useMemo(() => parseMarkdown(text), [text]);
  return <div className={cn("flex flex-col gap-2 leading-relaxed", className)}>{blocks.map((block, index) => <BlockView key={index} block={block} />)}</div>;
}

function BlockView({ block }: { block: Block }) {
  switch (block.type) {
    case "p": return <p><Inlines parts={block.content} /></p>;
    case "h": return <p className={cn("font-semibold", block.level <= 2 ? "text-[15px]" : "text-sm")}><Inlines parts={block.content} /></p>;
    case "hr": return <hr className="border-border" />;
    case "code": return <pre className="overflow-x-auto border border-border bg-surface px-3 py-2 font-mono text-xs">{block.text}</pre>;
    case "ul": case "ol": return <ListView block={block} />;
    case "table": return <div className="overflow-x-auto border border-border bg-surface">
      <table className="w-full border-collapse text-left text-[13px]">
        <thead><tr className="bg-surface-2">{block.head.map((cell, index) => <th key={index} className="border-b border-border px-3 py-1.5 font-medium"><Inlines parts={cell} /></th>)}</tr></thead>
        <tbody>{block.rows.map((row, rowIndex) => <tr key={rowIndex} className={rowIndex ? "border-t border-border" : ""}>{row.map((cell, index) => <td key={index} className="px-3 py-1.5 align-top"><Inlines parts={cell} /></td>)}</tr>)}</tbody>
      </table>
    </div>;
  }
}

function ListView({ block }: { block: Extract<Block, { type: "ul" | "ol" }> }) {
  const items = block.items.map((item, index) => <li key={index} className="pl-0.5"><Inlines parts={item.content} />{item.sub && (item.sub.type === "ul" || item.sub.type === "ol") && <ListView block={item.sub} />}</li>);
  return block.type === "ol"
    ? <ol start={block.start} className="ml-5 list-decimal space-y-1">{items}</ol>
    : <ul className="ml-5 list-disc space-y-1">{items}</ul>;
}

function Inlines({ parts }: { parts: Inline[] }) {
  return <>{parts.map((part, index) => <InlineView key={index} part={part} />)}</>;
}

function InlineView({ part }: { part: Inline }) {
  switch (part.type) {
    case "text": return <>{part.text}</>;
    case "br": return <br />;
    case "strong": return <strong className="font-semibold"><Inlines parts={part.children} /></strong>;
    case "em": return <em><Inlines parts={part.children} /></em>;
    case "code": return <code className="border border-border bg-surface px-1 font-mono text-[12px]">{part.text}</code>;
    case "link": {
      if (!part.external) return <Link href={part.href} className="font-medium text-accent hover:underline"><Inlines parts={part.children} /></Link>;
      const host = new URL(part.href).hostname;
      return <a href={part.href} target="_blank" rel="noopener noreferrer nofollow" className="font-medium text-accent hover:underline">
        <Inlines parts={part.children} /><span className="ml-1 text-[11px] font-normal text-muted-foreground">({host})</span>
      </a>;
    }
  }
}
