# Design brief: Notebook Necromancer panel (redesign)

Phase 1 of the redesign. It sets who the panel is for, how it should feel, what the key screen must hold, and the rules every direction keeps. The three directions and their critique live next to this file in `phase1/`.

## Why a redesign

The first pass (Google Stitch, `DESIGN.md` of 2026-12-03) was rejected. It landed on a default look: near-black with one acid-green accent, tracked-caps mono eyebrows, middle-dot meta strings and a stack of identical rounded cards. The `frontend-design` skill lists that combination as a common tell of generated pages. The Stitch screens stay useful as a content inventory (`DESIGN.md` §8 and §12 list every element and spec gap); their look is an anti-reference.

## The product in one line

The panel shows whether the code and data published with a paper still run: the engine re-runs the notebook in a sandbox, tries plumbing fixes, keeps only fixes that worked, and checks the results against the paper.

## Who uses the key screen, and what they need from it

The key screen is the paper detail page with its pulse history and latest report.

| User | Their job on this screen | What must be found in seconds |
| --- | --- | --- |
| Journal data editor (first customer) | Decide whether a submission's code is fit to send to a reviewer | The label, the level reached, what broke, whether a tested fix exists |
| Lab team member (author side) | Repair their own paper's code | The fix as a diff they can apply, and whether the problem is plumbing or science |
| Librarian | Keep links alive | Which links are dead, which were recovered from an archive, which could not be checked |
| Researcher replicating the paper | Run it themselves | The environment, the revision used, how far the check got, how claims compare |

These are working sessions, not a sales page. In `impeccable` terms the mode is Operate with long Read passages (the report): scanability and precision first, personality in the details.

## The feeling

Calm, precise, trustworthy, slightly uncanny.

- **Calm:** nothing shouts. One thing on the page moves, and only when it means something.
- **Precise:** every number, date and identifier is exact and aligned; no rounded "about" values; no decoration that carries no information.
- **Trustworthy:** honest states, plain words, sources named. The page never claims more than the engine measured.
- **Slightly uncanny (Kiroween):** the uncanny comes from the subject, not from costume. A watch kept over abandoned code through the night; a line that lay flat for months and starts to beat again. No pumpkins, ghosts, skulls, bats, coffins, dripping type, cobwebs, or purple and orange.

## Rules every direction keeps

From `docs/product.md`, `.kiro/steering/product.md` and the web-panel spec. Not negotiable.

- **Labels:** the five public labels, verbatim: "Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable", "Not checked yet".
- **Status is shape plus label, never colour alone.** A good fit for the subject: each label carries its own small trace glyph (a beat, a beat after a gap, a flat line, a dashed line).
- **Link states:** "Link dead" and "Could not be checked" are different states, shown in separate groups.
- **Notes and verdicts:** "Last check failed on <date>" is a neutral note beside an unchanged label. Claim verdicts are lowercase: replicated, partial, not replicated, could not be checked. Qualitative claims carry "LLM assessment, low confidence".
- **Wording:** never call a paper dead, wrong, broken or failed. Public wording: "most of the code does not run", never "the papers are wrong".
- **No invented facts:** paper metadata comes only from `docs/demo-papers.md`. No engine run has happened yet, so the run history and report are illustrative, and the page says so in one quiet line. Never show a number from the paper's results.
- **Dark by default** (web-panel R19.1). A light direction is allowed for this exploration only if it says how its dark version works; picking it means changing R19.1.
- **Accessible:** WCAG AA text contrast, visible keyboard focus, `prefers-reduced-motion` honoured, readable at 390 px.
- **Buildable:** Tailwind CSS 4 tokens and shadcn/ui components restyled to the direction. Google Fonts only, at most two families (a third only for code).

## Key screen content (EMOGI, `docs/demo-papers.md` paper 6)

Real facts:

- Title: Integration of multiomics data with graph convolutional networks to identify new cancer genes and their associated molecular mechanisms
- Venue: Nature Machine Intelligence. Published 2021-04-12 (journal, first online). DOI 10.1038/s42256-021-00325-y.
- Repo: github.com/schulter/EMOGI, GPL-3.0, last push 2022-05-17, 42 notebooks. Demo notebook: `example/create_toy_example.ipynb` (its input `example/toy_example.h5` is in the repo).
- Dependencies: no environment file. The README installs `tensorflow==1.15.3` (tested on Python 3.6) and installs `gcn` and `DeepExplain` from unpinned GitHub HEAD.
- Links: the pretrained models at `owww.molgen.mpg.de/~sasse/EMOGI/` still list; the DigSEE host `210.107.182.61` refuses connections; the NCG gene list URL redirects to `network-cancer-genes.org`; COSMIC, OMIM and OncoKB need registration.

Illustrative run story (label it as illustrative):

- Six checks between June and December 2026. The first four lie flat: the environment builds, but the notebook stops on the unpinned GitHub installs. The fifth could not finish (an outage, shown as a gap). The sixth, on 2026-12-01, beats again: a tested fix pins `gcn` and `DeepExplain` to their last commits on or before the publication date (write the pin as `@<last commit on or before 2021-04-12>`, never an invented hash).
- Current label: "Reproducible with a tested fix". Level reached: 1, "Code runs". Claims are compared at level 2, so this run compared none; say so.
- The report holds: what broke, why, an evidence excerpt, the fix diff with "tried in sandbox, works", the links in their groups, the environment, the run timeline (queued, resolving, link check, building environment, running, repairing, verifying, reported), the badge text, and "Request removal".

## Motion

One orchestrated moment per screen. On this screen it is the newest beat drawing in after the flat run. The live pulse runs only while a check is running. Everything has a reduced-motion version that shows the same information without movement.

## Anti-slop checks

The critic scores every direction against these, besides the brief.

1. `frontend-design` calibration traits used without a reason from this brief: warm cream with a serif display and terracotta accent; near-black with one acid-green or vermilion accent; broadsheet hairlines with zero radius; the SaaS card kit (identical rounded cards, one radius, soft grey shadow, gradient washes); template chrome (tracked caps eyebrows, middle-dot meta strings, "WORD — fragment" labels, tinted near-black standing in for black, mono for small labels, "→" glued to links).
2. The `hallmark` Floor (`hallmark/SKILL.md`, "The Floor"): tokens for every colour and font, no `transition: all`, no italic accent word in a heading, `:focus-visible` on every control, reduced-motion fallbacks, no invented metrics, no eyebrows or tracked-caps labels, no decorative status dots, no card inside a card, no emoji icons.
3. The `impeccable` craft floor (`impeccable/reference/craft-floor.md`).
4. The mirror test: would a neighbouring product (a CI dashboard, an uptime monitor) get the same screen? If yes, it is not specific enough.
