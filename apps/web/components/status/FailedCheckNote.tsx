import { cn } from "@/lib/utils";
import { TraceSample } from "@/components/status/PulseHistory";

/**
 * "Last check failed on <date>": a neutral note that sits beside a label and never changes it.
 * The small drawing is the pulse history's own lifted-pen stroke, the stroke for a check that
 * did not finish.
 */
export function FailedCheckNote({
  date,
  className,
  showStroke = true,
  explain = true,
}: {
  date: string;
  className?: string;
  /** Draw the lifted-pen stroke beside the text. */
  showStroke?: boolean;
  /** Add "The label is unchanged." Leave off in dense lists such as the board. */
  explain?: boolean;
}) {
  return (
    <p className={cn("flex items-center gap-2 text-sm text-ink-soft", className)}>
      {showStroke ? <TraceSample kind="lift" className="shrink-0" /> : null}
      <span>
        Last check failed on <time dateTime={date}>{date}</time>.
        {explain ? " The label is unchanged." : ""}
      </span>
    </p>
  );
}
