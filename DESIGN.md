# DESIGN.md: Notebook Necromancer web panel

Full visual reference for `apps/web`. The short rule sheet is `.kiro/steering/design.md`. This file wins on any detail.

## 1. Overview and principles

The panel is a lab instrument for the health of published research code. It is dark, calm and precise. It has one vivid "life" green and near-black neutrals.

- **Pulse first.** An ECG line is the signature motif. A working check draws a beat, a check that did not run draws a flat line, and a check that could not finish draws a dotted gap.
- **Honest wording.** Use only the public status labels in section 3. Never call a paper dead, wrong, broken or failed.
- **Status is never color alone.** Every status has text, and a dot or line shape.
- **Borders over shadows.** Depth comes from the surface steps. Shadows are used only on floating layers (tooltip, dialog, menu).
- **Dark theme first.** Pages render dark when no theme preference is stored (R19.1). The tokens are named so a light theme can be added later.
- **Desktop 1440px first, tablet 768px second.** No horizontal page scroll at either size.
- **No Halloween styling.** No pumpkins, ghosts, skulls, purple or orange.
- **Mock content is fictional.** Every title, author, DOI, repo, domain and ORCID iD in the Stitch screens is made up. None of it goes into the product or into fixtures as it stands (see section 12).

Where Stitch drifted, the agreed value wins:
- Stitch set the label font to `Public Sans`. We use JetBrains Mono for uppercase labels and numbers.
- The `font-mono` class in the board export was never configured, so the browser used a default mono face. We use JetBrains Mono.
- The brand name is "Notebook Necromancer". Stitch also wrote "Necromancer Pulse" (the design system's name) on three screens.
- Stitch used shadows on cards. We use borders and surface steps.

## 2. Color tokens

Source: the Tailwind config shared by the four Stitch screens, reconciled with the `Necromancer Pulse` design system. The design system's hexes (#0A0E0D, #111816, #182220, #26332F, #E7EEEB, #9AABA5, #3EE58F, #E07A73, #A3ABA8, #6F7C78) are close to the screen values, but the screens use their own set (#0B0F0E, #141B19, #18211F, #3E4A47, #DBE8E4, #A1AEAA, #38E18C, #EE7D77). We keep the screen values and the Stitch token names, so exported class names still map. Exceptions: gray status dots and the flat gray line use #A3ABAA from the design system, and the muted text color is also used for placeholders.

Define the tokens in `app/globals.css` under `@theme` (Tailwind CSS 4) and map the shadcn variables to them (`--background`=background, `--foreground`=on-surface, `--card`=surface-container, `--muted-foreground`=on-surface-variant, `--border`=outline-variant, `--input`=outline, `--ring`=primary, `--primary`=primary, `--primary-foreground`=on-primary, `--destructive`=error).

| Token | Hex | Use |
| --- | --- | --- |
| `background` / `surface` | #0B0F0E | Page background, header |
| `surface-container-low` | #0F1513 | Filter bar, counters strip, zebra rows, inset panels |
| `surface-container` | #141B19 | Cards, tables, link box, tiles |
| `surface-container-high` | #18211F | Table header, row hover, raised tiles, badge pill, tooltip body |
| `surface-container-highest` | #1C2825 | Gray chip fill, tooltip, hairline baseline in charts |
| `surface-container-lowest` | #000000 | Code, log and diff blocks |
| `outline-variant` (border) | #3E4A47 | Decorative borders: header rule, dividers, card edges |
| `outline` | #6B7875 | Control borders (inputs, selects, tabs), dashed "not checked" outline, gap line, decorative icons. Never body text |
| `on-surface` | #DBE8E4 | Primary text |
| `on-surface-variant` (muted) | #A1AEAA | Secondary text, labels, placeholders, inactive nav, column headers |
| `primary` (accent, life) | #38E18C | Primary buttons, active nav, focus ring, "Reproducible" |
| `primary-dim` | #1ED37F | Primary button hover |
| `on-primary` | #004B29 | Text on a primary fill |
| `primary-container` | #00522D | Selected tile or tab fill (selected notification channel) |
| `on-primary-container` | #47EB95 | Text on `primary-container` |
| `status-fix` (secondary) | #F2B544 | "Reproducible with a tested fix", repairing stage, partial verdict |
| `status-fix-container` | #513600 | Solid amber chip fill on the report header |
| `status-unavailable` (error) | #EE7D77 | "Code or data unavailable" dot and flat line, error borders |
| `on-error-container` | #FF9993 | Red chip text, "not replicated", "Link dead" text, diff removed text |
| `error-container` | #7F2927 | Source of the red chip fill |
| `status-gray` | #A3ABAA | "Not automatically repairable" dot and flat line |
| `chip-ok` | #19392A | Derived solid chip fill (primary at 15% over `surface-container`) |
| `chip-fix` | #392B0A | Derived solid chip fill (`status-fix-container` at 60% over `surface-container`) |
| `chip-unavailable` | #4A2220 | Derived solid chip fill (`error-container` at 50% over `surface-container`) |
| `diff-add-bg` | #082115 | Diff added line (primary at 15% over black) |
| `diff-remove-bg` | #401414 | Diff removed line (`error-container` at 50% over black) |

The five `chip-*` and `diff-*` tokens are derived solids. They keep the contrast fixed on both zebra row colors. Do not use opacity utilities for chips.

Unused Stitch tokens (`*-fixed`, `*-fixed-dim`, `inverse-*`, `tertiary*`, `surface-tint`, `*-dim` other than `primary-dim`) stay out of the build.

## 3. Label-to-color mapping

The label text comes from the data and is shown verbatim. Colors are chosen by label in `lib/labels.ts`.

| Public label | Dot / line | Chip fill | Chip text | Pulse line drawing | Earlier palette swatch |
| --- | --- | --- | --- | --- | --- |
| Reproducible | #38E18C | `chip-ok` #19392A | #38E18C | Beat, green | Revived green |
| Reproducible with a tested fix | #F2B544 | `chip-fix` #392B0A | #F2B544 | Beat, amber | Repairable amber |
| Code or data unavailable | #EE7D77 | `chip-unavailable` #4A2220 | #FF9993 | Flat line, red | Data missing red |
| Not automatically repairable | #A3ABAA | `surface-container-highest` #1C2825 | #A1AEAA | Flat line, gray | Gray |
| Not checked yet | #6B7875 | none, 1px dashed #6B7875 | #A1AEAA | Fully dashed line, #6B7875 | Neutral outline |

Other states use these styles:
- **Link states.** "Link dead" uses the red chip. "Could not be checked" uses the neutral dashed outline chip with muted text. They are two different states and are always shown in separate groups.
- **Note "Last check failed on <date>".** Neutral style (R19.2): muted text #A1AEAA, JetBrains Mono 12px, a small clock icon, no fill, placed next to the unchanged label. Stitch drew it in red; we do not.
- **Claim verdicts.** "replicated" uses the green chip, "partial" the amber chip, "not replicated" the red chip. "could not be checked" uses the neutral dashed chip.
- **Data missing.** When a report's overall status is `data_missing`, the page shows none of the verdicts "replicated" or "partial" and none of the labels "Replicated on critical cells", "Fully replicated", "Reproducible" or "Reproducible with a tested fix" (web-panel R14.8).
- **Words.** "dead" appears only in "Link dead". Nothing else is called dead, wrong, broken or failed.

## 4. Typography

Fonts (self-hosted through `next/font`): Newsreader (400, 500, 600), Inter (400, 500, 600), JetBrains Mono (400, 500). Tailwind names: `font-headline` and `font-display` = Newsreader, `font-body` = Inter, `font-mono` = JetBrains Mono. There is no `font-label` token.

| Level | Family | Size / line height | Weight | Use |
| --- | --- | --- | --- | --- |
| Display | Newsreader | 48/55 (lg), 36/41 (sm), tracking -0.025em | 500 | Paper title on report and public page |
| H1 | Newsreader | 36/40 | 500 | Page titles (Add target, person name) |
| H2 | Newsreader | 20/28 | 500 | Section titles, finding titles, panel titles |
| Row title | Newsreader | 16/22 | 400 | Paper title in a table row |
| Body | Inter | 14/20 | 400 | Paragraphs, form text, table cells |
| UI | Inter | 14/20 | 500 | Buttons, nav, tabs, field labels |
| Small | Inter | 12/16 | 400 | Author lines, hints, footer |
| Chip | Inter | 12/16 | 500 | Status chips, filter chips |
| Eyebrow, column header | JetBrains Mono | 11/16, uppercase, tracking 0.08em | 500 | Section eyebrow ("01 / WATCHLIST INTAKE"), table headers |
| Data | JetBrains Mono | 12/16 | 400 | Dates, DOIs, hashes, durations, versions, URLs |
| Counter | JetBrains Mono | 18/28 | 500 | Landing counters |
| Stat | JetBrains Mono | 30/36 | 500 | Status summary numbers on a target page |
| Code | JetBrains Mono | 12/20 | 400 | Diff, log and evidence blocks |

Numbers and code always use the mono face (R19.5). Minimum text size is 11px, only for eyebrow and column headers.

## 5. Spacing, radius, elevation

- **Base unit:** 4px (Tailwind default scale).
- **Page container:** `max-w-[1440px] px-8` for the board. `max-w-7xl px-6 lg:px-12` for every other page.
- **Header:** 64px (`h-16`), `border-b border-outline-variant`, `bg-background/90 backdrop-blur`.
- **Page rhythm:** sections 48px apart (`gap-12`). Inside a card, 24px (`p-6`), 32px (`lg:p-8`) for large panels.
- **Table cells:** `py-3.5` vertical, `px-4`, first and last cell `px-5`. Zebra rows alternate `surface-container` and `surface-container-low`.
- **Radius:** controls, chips and buttons 8px (`rounded-lg`). Cards, tables and panels 12px (`rounded-xl`). Code tags 4px (`rounded`). Avatars and dots fully round. Stitch also used 6px on board chips; use 8px.
- **Elevation:** none on cards. Tooltip, dialog and menu use `shadow-lg`. Header has no shadow.
- **Control height:** inputs and selects 40px, buttons 40px (primary action 44px), filter chips 32px. Hit targets are at least 24px.
- **Icons:** `lucide-react` (shadcn default), 16 to 20px, `stroke-width 1.5`. Stitch used Material Symbols; do not add that font.

## 6. Pulse-line motif

- **Stroke:** 1.5px, round caps and joins, `vector-effect: non-scaling-stroke`. In the large history chart the newest beat is 2px.
- **Color:** each segment takes the color of its check's label (section 3). A gap is always #6B7875.
- **Slot:** each check owns an 8px-wide slot, left to right, oldest first. Baseline at the vertical middle.
- **Beat (Reproducible, tested fix):** small bump, tall spike up, deep dip, return to baseline. In a 96x24 viewBox with baseline y=12 and slot width 8: `h2 l1.5 -8 l1.5 16 l1.5 -8 h1.5`.
- **Flat (Not automatically repairable, Code or data unavailable):** solid `h8` on the baseline, gray #A3ABAA or red #EE7D77.
- **Gap (a `check_failed` job, or a check that did not finish):** dashed `h8`, `stroke-dasharray: 2 3`, #6B7875.
- **Not checked yet:** all 12 slots dashed.
- **Board sparkline:** 96x24px, the last `BOARD_PULSE_POINTS` (12) report states, so 12 slots of 8px. The export drew about 9 beats; the build draws exactly 12 slots.
- **Report history chart:** full width, 144px high, `viewBox 0 0 1200 100`, `preserveAspectRatio="none"`. Baseline hairline `surface-container-highest`. Month ticks under it in JetBrains Mono 11px. A tooltip (`surface-container-highest`, mono 12px) shows "<date> · <result>".
- **Motion:** on load the newest beat traces in once over 600ms (`stroke-dashoffset`, ease-out). Nothing loops. Hover and focus color changes take 150ms.
- **Reduced motion:** under `prefers-reduced-motion: reduce` the line is drawn static, with no trace and no tooltip fade.
- **Accessibility:** the SVG has `role="img"` and an `aria-label` that counts the states, for example "Last 12 checks: 9 reproducible, 2 with a tested fix, 1 did not finish". In the history chart each beat is a focusable element with the tooltip text as its accessible name.

## 7. Components

All components use Tailwind utilities and the tokens above. No UI library beyond shadcn/ui.

| Component | shadcn/ui base | Notes |
| --- | --- | --- |
| Board table (`BoardTable`) | `Table` | Header row `surface-container-high`, mono uppercase headers. Columns: Paper, Status (chip plus reason code), Last check (mono, ISO date), Pulse (sparkline), Open findings, note. Row hover `surface-container-high`. Below 1024px the note column is hidden and its content moves under the status chip. A row never turns red |
| Board filters (`BoardFilters`) | `ToggleGroup`, `Input`, `Select` | Five status filter chips (the five labels with dots), a text filter, plus Target, Verification level and Open findings selects. A pressed chip has a 1px `primary` border. "Not checked yet" keeps its dashed outline |
| Sparkline (`PulseLine`) | none (inline SVG) | Section 6 |
| Status chip (`StatusBadge`) | `Badge` | 12px Inter 500, `rounded-lg`, `px-2.5 py-1`, 6px dot, then the label. Colors from section 3. The dot is `aria-hidden` |
| Failed-check note (`FailedCheckNote`) | none | Neutral muted mono text, clock icon, "Last check failed on <date>" |
| Public badge | none (SVG route) | 24px high pill, `surface-container-high` fill, 1px `outline-variant` border, 4px radius, status dot, mono 12px text "Necromancer: <label> · <Mon d, yyyy>" in `on-surface`. Never-checked papers read "Necromancer: Not checked yet" with no date. Served as an image; the Markdown snippet sits in a mono code block with a `CopyButton` |
| Finding card (`FindingCard`) | `Card` | `surface-container`, `rounded-xl`, `p-8`. Eyebrow "WHAT BROKE", H2 title, "WHY" paragraph, two columns: evidence and diff. Top-right: fix-status chip (check icon, green outline, text "tried in sandbox, works"). Also shows class and priority as small mono chips. Class `scientific` shows "needs the author's attention" in a neutral chip and no diff |
| Diff view | `ScrollArea` | `surface-container-lowest` block, mono 12/20, line numbers in muted text. Added lines `diff-add-bg` with #38E18C text, removed lines `diff-remove-bg` with #FF9993 text. Each line starts with `+` or `-`, so color is not the only cue. Long lines scroll inside the block |
| Evidence block | `ScrollArea` | Same block style, plain `on-surface` text |
| Links table (`LinksSection`) | `Table` | Columns Artifact, URL (mono), Last checked (mono), State. Two groups with their own headings: "Link dead" and "Could not be checked". A one-line outage note when an external service was down |
| Claims table (`ClaimTable`) | `Table` | Columns Claim, Paper value, Produced value (mono; the produced value takes the verdict color), Verdict chip. Numeric claims also show the partial factor. Qualitative claims carry the tag "LLM assessment, low confidence" (mono 11px, `surface-container-high`, 1px `outline-variant`). Budget-exceeded claims show "could not be checked" |
| Environment list (`EnvironmentList`) | `Card`, `Button` | Mono `name==version` lines and a `CopyButton` |
| Run timeline (`Timeline`) | `Collapsible` | Eight stage tiles in a grid (`grid-cols-2 sm:grid-cols-4 lg:grid-cols-8`, 12px gap): `queued`, `resolving`, `link check`, `building environment`, `running`, `repairing` (only when present), `verifying`, `reported`. Tile `surface-container`, `rounded-lg`, `p-3.5`: state dot, mono duration and cost, stage name in Inter 12px 500. Expanding a tile shows the last 500 log lines in a code block and a "Full log" link, or "log deleted". A run header shows run id, total duration and total cost. Stage dots: done `primary`, in progress hollow `primary` ring, waiting hollow `outline`, repairing `status-fix`. A `check_failed` run shows a neutral "Check failed" row with end time and retry count |
| Add-target tabs (`AddTargetTabs`) | `Tabs`, `Input`, `Select`, `RadioGroup`, `Button` | Tab list in `surface-container-low`, active tab `primary` text with a 2px `primary` underline. Inputs have `surface-container` fill and a 1px `outline` border; focus turns the border `primary` and adds a ring |
| Channel picker | `RadioGroup` | Tiles for Slack, Telegram, Discord. A selected tile uses `primary-container` with `on-primary-container` text and a filled dot. The destination field masks a stored value to its last 4 characters |
| Removal-request link | `Button` (variant `link`), `Dialog` | Text button "Request removal" in `on-surface-variant` with an underline, 40px high, inside the viewport. Opens a confirmation dialog. Stitch used a tiny muted text link |
| Primary button | `Button` | `primary` fill, `on-primary` text, `rounded-lg`, 14px Inter 500, trailing arrow icon where it submits |
| Counters strip (`LiveCounter`) | none | `surface-container-low`, `rounded-xl`, mono 18px number, mono 11px caption in muted text |
| Engine banner, queued notice | `Alert` | `surface-container-high` with a 1px `outline-variant` border and an icon; no red |

## 8. Screens

The four Stitch screens are references for layout and tone. The other spec screens follow the same rules.

### Board (public board)
- Stitch screen: `9c971d0e3d11422ebe6bbda0d45bb764` "Notebook Necromancer — Public Board". Maps to `/explore` (public board), `/board` (own board) and the board slice on `/`.
- Layout: header; top row with the link box (8 of 12 columns) and the counters strip (4 of 12); filter bar; full-width board table; footer with "Most of the code does not run as published; the board shows what we tried."
- Key content: eyebrow "REPRODUCIBILITY MONITOR / LIVE QUEUE" with a green dot, link box, three counters, five status filter chips, text filter, table with sparkline per row.

### Report and public paper page
- Stitch screen: `39197b2b1c274f658127e439a933a1dc` "Paper Detail — Necromancer Pulse". Maps to `/reports/[reportId]` and `/p/[paperId]`.
- Layout, top to bottom: status chip with venue, and badge text pill on the right; Display title; authors, DOI and repo in mono; Pulse History panel; Verification Run Pipeline (timeline tiles); Diagnostic Findings and Tested Fix (finding cards); Referenced Links and Artifacts; Evaluated Claims; removal-request control; footer.
- Public page shows title, DOI or arXiv ID, label with reason code, pulse line, last check date, link states, claim summary, the "Current version" block, the publication date with its source, the badge snippet and "Request removal". Report page adds the achieved level label, finding cards, environment list with copy button, PDF button, history link and resurrection spec link.

### Target page (person or institution)
- Stitch screen: `dbdda0fe137e473aa55cf7687e4b4a25` "Researcher Profile - Necromancer Pulse". Maps to `/targets/[id]` for a person or institution target. The spec has no public researcher page.
- Layout: eyebrow with ORCID iD in mono; Display name; affiliation; five status tiles (one per public label, with a mono count in the status color); frequency line; two columns: papers table (Title, Year, Label, Last check, Pulse) and a linked repositories list.

### Add target
- Stitch screen: `144fd485ce4643fdbc88479d69fae614` "Add Target — Necromancer Pulse". Maps to `/targets/new`. This is the panel's submission form; journal manuscripts arrive through the engine's intake service, never through the panel.
- Layout: 7/5 column grid. Left: eyebrow, H1, intro, four tabs, identifier field with hint, link and code frequency selects, channel picker, destination field, privacy line with shield icon ("Checks run in an isolated sandbox. We never change the author's repository."), "Start watching" button. Right: "What a check does" panel with the pulse legend, two short explanations and the five public labels.

### Screens without a Stitch design
Build these from the same tokens and components. A later Stitch round can replace them.
- **Landing `/`:** link box labeled "Paste a paper, notebook or ORCID", board slice (at most 10 rows), counter of public papers, three "how it works" steps (link pulse, code pulse, result verification).
- **Sign-in `/sign-in`:** four equal buttons (ORCID, GitHub, Google, email link) on `surface-container`, one column, 400px wide.
- **Run timeline `/runs/[runId]`:** the `Timeline` component from the report screen, full page.
- **Report history, badge criteria, journal space, approval screen, removal review:** `Table` and `Card` layouts. The approval screen has exactly two decision controls, Approve and Reject.

## 9. UI wording

Use these strings verbatim. They come from the product and web-panel specs, or are defined here.

- **Public labels:** "Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable", "Not checked yet".
- **Link states:** "Link dead", "Could not be checked".
- **Notes:** "Last check failed on <date>". "Check failed on <date>" (journal space). "Check failed" (timeline).
- **Claim verdicts:** "replicated", "partial", "not replicated", "could not be checked". Tag: "LLM assessment, low confidence".
- **Findings:** "tried in sandbox, works", "needs the author's attention".
- **Levels:** "Ready to run" or "missing: …" (0), "Code runs" (1), "Replicated on critical cells" (2, only when the cells behind the main results ran on the full data and matched), "Fully replicated" (3). Never "Replicated on a sample": level 2 never falls back to a sample.
- **Controls:** "Request removal", "Start watching", "Check", "Approve", "Reject", "PDF not available".
- **Messages:** "Already monitored", "This link has expired", "Too many requests today", "log deleted", "The engine is paused; new requests are queued.", "Daily run limit reached; your request is queued and will run on <date>."
- **Legend for the pulse line:** "Working check", "Working with a tested fix", "Not automatically repairable", "Code or data unavailable", "Check did not finish".
- **Dates:** tables and notes use ISO `YYYY-MM-DD`. The badge uses "Mon d, yyyy".
- **Never:** "dead", "wrong", "broken", "failed" about a paper. No "Passed", "PASS", "MISSING" or similar tags next to labels.

## 10. Accessibility

Target: WCAG AA on every screen, checked by an automated scan (R19.3). Contrast ratios, computed from the hexes:

- #DBE8E4 on #0B0F0E 15.3:1. On #141B19 13.9:1.
- #A1AEAA on #0B0F0E 8.4:1. On #141B19 7.6:1. On #1C2825 6.6:1.
- #38E18C on #0B0F0E 11.3:1. On #141B19 10.3:1. On #19392A 7.4:1.
- #F2B544 on #392B0A 7.5:1. On #141B19 9.5:1.
- #FF9993 on #4A2220 6.6:1. On #141B19 8.5:1.
- #004B29 on #38E18C 6.0:1.
- #47EB95 on #00522D 6.1:1.
- #6B7875 on #141B19 3.8:1: allowed for borders, dashed outlines and gap lines (3:1), never for text.

Rules:
- Semantic HTML. One `h1` per page. Tables use `th scope`. `aria-current="page"` on the active nav item.
- Every control has a visible label. Placeholders are hints only, in muted text.
- Form controls have a 1px `outline` border, because the surface fill alone does not reach 3:1 against the page.
- Focus: 2px `primary` ring with 2px offset on every interactive element. Never remove it.
- Status is shown by text and shape as well as color: label text, dot, line style (beat, flat, dashed), `+` and `-` in diffs.
- Pulse lines and charts carry text alternatives (section 6). The history chart is keyboard-focusable per beat.
- Live updates (timeline, counter, board) announce through `aria-live="polite"` on a visually hidden status region, not on the table.
- Reduced motion: no trace-in, no fade. Section 6.
- No horizontal page scroll at 1440x900 or 768x1024. Primary actions stay inside the viewport (R19.4).

## 11. Source

- Stitch project id: `4829088655282585398`.
- Design system: `Necromancer Pulse`, id `assets/9415868622604543682`.
- Screen ids: board `9c971d0e3d11422ebe6bbda0d45bb764`, paper `39197b2b1c274f658127e439a933a1dc`, profile `dbdda0fe137e473aa55cf7687e4b4a25`, add target `144fd485ce4643fdbc88479d69fae614`.
- Export date: 2026-12-03.

## 12. Known gaps

Differences between the Stitch screens and the web-panel spec. The build step fixes each one in code; none of this copy ships as it stands.

**All screens**
- Mock content is fictional: titles, authors, venues, DOIs, repo names, hostnames and counts. Several look real: DOI prefixes `10.1038`, `10.1016`, `10.1103` and others, `10.48550/arXiv.2410.08841`, `github.com/vance-lab/...`, `zenodo.org/records/10948211`, `intranet.cs.stanford.edu/~evance/mirror` (a real institution), `arxiv.org/abs/2403.08192`, and the profile ORCID iD `0000-0002-1825-0097` (the ORCID documentation example). Seed data uses synthetic values and reserved domains (`example.org`, `.invalid`), and never a real paper's numbers. Mock dates are 2025; the paper screen uses 2026.
- Brand name differs between screens ("Notebook Necromancer" vs "Necromancer Pulse"). Use "Notebook Necromancer" with the pulse icon after it.
- Navigation differs on every screen and contains items the spec has no page for: "Methodology", "Submit", "Researchers", "Institutions", "Runs" (no index route; only `/runs/[runId]` exists), "Papers". Build: signed out "Board", "Sign in"; signed in "Board", "Targets", "Add target". Active item = `primary` text, no filled pill (the add-target screen used a pill).
- Header search box on the profile screen ("hash") has no spec; drop it.
- The header avatar and the word "Researcher" are placeholders. Show the signed-in user's name.
- Stitch draws shadows on cards and the header on one screen; we use borders.
- Several Stitch texts use `#6B7875` ("outline") as text color (DOIs, placeholders, "Not checked yet"). That is about 4.2:1 on the page and 3.8:1 on cards, below AA. Use `on-surface-variant`.
- Inputs and selects have no border in Stitch. Add the 1px `outline` border.

**Board**
- Missing: reason code in the status cell, open findings count, filters for target, verification level and open findings (R9.1, R9.4). The free-text "Notes" column is mock; replace it with these fields.
- Counters "notebooks re-run this week" and "tested fixes" are not in the spec. The spec has only the count of public papers (R1.6). Decided 2026-12-03: keep both extra counters; the web-panel requirements gain them when the panel plan is updated.
- The link box on this screen is a "Check" form with another placeholder. Use the label "Paste a paper, notebook or ORCID" (R1.1).
- "Last check failed on" is drawn in red; make it neutral (section 3).
- Sparkline draws 9 beats, not 12.

**Report and public page**
- No "Request removal" button; only a small text line "Are you an author? Request removal". Make it a real button inside the viewport (R10.3, R19.4).
- Missing: reason code, achieved level label, publication date with source, revision note, "Current version" block, environment list with copy button, PDF button, history link, resurrection spec link, "Last check failed on" note, badge Markdown snippet with copy button.
- The footer line "Replicated on a sample: the code runs and the method is consistent; it does not confirm the exact number." came from an outdated prompt and breaks the rule that level 2 never falls back to a sample. Remove it. Use the "Replicated on critical cells" definition from the product document.
- Finding card lacks class and priority, and has no state for class `scientific` ("needs the author's attention").
- Links are one mixed table with states "Alive" and "Recovered from archive". Split into "Link dead" and "Could not be checked" groups (R11.7), add the outage note, and confirm the names of the healthy states against the link-pulse and reports specs.
- Run timeline tiles show duration only. Add cost, expandable logs, "log deleted", the total cost and the "Check failed" state (R13).
- Claims table has no partial factor and no budget-exceeded example.
- The history legend uses "Passed with patch", "Did not run" and "Could not be checked". Use the legend wording in section 9.
- The badge pill shows an ISO date; the spec example uses "Dec 3, 2026".
- Fix-status chip is capitalised ("Tried in sandbox, works"); the spec string is "tried in sandbox, works".

**Target page (profile screen)**
- No spec route exists for a researcher page. It is used only as the layout for `/targets/[id]`.
- "Watch this person" is the add-target action. "Dr." and the affiliation come from resolver data only if present.
- "next check 2026-12-08" has no source: `targets` has no due-time column (R4.7). Show it only if scheduler-events exposes it; otherwise show the frequencies only.
- "Linked repositories" uses status-colored dots with no defined meaning. Use a neutral dot or the repo's own latest label.

**Add target**
- Tab names differ: "Paper or notebook", "Person (ORCID)", "Institution (ROR)". Spec: "Paper", "Person", "Institution", "Sub-unit" (R6.1). Hint text may still name the accepted formats.
- The preview card "Resolved in 140ms" with a paper title implies a synchronous resolver call. The panel never calls the resolver (R6.7, R7.9). Replace it with a client-side format detection line ("arXiv ID detected") and, after submit, the `resolve_target` job state.
- The channel picker has a "None" option. The spec offers Slack, Telegram, Discord (R8.5). Decided 2026-12-03: keep "None" (the target gets no notifications); the web-panel requirements gain it when the panel plan is updated.
- The destination field holds "#lab-repro-alerts". The spec needs a Slack webhook URL, a Telegram chat ID or a Discord webhook URL, validated, stored server-side and shown as the last 4 characters (R8.5, R8.6, R8.8).
- The right panel tags (PASS, PATCHED, MISSING, MANUAL, QUEUED) and the "LIVE INSTRUMENT" caption add a second vocabulary. Remove them.
- Missing states: inline format error, "Already monitored", queued notice, daily-limit message, engine banner, institution and sub-unit candidate lists, the approval screen.
- The "Check frequency" selects must offer only the configured lists (R8.2).
