import { describePulse } from "@/lib/format";
import type { PulsePoint } from "@/lib/types";
import { EcgTrace, type TracePoint } from "@/components/status/EcgTrace";

/**
 * Board sparkline: 96 x 24 px, the last 12 checks, 8 px per check, 1.5 px stroke.
 * Newest check on the right. Fewer than 12 checks leave the left side empty. With no checks the
 * paper has an empty chart line, nothing else.
 */

const SLOTS = 12;
const SLOT_W = 8;
const WIDTH = SLOTS * SLOT_W;
const HEIGHT = 24;
const BASE = 14;

export interface PulseLineProps {
  points: PulsePoint[];
  /** True while a check is running: a live pulse follows the last check. */
  running?: boolean;
  className?: string;
}

export function PulseLine({ points, running = false, className }: PulseLineProps) {
  const last = points.slice(-SLOTS);
  const offset = SLOTS - last.length;
  const trace: TracePoint[] = last.map((p, i) => ({
    x: (offset + i) * SLOT_W + SLOT_W / 2,
    outcome: p.outcome,
  }));

  const text = describePulse(last) + (running ? " A check is running now." : "");

  if (last.length === 0) {
    return (
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        width={WIDTH}
        height={HEIGHT}
        role="img"
        aria-label={text}
        className={className}
      >
        <path d={`M0 ${BASE}H${WIDTH}`} className="grid-zero" />
      </svg>
    );
  }

  return (
    <EcgTrace
      points={trace}
      width={WIDTH}
      height={HEIGHT}
      baseline={BASE}
      beatWidth={SLOT_W}
      amp={12}
      liftWidth={SLOT_W}
      tickHalf={3.5}
      endX={running ? WIDTH : trace[trace.length - 1].x + SLOT_W / 2}
      live={running}
      fixedSize
      label={text}
      className={className}
      style={{ "--trace-w": 1.5, "--trace-tick-w": 1 } as React.CSSProperties}
    />
  );
}
