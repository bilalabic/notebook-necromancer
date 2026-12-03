import type { CheckOutcome } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * The pen line shared by the board sparkline (PulseLine) and the full pulse history
 * (PulseHistory). It draws three strokes of its own, none of them a label glyph:
 *
 * - beat: the notebook ran. A verdigris beat on the line.
 * - flat: the notebook did not run. The pen keeps writing and puts one tick across the line
 *   for each check.
 * - lift: the check did not finish. The line stops, curls up, and resumes after a gap.
 *
 * The newest beat draws in once (CSS `trace-beat-new`). While a check runs, the stretch since
 * the last check is a live track with one pulse travelling along it; under reduced motion that
 * pulse is a static marked segment.
 *
 * Server component: animation is CSS only.
 */

export interface TracePoint {
  /** Horizontal position in the svg's own units. */
  x: number;
  outcome: CheckOutcome;
}

export interface EcgTraceProps {
  points: TracePoint[];
  width: number;
  height: number;
  baseline: number;
  /** Width of one beat, in svg units. */
  beatWidth: number;
  /** Height of the beat's tallest spike above the baseline. */
  amp: number;
  /** Width of the lifted-pen break. */
  liftWidth: number;
  /** Half the height of a check tick. */
  tickHalf: number;
  /** Where the pen line ends. Defaults to the last point. */
  endX?: number;
  /** When set, the stretch after the last check is drawn as a live track (a check is running). */
  live?: boolean;
  /** Draw the newest beat in, once. Only when the newest point is a beat and nothing is running. */
  animateNewest?: boolean;
  /** Draws the hatch behind a lifted-pen break, with this pattern id. */
  hatchId?: string;
  /** Drawn behind the pen line (grid). */
  underlay?: React.ReactNode;
  /** Drawn in front of the pen line (pen marker). */
  overlay?: React.ReactNode;
  /** Text alternative. The svg is `role="img"` unless it is `decorative`. */
  label?: string;
  /** Hidden from assistive technology: the same information is in text next to it. */
  decorative?: boolean;
  /** Where the pen starts. Defaults to the first check. */
  startX?: number;
  className?: string;
  /** Fixed pixel size for small traces. Leave unset for a fluid svg. */
  fixedSize?: boolean;
  style?: React.CSSProperties;
}

const f = (n: number): string => String(Math.round(n * 100) / 100);

/** One beat centred on x. Base width 85 units, spike 90 units; scaled to the given size. */
export function beatPath(x: number, base: number, width: number, amp: number): string {
  const kx = width / 85;
  const ky = amp / 90;
  const x0 = x - width / 2;
  return [
    `M${f(x0)} ${f(base)}`,
    `h${f(6 * kx)}`,
    `c${f(3 * kx)} ${f(-10 * ky)} ${f(12 * kx)} ${f(-10 * ky)} ${f(15 * kx)} 0`,
    `h${f(5 * kx)}`,
    `l${f(5 * kx)} ${f(7 * ky)}`,
    `l${f(9 * kx)} ${f(-90 * ky)}`,
    `l${f(9 * kx)} ${f(115 * ky)}`,
    `l${f(6 * kx)} ${f(-32 * ky)}`,
    `h${f(6 * kx)}`,
    `c${f(4 * kx)} ${f(-16 * ky)} ${f(14 * kx)} ${f(-16 * ky)} ${f(18 * kx)} 0`,
    `h${f(6 * kx)}`,
  ].join("");
}

export function EcgTrace({
  points,
  width,
  height,
  baseline,
  beatWidth,
  amp,
  liftWidth,
  tickHalf,
  endX,
  live = false,
  animateNewest = false,
  hatchId,
  underlay,
  overlay,
  label,
  decorative = false,
  startX,
  className,
  fixedSize = false,
  style,
}: EcgTraceProps) {
  const sorted = [...points].sort((a, b) => a.x - b.x);
  const lineEnd = endX ?? (sorted.length > 0 ? sorted[sorted.length - 1].x : 0);

  // Walk the checks left to right and collect what the pen draws.
  const baselineParts: string[] = [];
  const tickParts: string[] = [];
  const beats: { d: string; newest: boolean }[] = [];
  const lifts: { hook: string; x1: number; x2: number }[] = [];

  let pen = 0;
  if (sorted.length > 0) {
    const first = sorted[0];
    const half =
      first.outcome === "beat" ? beatWidth / 2 : first.outcome === "lift" ? liftWidth / 2 : 0;
    pen = first.x - half;
  }
  if (startX !== undefined) pen = startX;

  const segment = (from: number, to: number) => {
    if (to - from > 0.4) baselineParts.push(`M${f(from)} ${f(baseline)}H${f(to)}`);
  };

  sorted.forEach((p, i) => {
    if (p.outcome === "flat") {
      tickParts.push(`M${f(p.x)} ${f(baseline - tickHalf)}V${f(baseline + tickHalf)}`);
    } else if (p.outcome === "beat") {
      segment(pen, p.x - beatWidth / 2);
      pen = p.x + beatWidth / 2;
      beats.push({
        d: beatPath(p.x, baseline, beatWidth, amp),
        newest: i === sorted.length - 1,
      });
    } else {
      const x1 = p.x - liftWidth / 2;
      const x2 = p.x + liftWidth / 2;
      const hk = liftWidth / 5;
      segment(pen, x1);
      pen = x2;
      lifts.push({
        hook: [
          `M${f(x1)} ${f(baseline)}q${f(hk)} 0 ${f(hk)} ${f(-hk * 2)}`,
          `M${f(x2 - hk)} ${f(baseline - hk * 2)}q0 ${f(hk * 2)} ${f(hk)} ${f(hk * 2)}`,
        ].join(""),
        x1,
        x2,
      });
    }
  });

  const liveFrom = pen;
  if (!live) segment(pen, lineEnd);

  const liveD = `M${f(liveFrom)} ${f(baseline)}H${f(Math.max(lineEnd, liveFrom + 1))}`;

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      width={fixedSize ? width : undefined}
      height={fixedSize ? height : undefined}
      role={decorative ? undefined : "img"}
      aria-label={decorative ? undefined : label}
      aria-hidden={decorative ? true : undefined}
      focusable="false"
      className={cn(!fixedSize && "block h-auto w-full", className)}
      style={style}
    >
      {underlay}
      {hatchId
        ? lifts.map((l) => (
            <rect
              key={`h${l.x1}`}
              x={l.x1}
              y={baseline - 28}
              width={l.x2 - l.x1}
              height={56}
              fill={`url(#${hatchId})`}
              opacity={0.7}
            />
          ))
        : null}
      <path className="trace-line" d={baselineParts.join("")} />
      <path className="trace-tick" d={tickParts.join("")} />
      {lifts.map((l) => (
        <path key={`l${l.x1}`} className="trace-lift" d={l.hook} />
      ))}
      {beats.map((b) => (
        <path
          key={b.d}
          className={cn("trace-beat", b.newest && animateNewest && !live && "trace-beat-new")}
          d={b.d}
          pathLength={b.newest && animateNewest && !live ? 100 : undefined}
        />
      ))}
      {live ? (
        <g>
          <path className="trace-live-track" d={liveD} />
          <path className="trace-live-pulse" d={liveD} pathLength={100} />
        </g>
      ) : null}
      {overlay}
    </svg>
  );
}
