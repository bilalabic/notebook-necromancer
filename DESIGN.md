# DESIGN.md: Notebook Necromancer web panel

The design reference for `apps/web`, written from the built tokens and components (2026-12-03; live Supabase rollout 2026-12-04). The short rule sheet is `.kiro/steering/design.md`; this file wins on any detail. `/design` in the app shows every component and state live.

How it was reached: `docs/design/brief.md` (users, jobs, feeling, rules), three Phase 1 directions with an independent critique (`docs/design/phase1/`), the owner's pick, and three critique rounds on the built app (`docs/design/phase3/`). The first Google Stitch pass (near-black with an acid-green accent) was rejected as a generic look.

## 1. Direction: Archive after hours

A conservation lab in a museum archive at night. Each paper is a specimen brought back from storage: it gets a tag, an accession number and a condition. Its health is a pen line plotted on graph paper, which lay flat while the code did not run and beats again once a tested fix makes it run.

- **Calm:** one thing moves, and only when it means something.
- **Precise:** dates are ISO, identifiers are exact and aligned, every number is counted from data.
- **Trustworthy:** labels are the engine's words, verbatim; illustrative data says so.
- **Slightly uncanny:** from the subject (a watch kept over abandoned code, a flat line that starts to beat), never from costume.

The memorable element is the **die-cut gold specimen tag** with its accession number and specimen fields. Gold appears nowhere else. Verdigris is spent only on the beat, on tested work and on the focus ring.

Away from the generic warm-serif-editorial look: identity rests on archive objects that carry data (tag, accession number, specimen fields, register), not on mood. No drop caps, ornaments, italic accent words, small caps, tracked capitals, eyebrows, middle-dot meta strings, decorative dots or "→" glued to links.

## 2. Colour tokens

Defined in `app/globals.css` (`:root`, mapped to Tailwind with `@theme`). Dark is the default and only theme for now (web-panel R19.1). Contrast ratios are WCAG 2 values computed from the hexes.

| Token | Hex | Use | Contrast |
| --- | --- | --- | --- |
| `ground` | #1e1913 | Page background (walnut) | |
| `surface` | #28211a | Panels, report aside | |
| `raised` | #322a21 | Menus, popovers | |
| `well` | #16120d | Inputs, code and diff blocks, chart paper | |
| `ink` | #eee4cf | Primary text (parchment) | 13.8 on ground, 12.6 on surface, 14.8 on well |
| `ink-soft` | #b9ac93 | Secondary text, field names, placeholders | 7.8 on ground, 7.1 on surface, 6.3 on raised |
| `rule` | #4a4033 | Decorative rules and dividers | non-text |
| `rule-strong` | #85775f | Control edges | 4.0 on ground, 3.6 on surface, 3.2 on raised (3:1 for UI parts) |
| `verdigris` | #86cdb4 | The beat, tested fix, focus ring | 9.5 on ground |
| `gold` | #cfa85f | The specimen tag only | |
| `gold-ink` | #1d1708 | Every value on the tag, including the mono path and accession number | 8.0 on gold |
| `gold-ink-soft` | #2f2615 | Field names and notes on the tag | 6.7 on gold |
| `rose` | #e2a1a6 | Removed diff lines, invalid fields | 8.2 on ground |

shadcn variables map onto these (`--background` ground, `--foreground` ink, `--card` surface, `--popover` raised, `--primary` ink, `--muted` well, `--muted-foreground` ink-soft, `--border` rule, `--input` rule-strong, `--ring` verdigris, `--destructive` rose). Components never use a raw hex.

## 3. Status: five labels, five shapes

The label text comes from data (`paper_status.public_label`) and is shown verbatim; `lib/labels.ts` maps it to a glyph and a colour and never decides a label. Every label is shape plus text, never colour alone. Glyphs are 48 x 18 strokes.

