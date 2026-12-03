---
inclusion: fileMatch
fileMatchPattern: "apps/web/**"
---

# Design rules for apps/web

The full reference is `DESIGN.md` at the repo root; `/design` in the app shows every component and state. Read `DESIGN.md` before building or changing a screen. This sheet lists the rules that must not be broken.

## Direction and tokens

- Direction: "Archive after hours". Walnut ground, parchment ink, a gold die-cut specimen tag, a verdigris beat. Dark by default (web-panel R19.1).
- Colours only through the tokens in `app/globals.css` (`ground`, `surface`, `raised`, `well`, `ink`, `ink-soft`, `rule`, `rule-strong`, `verdigris`, `gold`, `gold-ink`, `gold-ink-soft`, `rose`) and the shadcn variables mapped onto them. Never a raw hex in a component; a new token goes into `DESIGN.md` and `globals.css` first.
- Gold is for the specimen tag only. Verdigris is for the beat, tested work and the focus ring only.
- Fonts: Literata for titles, text, labels and controls; Spline Sans Mono for identifiers, paths, code and diffs only, never for labels. Sentence case, untracked.
- Radius 3px. Borders and surface steps, not shadows (shadows only on floating layers).

## Status and wording

- The five public labels come from data and are shown verbatim: "Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable", "Not checked yet". `lib/labels.ts` maps a label to its glyph and colour; it never decides a label.
- Status is shape plus text, never colour alone. The history (`PulseHistory`, `PulseLine`) has its own strokes (tick per flat check, lifted pen, beat) and never reuses a label glyph.
- "Link dead" and "Could not be checked" stay in separate groups. "Last check failed on <date>" is a neutral note beside an unchanged label. Claim verdicts are lowercase.
- Never call a paper dead, wrong, broken or failed. Dates are ISO; only the badge uses "Mon d, yyyy".
- Illustrative or sample data always carries `IllustrativeNote`. Never show a paper's result numbers. Never invent an identifier, a person or a metric; counters are counted from data.

## Specimen record

- Accession numbers come only from `accessionNumber` in `lib/format.ts` (publication date plus DOI suffix). Before a target is resolved the slot says so in the body face.
- One word per field everywhere (`SPECIMEN_TERMS`): Published, Venue, Repository, Notebook, Condition.
- No decoration in place of data: no drop caps, ornaments, italic accent words, small caps, tracked capitals, eyebrows, middle-dot meta strings, decorative dots, or "→" glued to links.

## Motion

- Durations and easings only from `lib/motion.ts` and the `--dur-*` / `--ease-*` tokens. Only `transform` and `opacity` animate (colour on hover); never `transition: all`.
- One moment per screen: the newest beat draws in once. The live pulse runs only while a check is running. Tickers animate only when a value changes after mount.
- Under `prefers-reduced-motion: reduce` nothing moves and the same information stays visible.

## Build

- Reuse the components in `components/` (`DESIGN.md` §9) before writing new ones; shadcn/ui and Tailwind CSS 4 only; lucide icons.
- Server Components by default; client components only for interactivity. Components take data as props and never fetch. Never import from `services/`, `packages/` or `scripts/`.
- Text grids use `minmax(0, 1fr)` and `min-w-0`; tables, code and diffs scroll in their own box; every screen fits at 320, 390 and 1440 px.
- Keep `partialPrefetching: false` in `next.config.ts` so unknown ids return a real 404.

## Accessibility

- WCAG AA contrast; one `h1` per page; real headings; `th scope`; a visible label on every control; `:focus-visible` appears instantly; traces have `role="img"` and a text alternative; reflow at 320 px.
