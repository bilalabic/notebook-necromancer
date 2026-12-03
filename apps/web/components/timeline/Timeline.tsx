import type { StageState, TimelineStage } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * The run timeline: the eight states of a run in order, each with its state in words. The
 * running stage carries the live pulse, which moves only while that stage runs and holds still
 * under reduced motion. Server component.
 */

const stateWord: Record<StageState, string> = {
  done: "done",
  running: "running",
  waiting: "waiting",
  skipped: "skipped",
};

function LivePulse() {
  return (
    <svg
      viewBox="0 0 24 6"
      width={24}
      height={6}
      aria-hidden="true"
      focusable="false"
      className="shrink-0"
      style={{ "--trace-w": 1.6 } as React.CSSProperties}
    >
      <path className="trace-live-track" d="M0 3H24" />
      <path className="trace-live-pulse" d="M0 3H24" pathLength={100} />
    </svg>
  );
}

export function Timeline({
  stages,
  headingId = "timeline-title",
  className,
}: {
  stages: TimelineStage[];
  headingId?: string;
  className?: string;
}) {
  return (
    <section aria-labelledby={headingId} className={className}>
      <h3 id={headingId} className="text-lg">
        Run timeline
      </h3>
      <ol className="mt-3 ml-1 border-l border-rule-strong">
        {stages.map((s) => (
          <li
            key={s.id}
            aria-current={s.state === "running" ? "step" : undefined}
            className="relative flex items-baseline justify-between gap-4 py-1.5 pl-5 text-[0.9375rem] before:absolute before:top-[1.05rem] before:left-0 before:w-3 before:border-t before:border-rule-strong"
          >
            <span className={cn(s.state === "waiting" || s.state === "skipped" ? "text-ink-soft" : "text-ink")}>
              {s.label}
            </span>
            <span className="flex items-center gap-2 text-right text-sm text-ink-soft">
              {s.state === "running" ? <LivePulse /> : null}
              {s.note ?? stateWord[s.state]}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