| Public label | Glyph | Drawing | Glyph colour |
| --- | --- | --- | --- |
| Reproducible | `beat` | one heartbeat on a line | verdigris |
| Reproducible with a tested fix | `fix` | a double line, then a beat | verdigris |
| Code or data unavailable | `dash` | a dashed line | ink |
| Not automatically repairable | `flat` | a double flat line | ink |
| Not checked yet | `none` | a stub (⊥) | ink-soft |

- "Link dead" and "Could not be checked" are link states, always in separate groups with their own icons.
- "Last check failed on <date>" (`FailedCheckNote`) is a neutral ink-soft note beside an unchanged label.
- Claim verdicts are lowercase: replicated, partial, not replicated, could not be checked, not compared yet. Qualitative claims carry "LLM assessment, low confidence".
- A `data_missing` report shows none of the verdicts "replicated" or "partial" and none of the labels "Replicated on critical cells", "Fully replicated", "Reproducible" or "Reproducible with a tested fix" (web-panel R11.8).

## 4. Typography

Two families through `next/font/google`, self-hosted at build time.

- **Literata** (variable weight and optical size, `font-optical-sizing: auto`): titles, body, labels and controls. Sentence case, untracked.
- **Spline Sans Mono**: identifiers only (DOIs, accession numbers, paths, hosts, package names), code and diffs. Never for labels or captions.

| Tailwind size | rem / px | Line height | Use |
| --- | --- | --- | --- |
| `text-xs` | 0.8125 / 13 | 1.45 | Tag notes, captions, axis labels |
| `text-sm` | 0.875 / 14 | 1.5 | Field names, table cells, helper text |
| `text-base` | 1.0625 / 17 | 1.6 | Body (the root size, `--step-0`) |
| `text-lg` | 1.25 / 20 | 1.3 | Section titles |
| `text-xl` | 1.625 / 26 | 1.2 | Tag label, page titles on narrow screens |
| `text-2xl` | clamp 26.4 to 34.4 | 1.18 | Paper and page titles |

Body measure is at most 66ch (`--measure`). Dates and counts use tabular figures of Literata.

## 5. Layout, radius, depth

- Container `--container` 77.5rem, centred; gutter `clamp(1rem, 4vw, 3rem)`; side column `--side` 22rem (tag, report aside, intake slip).
- Grids that hold text use `minmax(0, 1fr)` tracks and `min-w-0`; tables, code and diffs scroll inside their own box; long identifiers break at `/`, `-`, `.` or `_` (`BreakableText`), never mid-word.
- Radius 3px everywhere except the tag's die cut. Depth comes from the surface steps and rules; shadows only on floating layers (`--pop-shadow`).
- Every screen fits at 320, 390 and 1440 px with no horizontal page scroll (measured with `overflow-x: clip` switched off).

## 6. Pulse motif

Two separate vocabularies, so the history never reuses a label glyph:

| Where | Strokes |
| --- | --- |
| Label glyphs (section 3) | beat, double line plus beat, dashed, double flat, stub |
| History (`PulseHistory`, `PulseLine`) | a single pen line with one tick per check where the notebook did not run; a lifted-pen break over hatching where a check did not finish; a beat where the notebook ran |

- **`EcgTrace`**: the animated SVG used by both. Flat stretches never move. The newest beat (a restarted beat after a tested repair) draws in once, 1200 ms after a 300 ms delay. A live pulse travels along a segment only while a check is running.
- **`PulseLine`** (board): fixed 96 x 24 px, 12 slots of 8 px, newest on the right. Empty slots carry faint marks with no baseline, so a short history reads as "few checks" and can never look like the dashed glyph. `role="img"` with a text alternative counting the slots used.
- **`PulseHistory`** (paper page): a real time axis in short month names with the year once in a caption, a weekly graph-paper grid, check numbers under the line, a "pen: today" marker, margin notes in the page flow that explain each stretch (flat = where it stops, pen lifts = did not finish, beats again = tested fix), a stroke legend, and a per-check table with date, stroke and what happened, so nothing depends on the drawing.

## 7. Specimen record

