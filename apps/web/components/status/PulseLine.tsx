import { describePulse } from "@/lib/format";
import type { PulsePoint } from "@/lib/types";
import { EcgTrace, type TracePoint } from "@/components/status/EcgTrace";

/**
 * Board sparkline: always 96 x 24 px with 12 slots of 8 px, newest check on the right, 1.5 px
 * stroke. Slots without a check show only a short faint mark near the bottom, with no line, so a
 * paper with two checks reads as "two of twelve", not as a smaller drawing.
 *
 * At this size the strokes stay apart by height and weight: a flat check is a short tick (5 px)
 * across the line, a beat is a taller verdigris zigzag with a gap before the next slot, and a
 * check that did not finish is a break in the line with curled ends.
 */

const SLOTS = 12;
const SLOT_W = 8;
const WIDTH = SLOTS * SLOT_W;
const HEIGHT = 24;
const BASE = 15;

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

  const text =
    describePulse(last) +
    (last.length > 0 ? ` Showing ${last.length} of ${SLOTS} places.` : "") +
    (running ? " A check is running now." : "");

  // Empty slots: one short mark below the line's level per unused slot, and no baseline, so an
  // empty slot can never read as the dashed "Code or data unavailable" glyph.
  const emptyMarks: string[] = [];
  for (let i = 0; i < offset; i += 1) {
    const x = i * SLOT_W + SLOT_W / 2;
    emptyMarks.push(`M${x} ${HEIGHT - 4}V${HEIGHT - 1}`);
  }
  const underlay = <path d={emptyMarks.join("")} className="grid-mark" opacity={0.6} />;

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
        {underlay}
      </svg>
    );
  }

  return (
    <EcgTrace
      points={trace}
      width={WIDTH}
      height={HEIGHT}
      baseline={BASE}
      beatWidth={SLOT_W - 1}
      amp={14}
      liftWidth={SLOT_W - 2}
      tickHalf={2.5}
      endX={running ? WIDTH : trace[trace.length - 1].x + SLOT_W / 2}
      live={running}
      fixedSize
      underlay={underlay}
      label={text}
      className={className}
      style={{ "--trace-w": 1.5, "--trace-tick-w": 1.2 } as React.CSSProperties}
    />
  );
}
