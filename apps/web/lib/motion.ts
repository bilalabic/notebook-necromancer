/**
 * Motion tokens. The same values live in `app/globals.css` as `--dur-*` and `--ease-*` for CSS;
 * keep both in step. Durations here are seconds (the unit `motion/react` takes).
 *
 * Spec
 * - Only `transform` and `opacity` move. Colour changes on hover and press are allowed.
 *   Never `transition: all`, never animate width, height, top or left.
 * - press       90 ms   buttons and toggles sink 1px on `:active`.
 * - hover       150 ms  colour and border change on hover. Focus has no transition: the focus
 *                       outline appears instantly (`:focus-visible`).
 * - list        260 ms  rows entering, leaving or reordering when a board filter changes.
 *                       Stagger 25 ms per row, at most 8 rows; the rest enter together.
 * - page        320 ms  a page fades in and rises 6 px (`app/template.tsx`, CSS animation).
 * - ticker      900 ms  a number counting up to its value, ease-out.
 * - beat        1200 ms the newest beat draws in once on the pulse line, after 300 ms.
 *                       It runs once per page load and never loops.
 * - live        2400 ms one pass of the pulse along the live segment. It loops only while a
 *                       check is running.
 *
 * Reduced motion (`prefers-reduced-motion: reduce`): nothing moves. Tickers show the final
 * number, the beat is drawn, the live pulse becomes a static marked segment with the same text,
 * pages and lists appear without movement. `MotionConfig reducedMotion="user"` covers
 * `motion/react`; the CSS media query in `globals.css` covers the rest.
 */

export const duration = {
  press: 0.09,
  hover: 0.15,
  list: 0.26,
  page: 0.32,
  ticker: 0.9,
  beat: 1.2,
  live: 2.4,
} as const;

/** Exponential ease-out from an already visible state. */
export const easeOut = [0.22, 0.7, 0.2, 1] as const;
export const easeInOut = [0.65, 0, 0.35, 1] as const;

/** Delay before the newest beat draws in, in seconds. */
export const beatDelay = 0.3;

/** Seconds between rows when a list enters. */
export const listStagger = 0.025;
export const listStaggerMax = 8;

/** Transition for a row that enters, leaves or moves inside a filtered list. */
export const listTransition = {
  duration: duration.list,
  ease: easeOut,
} as const;

/** Variants for a list row. `y` is in pixels. */
export const rowVariants = {
  hidden: { opacity: 0, y: 6 },
  shown: { opacity: 1, y: 0 },
  exit: { opacity: 0, y: -4 },
} as const;

export function rowDelay(index: number): number {
  return Math.min(index, listStaggerMax) * listStagger;
}

export const tickerTransition = {
  duration: duration.ticker,
  ease: easeOut,
} as const;
