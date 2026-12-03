import { useId } from "react";
import { dayStart, monthLabel, monthStart, outcomeText, plural } from "@/lib/format";
import type { CheckOutcome, PulseCheck, RunningCheck } from "@/lib/types";
import { cn } from "@/lib/utils";
import { EcgTrace, type TracePoint } from "@/components/status/EcgTrace";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

/**
 * The full pulse history: a pen line on graph paper with a real time axis in months.
 *
 * Strokes (its own vocabulary, not the five label glyphs):
 * - a line with one tick per check: the notebook did not run
 * - a verdigris beat: the notebook ran
 * - a lifted-pen break over hatching: the check did not finish
 * - a pen marker at today; while a check runs, a live pulse follows the last check
 *
 * Margin notes sit in the page flow under the chart, one per stretch. A table below lists every
 * check with its date, so nothing depends on reading the drawing.
 */

const W = 1000;
const H = 200;
const BASE = 120;
const AMP = 90;

export interface PulseHistoryProps {
  checks: PulseCheck[];
  running?: RunningCheck | null;
  /** The date of "today" for the pen marker, `YYYY-MM-DD`. */
  asOf: string;
  /** One or two sentences under the heading. */
  summary: string;
  headingId?: string;
  className?: string;
}

interface Run {
  kind: CheckOutcome;
  first: PulseCheck;
  last: PulseCheck;
  count: number;
}

function toRuns(checks: PulseCheck[]): Run[] {
  const runs: Run[] = [];
  for (const c of checks) {
    const prev = runs[runs.length - 1];
    if (prev && prev.kind === c.outcome && c.outcome !== "lift") {
      prev.last = c;
      prev.count += 1;
    } else {
      runs.push({ kind: c.outcome, first: c, last: c, count: 1 });
    }
  }
  return runs;
}

const runTitle: Record<CheckOutcome, string> = {
  flat: "Flat",
  beat: "Beat",
  lift: "Pen lifts",
};

const sampleWord: Record<CheckOutcome, string> = {
  flat: "Flat",
  beat: "Beat",
  lift: "Pen lifted",
};

/** A small drawing of one stroke, for the legend and the table. Decorative: text sits beside it. */
export function TraceSample({
  kind,
  className,
}: {
  kind: CheckOutcome | "live" | "pen";
  className?: string;
}) {
  const style = { "--trace-w": 1.8, "--trace-tick-w": 1.4 } as React.CSSProperties;
  if (kind === "live") {
    return (
      <svg
        viewBox="0 0 48 22"
        width={48}
        height={22}
        aria-hidden="true"
        focusable="false"
        className={className}
        style={style}
      >
        <path className="trace-live-track" d="M0 12H48" />
        <path className="trace-live-pulse" d="M0 12H48" pathLength={100} />
      </svg>
    );
  }
  if (kind === "pen") {
    return (
      <svg
        viewBox="0 0 48 22"
        width={48}
        height={22}
        aria-hidden="true"
        focusable="false"
        className={className}
      >
        <path className="trace-pen" d="M24 4V22" />
        <path className="trace-pen-nib" d="M18 0H30L24 8Z" />
      </svg>
    );
  }
  const points: TracePoint[] =
    kind === "flat"
      ? [8, 20, 32, 44].map((x) => ({ x, outcome: "flat" as const }))
      : [{ x: 26, outcome: kind }];
  return (
    <EcgTrace
      points={points}
      width={48}
      height={22}
      baseline={12}
      beatWidth={24}
      amp={10}
      liftWidth={16}
      tickHalf={4.5}
      startX={0}
      endX={48}
      fixedSize
      decorative
      className={className}
      style={style}
    />
  );
}

/**
 * Month labels are spaced by rendered width. A label at index i shows when the rail's width
 * leaves at least MIN_PITCH px between shown labels: with `count` months and stride s, the pitch
 * is width * s / count. The rail is a size container, so the rule is a container query and holds
 * at any width from 320 px up, with no script.
 */
