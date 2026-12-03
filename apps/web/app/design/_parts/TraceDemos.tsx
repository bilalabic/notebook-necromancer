import Link from "next/link";
import { EcgTrace, type TracePoint } from "@/components/status/EcgTrace";
import { TraceSample } from "@/components/status/PulseHistory";
import { LabelGlyph } from "@/components/status/StatusBadge";
import { Button } from "@/components/ui/button";
import { LABELS, LABEL_ORDER } from "@/lib/labels";
import { Specimen } from "@/app/design/_parts/Section";

/**
 * The pen line on its own, in each motion mode. The trace is a server component and its
 * animation is CSS only, so these demos need no client code. "Replay" is a link that changes
 * the `beat` search parameter; the draw-in remounts because its key changes.
 */

const WIDTH = 360;
const HEIGHT = 76;
const BASE = 48;

const POINTS: TracePoint[] = [
  { x: 28, outcome: "flat" },
  { x: 62, outcome: "flat" },
  { x: 96, outcome: "flat" },
  { x: 142, outcome: "lift" },
  { x: 202, outcome: "beat" },
  { x: 262, outcome: "beat" },
];

const STYLE = { "--trace-w": 2, "--trace-tick-w": 1.4 } as React.CSSProperties;

/** Forces the reduced-motion look without the system setting: beat drawn, pulse static. */
const REDUCED =
  "[&_.trace-beat-new]:animate-none [&_.trace-beat-new]:[stroke-dasharray:none] [&_.trace-live-pulse]:animate-none [&_.trace-live-pulse]:[stroke-dashoffset:-40]";

function Trace({
  label,
  live = false,
  animateNewest = false,
}: {
  label: string;
  live?: boolean;
  animateNewest?: boolean;
}) {
  return (
    <EcgTrace
      points={POINTS}
      width={WIDTH}
      height={HEIGHT}
      baseline={BASE}
      beatWidth={40}
      amp={36}
      liftWidth={26}
      tickHalf={8}
      endX={live ? 346 : 296}
      live={live}
      animateNewest={animateNewest}
      label={label}
      style={STYLE}
      className="rounded-sm bg-well"
    />
  );
}

function Frame({ caption, children }: { caption: string; children: React.ReactNode }) {
  return (
    <figure className="m-0 grid content-start gap-2">
      {children}
      <figcaption className="text-sm text-ink-soft">{caption}</figcaption>
    </figure>
  );
}

const STROKES: { kind: "flat" | "beat" | "lift" | "pen" | "live"; name: string; meaning: string }[] = [
  { kind: "flat", name: "Flat with ticks", meaning: "The notebook did not run. One tick for each check." },
  { kind: "beat", name: "Beat", meaning: "The notebook ran." },
  { kind: "lift", name: "Lifted pen", meaning: "The check did not finish. The line stops and resumes after a gap." },
  { kind: "pen", name: "Pen marker", meaning: "Today, on the full history." },
  { kind: "live", name: "Moving pulse", meaning: "A check is running. It moves only while one runs." },
];

export function StrokeVocabulary() {
  return (
    <div className="grid gap-8">
      <Specimen
        title="History strokes"
        note="The pulse history draws its own strokes. None of them is one of the five label glyphs below."
      >
        <ul className="grid gap-x-8 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
          {STROKES.map((s) => (
            <li key={s.kind} className="flex items-start gap-3 border-t border-rule pt-3">
              <TraceSample kind={s.kind} className="mt-0.5 shrink-0" />
              <span>
                <span className="block font-medium">{s.name}</span>
                <span className="block text-sm text-ink-soft">{s.meaning}</span>
              </span>
            </li>
          ))}
        </ul>
      </Specimen>

      <Specimen
        title="Label glyphs"
        note="Used only beside the five public labels. The history does not reuse them: a flat stretch is a line with ticks, not the label's flat or dashed glyph."
      >
        <ul className="grid gap-x-8 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
          {LABEL_ORDER.map((key) => (
            <li key={key} className="flex items-start gap-3 border-t border-rule pt-3">
              <LabelGlyph glyph={LABELS[key].glyph} className={LABELS[key].glyphClass} />
              <span>
                <span className="block font-medium">{LABELS[key].text}</span>
                <span className="block text-sm text-ink-soft">{LABELS[key].meaning}</span>
              </span>
            </li>
          ))}
        </ul>
      </Specimen>
    </div>
  );
}

export function TraceModes({ beatKey }: { beatKey: number }) {
  return (
    <div className="grid gap-8">
      <div className="grid gap-x-8 gap-y-8 md:grid-cols-2">
        <Frame caption="Still. Every stroke is drawn and nothing moves.">
          <Trace label="Pen line, still: three flat checks, one lifted pen, two beats." />
        </Frame>

        <Frame caption="Beat draw-in. The newest beat draws in once, 1200 ms after a 300 ms delay, and never loops.">
          <div key={`draw-${beatKey}`}>
            <Trace
              label="Pen line with the newest beat drawing in."
              animateNewest
            />
          </div>
          <Button asChild variant="outline" size="sm" className="justify-self-start">
            <Link href={`/design?beat=${beatKey + 1}#traces`} scroll={false}>
              Replay the draw-in
            </Link>
          </Button>
        </Frame>

        <Frame caption="Running. A pulse travels along the stretch after the last check, 2400 ms a pass, only while a check runs.">
          <Trace label="Pen line while a check is running: a pulse moves after the last check." live />
        </Frame>

        <Frame caption="Reduced motion: the beat is drawn and the pulse becomes a static marked segment. The text beside it stays the same.">
          <div className={`grid gap-3 ${REDUCED}`}>
            <Trace label="Reduced motion, beat drawn: the newest beat is shown complete." animateNewest />
            <Trace label="Reduced motion, running: the pulse is a static marked segment." live />
          </div>
        </Frame>
      </div>
    </div>
  );
}
