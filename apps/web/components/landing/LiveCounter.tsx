"use client";

import { animate, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { duration, easeOut } from "@/lib/motion";
import { cn } from "@/lib/utils";

/**
 * A counter that counts up to its value (ticker token, 900 ms, ease-out). It renders one
 * `dt` and one `dd`, so place it inside a `<dl>`. The number sits above the label on screen
 * while the label comes first in the reading order.
 *
 * The server renders the final number, so the page reads correctly without scripting. Under
 * `prefers-reduced-motion: reduce` the final number is shown and nothing counts.
 */

const EASE: [number, number, number, number] = [easeOut[0], easeOut[1], easeOut[2], easeOut[3]];
const numberFormat = new Intl.NumberFormat("en-GB");

export interface LiveCounterProps {
  value: number;
  label: string;
  className?: string;
}

export function LiveCounter({ value, label, className }: LiveCounterProps) {
  const reduce = useReducedMotion();
  const [display, setDisplay] = useState(value);
  /** The last number drawn by the ticker; null until it has run once. */
  const last = useRef<number | null>(null);

  useEffect(() => {
    if (reduce) return;
    const controls = animate(last.current ?? 0, value, {
      duration: duration.ticker,
      ease: EASE,
      onUpdate: (latest) => {
        const rounded = Math.round(latest);
        last.current = rounded;
        setDisplay(rounded);
      },
    });
    return () => controls.stop();
  }, [value, reduce]);

  const shown = reduce ? value : display;

  return (
    <div className={cn("flex flex-col-reverse justify-end gap-1", className)}>
      <dt className="text-sm text-ink-soft">{label}</dt>
      <dd className="m-0 font-mono text-xl font-medium text-ink tabular-nums">
        {numberFormat.format(shown)}
      </dd>
    </div>
  );
}
