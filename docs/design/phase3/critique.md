# Phase 3: critique rounds on the built panel

Each round: production build of `apps/web`, Playwright screenshots of every screen at 1440 x 900, 390 px and (from round 3) 320 px, a reduced-motion pass, recordings of the key interactions, overflow measured with the `overflow-x: clip` switched off, and hallmark `sloplint --scope app`. A necro-reviewer that did not design the build then reviewed it with impeccable (critique rubric, craft floor), hallmark (the Floor, with a specific audit for the generic warm-serif-editorial look) and the Web Interface Guidelines. The designers fixed each round's findings. Three rounds, the maximum agreed.

| Round | Verdict | Major issues | Fixed by |
| --- | --- | --- | --- |
| 1 | major issues remain | The EMOGI report was cut off at 390 px (hidden by `overflow-x: clip`). Board, person, institution and form pages carried no archive detail and read as a generic warm editorial theme. | Report grids `minmax(0,1fr)`, self-scrolling tables and diff, identifiers that break at `/`, `-` or `.`. Accession number, Published and Condition on every board and register row; register framing for person and institution; an intake slip on the add-target form. |
| 2 | major issues remain | At 390 px the history axis label "Jun 2026" overlapped "Jul". | Short month names, the year once in a caption, label spacing by container query. |
| 3 | major issues remain | At 320 px the add-target tabs pushed the form to 344 px and clipped "Sub-unit" (WCAG 1.4.10). | Tabs root `min-w-0`, tab list wraps (no scrolling strip). |
| After round 3 | measured by the lead | none | Every screen fits at 320, 390 and 1440 px; unknown paper ids return 404; no console errors; lint, typecheck and build pass. |

Minor findings fixed along the way: the number ticker no longer flashes on first paint and only animates when a value changes; one term per field (Published, Condition) across tag, board, slip and `/design`; the sparkline has 12 fixed slots and empty slots have no baseline, so they never read as the dashed "Code or data unavailable" glyph; the accession number says what it is ("From the publication date and the DOI"); the pending accession slot is set in the body face so it never reads as a value; "Latest finished check" wording removes an apparent date contradiction; copy fixes on the form.

Kept on purpose:

- The badge date stays "Dec 1, 2026" (web-panel R14 specifies that format), the only non-ISO date.
- sloplint reports one REFLEX, `font-mono` on the accession number. Two rounds confirmed it is the identifier itself, not a label.
- Partial Prefetching is off in `next.config.ts`; with it on, an unknown paper id was answered with a 200 fallback shell before `notFound()` ran.

What the critics asked to keep: the die-cut gold tag with accession number and specimen fields (the detail that moves the build out of the generic look), the pulse history's own stroke set (tick, pen lifted, beat) with the per-check table, the running banner ("The label and the report stay as they are until this check ends."), and the report wording that ties every change to plumbing.

Evidence for the final state is in `shots/` and `video/` (paper load with the beat draw-in, a check running, board filtering, the add-target form, a scroll through `/design`).
