import type { DiffLine } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * A fix as a diff. Every changed line keeps its `+` or `-`, so the change reads without colour.
 * The block scrolls sideways inside itself and can be focused for keyboard scrolling.
 */

const sign: Record<DiffLine["kind"], string> = { add: "+", del: "-", ctx: " " };

export function diffToText(lines: DiffLine[]): string {
  return lines.map((l) => `${sign[l.kind]} ${l.text}`).join("\n");
}

export function DiffView({
  lines,
  target,
  className,
}: {
  lines: DiffLine[];
  /** What the lines belong to, for example "README install step". */
  target: string;
  className?: string;
}) {
  return (
    <figure className={cn("mt-3", className)}>
      <figcaption className="mb-1.5 text-sm text-ink-soft">Fix as a diff: {target}</figcaption>
      <pre
        tabIndex={0}
        aria-label={`Fix as a diff: ${target}`}
        className="scroll-x max-w-full min-w-0 rounded-md border border-rule bg-well py-3 text-[0.8125rem] leading-[1.75] [--scroll-cover:var(--well)]"
      >
        <code className="block min-w-max">
          {lines.map((l, i) => (
            <span
              key={`${i}-${l.text}`}
              className={cn(
                "block px-4 whitespace-pre",
                l.kind === "add" && "bg-verdigris/15",
                l.kind === "del" && "bg-rose/15",
              )}
            >
              <span
                className={cn(
                  "inline-block w-[2ch] font-medium",
                  l.kind === "add" && "text-verdigris",
                  l.kind === "del" && "text-rose",
                )}
              >
                {sign[l.kind]}
              </span>
              {l.text}
            </span>
          ))}
        </code>
      </pre>
    </figure>
  );
}
