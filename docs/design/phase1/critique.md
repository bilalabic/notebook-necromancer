# Phase 1 critique: three directions for the paper detail page

Scored on 2026-12-03 by necro-reviewer (read-only, not one of the designers) against `docs/design/brief.md`, the hallmark Floor, the frontend-design calibration traits, the impeccable craft floor and the Web Interface Guidelines. Evidence: the screenshots in `shots/` (1440 x 900 first view, full page, 390 px, the "check running" preview, reduced motion) and hallmark's `sloplint --scope app`. None of the pages scrolls sideways at 390 px; none logs a console error. All three were built from the same brief and content by separate necro-designer runs.

| Criterion | A Night ward | B Archive after hours | C Chart recorder |
| --- | --- | --- | --- |
| 1 Jobs | 4 | 5 | 4 |
| 2 Feeling | 3 | 4 | 4 |
| 3 Distinctiveness | 2 | 4 | 5 |
| 4 Honesty and wording | 4 | 5 | 4 |
| 5 Status without colour | 3 | 4 | 4 |
| 6 Pulse motif | 3 | 4 | 4 |
| 7 Typography and hierarchy | 3 | 4 | 4 |
| 8 Accessibility | 4 | 4 | 4 |
| 9 Buildability | 5 | 4 | 3 |
| **Total (of 45)** | **31** | **38** | **36** |

## A, Night ward

Clean and easy to build, but an uptime monitor could ship this screen unchanged.

- Slop: tinted near-black (`#101A26`) with one pale-cyan accent, close to the rejected look; the status and pulse panels are identical rounded bordered cards; the glow on the trace carries no information.
- Glyph collision: the flat history line is also the "Code or data unavailable" glyph, and the dashed check 5 is also the "Not automatically repairable" glyph.
- Running state draws beats while the status says "building environment", which shows a result not yet measured.
- The label is set in muted ink, dimmer than the line under it.
- Fixes if picked: drop the card kit and the glow; draw the history with strokes that are not label glyphs; make the running strip a moving flat line and set the label in full ink.

## B, Archive after hours

The most complete for the four jobs and the only fully honest running state ("Check 7 is running… The report below is from check 6"). Dark by default.

- Slop: warm dark with a serif and a brass accent sits near the "warm cream with a serif" trait, though the archive idea justifies it; the hole in the tag is a decorative dot.
- The flat history uses the double line, which is also the "Not automatically repairable" glyph.
- The badge is set apart only by a mint fill; the notebook path breaks mid-word in the tag; the tag's small labels are low in emphasis.
- The history has equal columns and no time axis; only checks 1 and 6 carry a date.
- sloplint: `.card` sets no text colour; a section is labelled by a `<p>` instead of a heading.
- Fixes if picked: give the history its own stroke; remove the hole, break paths at "/", raise the tag labels' contrast; outline the badge, promote the label to a heading, add a time axis.

## C, Chart recorder

The strongest idea; passes the mirror test best. Loses points on the running state and on the dark-default rule.

- Honesty: the running preview draws a faint beat ahead of the pen, a result not yet measured.
- Light by default, so picking it means changing web-panel R19.1.
- Broadsheet hairlines with zero radius in the report, and a second accent (pencil red) beside the pen blue.
- Dashed "Not automatically repairable" and dotted "Not checked yet" are hard to tell apart at legend size; the flat history equals the "Code or data unavailable" glyph.
- Margin notes are placed absolutely with percentage coordinates; three families (allowed by the brief).
- At 390 px the chart crops to October to December and loses the four flat checks.
- Fixes if picked: remove the ghost beat; make dark the default or change R19.1, and separate the dotted and dashed glyphs; put the margin notes in the page flow and show all six checks at 390 px.

## Shared findings

- In all three, the history's flat stretch reuses a label glyph. The history needs its own stroke vocabulary.
- All three miss the hallmark stamp line and a meta description, and use straight quotes in prose.

## Critic's pick

B: highest total, the only fully honest running state, and it keeps R19.1 as written. Borrow C's real time axis and pencil margin notes for B's pulse history.

The critic could not measure rendered contrast, keyboard focus order or animation timing from screenshots; those scores rest on the CSS tokens and the images.
