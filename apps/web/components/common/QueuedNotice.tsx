import { CircleAlert, Clock } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { dailyLimitDate, enqueueNoticeText, type EnqueueResult } from "@/lib/enqueue";
import { cn } from "@/lib/utils";

/**
 * Inline notice for an `enqueue` outcome (web-panel R17, R18).
 *
 * Renders queued, daily-limit-queued and refused results using the shared `Alert` surface.
 * Validation results return `null` so the caller renders them inline on the named field.
 */
export function QueuedNotice({
  result,
  className,
}: {
  result: EnqueueResult | null | undefined;
  className?: string;
}) {
  if (!result || "error" in result) return null;

  const isRefused = result.status === "refused";
  const copy = enqueueNoticeText(result);
  const dailyDate =
    result.status === "queued" && result.reason === "daily_limit"
      ? dailyLimitDate(result.earliest_run_at)
      : null;

  return (
    <Alert
      variant={isRefused ? "destructive" : "default"}
      role={isRefused ? "alert" : "status"}
      className={cn("max-w-[66ch]", className)}
    >
      {isRefused ? <CircleAlert aria-hidden="true" /> : <Clock aria-hidden="true" />}
      <AlertTitle>{copy.title}</AlertTitle>
      <AlertDescription>
        {dailyDate && result.status === "queued" && result.reason === "daily_limit" ? (
          <>
            Daily run limit reached; your request is queued and will run on{" "}
            <time dateTime={result.earliest_run_at} className="tabular-nums">
              {dailyDate}
            </time>
            .
          </>
        ) : (
          copy.description
        )}
      </AlertDescription>
    </Alert>
  );
}
