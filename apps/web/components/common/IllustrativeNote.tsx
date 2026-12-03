import { cn } from "@/lib/utils";

/**
 * One quiet line on every page that shows fixture data. The default text is the wording the
 * brief fixes; pass children for the person, institution and synthetic variants.
 */
export const ILLUSTRATIVE_TEXT =
  "Illustrative: no engine run has happened yet; paper and repository facts are real.";
export const SYNTHETIC_TEXT =
  "Synthetic sample: the paper, its repository and its checks are invented for this design.";

export function IllustrativeNote({
  children,
  kind = "illustrative",
  className,
}: {
  children?: React.ReactNode;
  kind?: "illustrative" | "synthetic";
  className?: string;
}) {
  return (
    <p className={cn("max-w-[70ch] text-sm text-ink-soft", className)}>
      {children ?? (kind === "synthetic" ? SYNTHETIC_TEXT : ILLUSTRATIVE_TEXT)}
    </p>
  );
}
