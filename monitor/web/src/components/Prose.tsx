import type { ReactNode } from "react";

// Agents write Markdown. This shows the parts that matter for reading along (code
// blocks, inline code, bold, headings) and leaves the rest as typed. Everything goes
// through React as text, never as HTML: what an agent or a tool wrote is not trusted.

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;

function inline(text: string): ReactNode[] {
  return text.split(INLINE).map((piece, index) => {
    if (piece.length > 2 && piece.startsWith("`") && piece.endsWith("`")) return <code key={index}>{piece.slice(1, -1)}</code>;
    if (piece.length > 4 && piece.startsWith("**") && piece.endsWith("**")) return <strong key={index}>{piece.slice(2, -2)}</strong>;
    return piece;
  });
}

function blocks(text: string, keyBase: number): ReactNode[] {
  return text
    .split(/\n{2,}/)
    .map((block) => block.replace(/^\n+|\s+$/g, ""))
    .filter((block) => block.length > 0)
    .map((block, index) => {
      const heading = /^#{1,6}\s+(.*)$/.exec(block);
      if (heading && !block.includes("\n")) {
        return (
          <p key={`${keyBase}-${index}`} className="prose__heading">
            {inline(heading[1] ?? "")}
          </p>
        );
      }
      return <p key={`${keyBase}-${index}`}>{inline(block)}</p>;
    });
}

export function Prose({ text }: { text: string }) {
  const parts = text.split("```");
  return (
    <div className="prose">
      {parts.map((part, index) => {
        if (index % 2 === 0) return blocks(part, index);
        // The first line of a code block names its language; it is not part of the code.
        const code = part.replace(/^[^\n]*\n/, "").replace(/\n$/, "");
        return <pre key={index}>{code || part}</pre>;
      })}
    </div>
  );
}