- **Accession number** (`accessionNumber` in `lib/format.ts`): `YYYY.MMDD-<DOI suffix>` from the publication date and the DOI, for example `2021.0412-s42256-021-00325-y`. It is Necromancer's own identifier, derived, stable once assigned, and the tag says "From the publication date and the DOI". Before the engine has resolved a target the slot reads "Assigned once the engine resolves the identifier", set in the body face so it never reads as a value. A paper without a DOI has no accession number yet (open question for the resolver design).
- **Specimen fields** (`SPECIMEN_TERMS`, one word per field everywhere): Published (the publication date and its source), Venue, Repository, Notebook, Condition (the level reached and the latest finished check, `conditionText`).
- **Where:** the tag on the paper page; the first column and field pairs of every board and register row; the register framing of person and institution pages (register number = ORCID iD or ROR id); the intake slip on the add-target form, with empty labelled slots ("Empty until resolved") and no resolved data before a job has written it.

## 8. Motion

Tokens in `lib/motion.ts` (seconds, for `motion/react`) and `app/globals.css` (`--dur-*`, `--ease-*`, for CSS); keep both in step.

| Token | Value | Use |
| --- | --- | --- |
| press | 90 ms | Buttons and toggles sink 1px on `:active` |
| hover | 150 ms | Colour and border only; `:focus-visible` appears instantly |
| list | 260 ms, 25 ms stagger, at most 8 rows | Board rows entering, leaving or reordering on a filter change (`AnimatePresence`, layout) |
| page | 320 ms | Page fades in and rises 6 px (`app/template.tsx`, CSS, visible without script) |
| ticker | 900 ms | `LiveCounter` counts from the old to the new value, only when the value changes after mount; never on first paint |
| beat | 1200 ms after 300 ms | The newest beat draws in once per page load |
| live | 2400 ms per pass | The live pulse, looping only while a check runs |
| `ease-out` | cubic-bezier(0.22, 0.7, 0.2, 1) | Entrances, tickers, the beat |
| `ease-in-out` | cubic-bezier(0.65, 0, 0.35, 1) | The live pulse |

Only `transform` and `opacity` animate (plus colour on hover); never `transition: all`. Under `prefers-reduced-motion: reduce` nothing moves: tickers swap the number, the beat is drawn, the live pulse is a static marked segment with the same text, pages and lists appear in place (`MotionConfig reducedMotion="user"` plus the CSS media query).

## 9. Components

All under `apps/web/components/`; they take data as props and never fetch. Names follow `.kiro/specs/web-panel/design.md` so the plan's steps reuse them.

| Component | Base | Notes |
| --- | --- | --- |
| `status/StatusBadge` (+ `LabelGlyph`) | none | Glyph plus label text; label in full ink |
| `status/EcgTrace` | inline SVG | Section 6 |
| `status/PulseLine` | inline SVG | Board sparkline, 12 slots |
| `status/PulseHistory` | inline SVG + `Table` | Axis, grid, margin notes, legend, per-check table |
| `status/FailedCheckNote` | none | Neutral note; `explain={false}` for dense lists |
| `common/AccessionTag` | none | Die-cut gold tag; `accessionPending` for the intake slip |
| `common/SpecimenFields` | `dl` | Aligned field pairs, spacing instead of rules |
| `common/BreakableText`, `CopyButton`, `EmptyState`, `ErrorState`, `IllustrativeNote`, `PaperSkeleton`, `SiteHeader`, `SiteNav`, `SiteFooter`, `MotionProvider` | `Button`, `Skeleton` | Shared chrome and states |
| `report/FindingCard` | none | What broke, why, evidence, class ("plumbing" or "needs the author's attention"), priority |
| `report/DiffView` | `ScrollArea` | `+` and `-` on every line, rose and verdigris tints, scrolls in its box |
| `report/ClaimTable`, `EnvironmentList`, `LinksSection`, `CurrentVersion`, `BadgePreview`, `RemovalRequest` | `Table`, `Button`, `Dialog` | Report sections; `LinksSection` keeps "Link dead" and "Could not be checked" apart |
| `timeline/Timeline` | `Collapsible` | Eight stages in state-machine order, durations, "Check failed" |
| `board/BoardTable`, `BoardFilters` | `Table`, `ToggleGroup`, `Input`, `Select` | Filters in URL params, animated rows, empty state, row count in `role="status"` |
| `landing/LiveCounter` | none | Number ticker inside a `dl` |
| `targets/AddTargetTabs`, `IntakeSlip` | `Tabs`, `Input`, `Select`, `RadioGroup` | Paper, Person, Institution, Sub-unit; frequencies; Slack, Telegram, Discord or None; client-side format detection only |
| `ui/*` | shadcn/ui 4.24 on Radix | Restyled to the tokens; exported APIs unchanged |

