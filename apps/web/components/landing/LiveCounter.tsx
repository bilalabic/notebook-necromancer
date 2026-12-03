"use client";

import { animate, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { duration, easeOut } from "@/lib/motion";
import { cn } from "@/lib/utils";

/**
 * A counter. It renders one `dt` and one `dd`, so place it inside a `<dl>`. The number sits
 * above the label on screen while the label comes first in the reading order.
 *
 * The server renders the final number and the first paint shows it: nothing counts on load.
 * When `value` changes after mount (for example when a filter changes the count), the number
 * counts from the old value to the new one (ticker token, 900 ms, ease-out). Under
 * `prefers-reduced-motion: reduce` the number is swapped and nothing counts.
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
  /** The number currently drawn by the ticker. */
  const drawn = useRef(value);

  useEffect(() => {
    if (reduce || drawn.current === value) return;
    const controls = animate(drawn.current, value, {
      duration: duration.ticker,
      ease: EASE,
      onUpdate: (latest) => {
        const rounded = Math.round(latest);
        drawn.current = rounded;
        setDisplay(rounded);
      },
      onComplete: () => {
        drawn.current = value;
        setDisplay(value);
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