const STRIDES = [1, 2, 3, 4, 6, 12];
const MIN_PITCH = 56;

function shownAtStrides(i: number): string {
  return STRIDES.filter((s) => i % s === 0).join(" ");
}

function monthRailCss(cls: string, count: number): string {
  const px = (n: number): string => `${n.toFixed(2)}px`;
  return STRIDES.map((s, k) => {
    const lo = (MIN_PITCH * count) / s;
    const hi = k === 0 ? null : (MIN_PITCH * count) / STRIDES[k - 1] - 0.02;
    const parts: string[] = [];
    if (k < STRIDES.length - 1) parts.push(`(min-width: ${px(lo)})`);
    if (hi !== null) parts.push(`(max-width: ${px(hi)})`);
    return `@container ${parts.join(" and ")} { .${cls} li[data-s~="${s}"] { display: block; } }`;
  }).join("\n");
}

function describeHistory(checks: PulseCheck[], from: string, to: string): string {
  const lines = checks.map(
    (c) => `Check ${c.n}, ${c.date}: ${outcomeText(c.outcome)}.`,
  );
  return `Pulse history from ${from} to ${to}. ${plural(checks.length, "check")}. ${lines.join(" ")}`;
}

export function PulseHistory({
  checks,
  running = null,
  asOf,
  summary,
  headingId = "pulse-history-title",
  className,
}: PulseHistoryProps) {
  const rawId = useId();
  const uid = `ph${rawId.replace(/[^a-zA-Z0-9]/g, "")}`;

  const sorted = [...checks].sort((a, b) => dayStart(a.date) - dayStart(b.date));
  const asOfMs = dayStart(asOf);
  const heading = (
    <div className="mb-4 flex flex-wrap items-baseline gap-x-8 gap-y-1">
      <h2 id={headingId} className="text-xl">
        Pulse history
      </h2>
      <p className="max-w-[54ch] text-ink-soft">{summary}</p>
    </div>
  );

  if (sorted.length === 0 && !running) {
    return (
      <section aria-labelledby={headingId} className={className}>
        {heading}
        <p className="rounded-md border border-rule bg-surface px-5 py-6 text-ink-soft">
          No check has finished for this paper yet. The line appears with the first check.
        </p>
      </section>
    );
  }

  const times = sorted.map((c) => dayStart(c.date));
  const runningMs = running ? dayStart(running.startedAt) : 0;
  const firstMs = times.length > 0 ? times[0] : asOfMs;
  const t0 = monthStart(Math.min(firstMs, asOfMs));
  const t1 = monthStart(Math.max(asOfMs, runningMs, ...times), 1);
  const span = t1 - t0;
  const xOf = (ms: number): number => ((ms - t0) / span) * W;

  const xs = times.map(xOf);
  let minGap = Infinity;
  for (let i = 1; i < xs.length; i += 1) minGap = Math.min(minGap, xs[i] - xs[i - 1]);
  const beatWidth = Math.max(16, Math.min(64, minGap * 0.7));
  const liftWidth = Math.min(40, beatWidth);

  const points: TracePoint[] = sorted.map((c, i) => ({ x: xs[i], outcome: c.outcome }));
  const penX = Math.min(W - 2, xOf(asOfMs));
  const lastPoint = points.length > 0 ? points[points.length - 1] : null;
  const afterLast = lastPoint
    ? lastPoint.x +
      (lastPoint.outcome === "beat" ? beatWidth / 2 : lastPoint.outcome === "lift" ? liftWidth / 2 : 0)
    : 0;
  const endX = running ? Math.min(W - 2, Math.max(penX, afterLast + 70)) : penX;
  const newestIsBeat = lastPoint?.outcome === "beat";

  // Month rail.
  // Every label is a short month name; the year is said once in the caption under the chart.
  const months: { ms: number; pct: number; label: string }[] = [];
  for (let m = t0; m < t1; ) {
    months.push({ ms: m, pct: (xOf(m) / W) * 100, label: monthLabel(m, false) });
    m = monthStart(m, 1);
  }
  const firstYear = new Date(t0).getUTCFullYear();
  const lastYear = new Date(t1 - 1).getUTCFullYear();
  const yearText = firstYear === lastYear ? `${firstYear}` : `${firstYear} and ${lastYear}`;
  const railCss = monthRailCss(`${uid}rail`, months.length);
  const weekW = (7 * 86_400_000 * W) / span;
  const hatchId = `${uid}hatch`;

  const showNumerals = minGap === Infinity || (minGap / W) * 100 >= 6;

  const runs = toRuns(sorted);
  const fromText = sorted.length > 0 ? sorted[0].date : asOf;

  const underlay = (
    <>
      <defs>
        <pattern id={`${uid}v`} width={weekW} height={H} patternUnits="userSpaceOnUse">
          <path className="grid-minor" d={`M0.5 0V${H}`} />
        </pattern>
        <pattern id={`${uid}h`} width={W} height={20} patternUnits="userSpaceOnUse">
          <path className="grid-minor" d={`M0 0.5H${W}`} />
        </pattern>
        <pattern
          id={hatchId}
          width={8}
          height={8}
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(45)"
        >
          <path className="trace-hatch" d="M0 0V8" />
        </pattern>
      </defs>
      <rect width={W} height={H} className="fill-well" />
      <rect width={W} height={H} fill={`url(#${uid}v)`} />
      <rect width={W} height={H} fill={`url(#${uid}h)`} />
      <path className="grid-zero" d={`M0 ${BASE}H${W}`} />
      <path
        className="grid-month"
        d={months.map((m) => `M${(xOf(m.ms) + 0.5).toFixed(1)} 0V${H}`).join("")}
      />
      <path
        className="grid-mark"
        d={points.map((p) => `M${p.x.toFixed(1)} ${H - 14}V${H}`).join("")}
      />
    </>
  );

  const overlay = (
    <g>
      <path className="trace-pen" d={`M${endX.toFixed(1)} 0V${H}`} />
      <path
        className="trace-pen-nib"
        d={`M${(endX - 8).toFixed(1)} 0H${(endX + 8).toFixed(1)}L${endX.toFixed(1)} 13Z`}
      />
    </g>
  );

  return (
    <section aria-labelledby={headingId} className={className}>
      {heading}

      <div className="min-w-0 rounded-md border border-rule bg-surface px-4 [--scroll-cover:var(--surface)] sm:px-5">
        {running ? (
          <p
            role="status"
            className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-rule py-3 text-sm"
          >
            <TraceSample kind="live" className="shrink-0" />
            <span>
              Check {running.n} is running: {running.stageLabel.toLowerCase()}. The label and the
              report stay as they are until this check ends.
            </span>
          </p>
        ) : null}

        <style dangerouslySetInnerHTML={{ __html: railCss }} />
        <div className="mt-2" style={{ containerType: "inline-size" }}>
          <ol className={cn(`${uid}rail`, "relative h-7 overflow-x-clip text-sm text-ink-soft")} aria-hidden="true">
            {months.map((m, i) => (
              <li
                key={m.ms}
                data-s={shownAtStrides(i)}
                className="absolute top-0 hidden pt-1 pl-1.5 whitespace-nowrap"
                style={{ left: `${m.pct}%` }}
              >
                {m.label}
              </li>
            ))}
          </ol>
        </div>

        <EcgTrace
          points={points}
          width={W}
          height={H}
          baseline={BASE}
          beatWidth={beatWidth}
          amp={AMP}
          liftWidth={liftWidth}
          tickHalf={10}
          endX={endX}
          live={running !== null}
          animateNewest={newestIsBeat}
          hatchId={hatchId}
          underlay={underlay}
          overlay={overlay}
          label={describeHistory(sorted, fromText, asOf)}
          className="history-svg"
        />

        <ol className="relative h-7 text-sm text-ink" aria-hidden="true">
          {showNumerals
            ? sorted.map((c, i) => (
                <li
                  key={c.id}
                  className="absolute top-0 pt-1 -translate-x-1/2 tabular-nums"
                  style={{ left: `${(xs[i] / W) * 100}%` }}
                >
                  {c.n}
                </li>
              ))
            : null}
        </ol>
        <p className="pb-3 text-sm text-ink-soft">
          Months of {yearText}.{showNumerals ? " Numbers under the line are check numbers." : ""}
        </p>

        {runs.length > 0 ? (
          <ul
            className="mt-2 grid gap-x-8 gap-y-4 border-t border-rule py-4 sm:grid-cols-2 lg:grid-cols-3"
            aria-label="Notes on each stretch of the line"
          >
            {runs.map((r) => (
              <li key={r.first.id} className="border-t border-rule-strong pt-2">
                <p className="text-sm font-medium text-ink">
                  {runTitle[r.kind]}, {r.first.date}
                  {r.count > 1 ? ` to ${r.last.date}` : ""}
                  {r.count > 1 ? ` (${plural(r.count, "check")})` : ""}
                </p>
                <p className="mt-0.5 text-sm text-ink-soft">{r.first.note}</p>
              </li>
            ))}
          </ul>
        ) : null}

        <ul
          className="flex flex-wrap gap-x-7 gap-y-3 border-t border-rule py-4 text-sm text-ink-soft"
          aria-label="How to read the line"
        >
          <li className="flex items-center gap-2">
            <TraceSample kind="flat" />
            Flat, a tick for each check: the notebook did not run
          </li>
          <li className="flex items-center gap-2">
            <TraceSample kind="beat" />
            A beat: the notebook ran
          </li>
          <li className="flex items-center gap-2">
            <TraceSample kind="lift" />
            Pen lifted: the check did not finish
          </li>
          <li className="flex items-center gap-2">
            <TraceSample kind="pen" />
            Pen: today, {asOf}
          </li>
          {running ? (
            <li className="flex items-center gap-2">
              <TraceSample kind="live" />
              Moving pulse: a check is running
            </li>
          ) : null}
        </ul>

        <div className="border-t border-rule py-4">
          <Table>
            <caption className="sr-only">Every check, oldest first</caption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Check</TableHead>
                <TableHead scope="col">Line</TableHead>
                <TableHead scope="col">What happened</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sorted.map((c) => (
                <TableRow key={c.id} aria-current={c.id === sorted[sorted.length - 1].id && !running ? "true" : undefined}>
                  <TableHead scope="row" className="h-auto py-3 align-top font-medium whitespace-nowrap text-ink">
                    Check {c.n}
                    <time dateTime={c.date} className="block font-normal text-ink-soft">
                      {c.date}
                    </time>
                  </TableHead>
                  <TableCell className="w-px whitespace-nowrap">
                    <TraceSample kind={c.outcome} className="block" />
                    <span className="mt-0.5 block text-xs text-ink-soft">{sampleWord[c.outcome]}</span>
                  </TableCell>
                  <TableCell className={cn("text-sm", c.fixed && "text-ink")}>{c.note}</TableCell>
                </TableRow>
              ))}
              {running ? (
                <TableRow aria-current="true">
                  <TableHead scope="row" className="h-auto py-3 align-top font-medium whitespace-nowrap text-ink">
                    Check {running.n}
                    <time dateTime={running.startedAt} className="block font-normal text-ink-soft">
                      {running.startedAt.slice(0, 10)}
                    </time>
                  </TableHead>
                  <TableCell className="w-px whitespace-nowrap">
                    <TraceSample kind="live" className="block" />
                    <span className="mt-0.5 block text-xs text-ink-soft">Running</span>
                  </TableCell>
                  <TableCell className="text-sm text-ink">
                    Running: {running.stageLabel.toLowerCase()}.
                  </TableCell>
                </TableRow>
              ) : null}
            </TableBody>
          </Table>
        </div>
      </div>
    </section>
  );
}