## 10. Screens

| Route | Screen | Data today |
| --- | --- | --- |
| `/` | Landing page: counters (public papers, notebooks re-run this week, tested fixes) and live public pulse board | Live Supabase RPCs (`public_counters`, `public_board`) |
| `/explore` | Public paper board: counters, search/label/sort filters, board table | Live Supabase RPCs (`public_counters`, `public_board`) |
| `/p/[paperId]` | Paper page: title, specimen fields, tag, pulse history, latest report, badge, removal request; a running banner while a check runs | Live Supabase RPC (`public_paper`); unknown ids return HTTP 404 |
| `/targets/[id]` | Person or institution register with the same table | Live Supabase RLS queries (`web-panel` auth-gated) |
| `/targets/new` | Add a target with the intake slip | Live Supabase Server Action (`web-panel` auth-gated) |
| `/design` | Every component and state, the motion spec, the accession rules | `lib/demo` fixtures (offline component reference) |

Fixtures on `/design` (and unit tests) use the nine curated papers in `docs/demo-papers.md` (real metadata only; illustrative histories and reports carry `IllustrativeNote`). Live routes (`/`, `/explore`, `/p/[paperId]`) query production Supabase data with zero `IllustrativeNote` banners. The person fixture is ORCID's documented test researcher, Josiah Carberry (`0000-0002-1825-0097`), with synthetic papers; the institution fixture is synthetic. No paper's result numbers appear anywhere.

## 11. Wording

- Labels, link states, notes and verdicts as in section 3.
- Findings: "tried in sandbox, works"; "Not applied to the authors' repository. The decision stays with the authors."; "needs the author's attention" for scientific cells.
- Running: "The label and the report stay as they are until this check ends."
- Footer: "Most of the code does not run as published; the board shows what we tried." Never "dead", "wrong", "broken" or "failed" about a paper.
- Dates are ISO `YYYY-MM-DD`; the badge uses "Mon d, yyyy" (web-panel R14).
- Plain verbs and sentence case; buttons say what happens ("Add target", "Request removal", "Copy diff").

## 12. Accessibility

WCAG AA: text contrast in section 2; one `h1` per page; real headings; tables with `th scope`; a visible label on every control; `:focus-visible` as a 2px verdigris outline that appears instantly; status by shape and text; every trace has `role="img"` and a text alternative; live changes announced through `role="status"`; reflow at 320 px (WCAG 1.4.10); reduced motion as in section 8.

## 13. Implementation notes

- Next.js 16 with Cache Components on. Partial Prefetching is off on purpose: with it, an unknown dynamic path was answered with a 200 fallback shell before `notFound()` ran, and non-public papers must return a real 404 (web-panel R15.3, R14.3). Pages that read `searchParams` stream behind a `loading.tsx` boundary.
- Server Components by default; client components only for the filters, table animation, ticker, form, copy buttons and the trace's running state.
- The level ladder names in `lib/labels.ts` (`LEVELS`) are for the ladder only; the report's achieved-level label is shown as the report JSON writes it (reports R1.2).
- The first CSS line is the hallmark stamp; hallmark `sloplint --scope app` passes with one confirmed false positive (the accession number in mono).
