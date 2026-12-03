---
inclusion: fileMatch
fileMatchPattern: "apps/web/**"
---

# Design rules for apps/web

The full reference is `DESIGN.md` at the repo root. Read it before building or changing a screen. This sheet lists the rules that must not be broken.

## Tokens and fonts

- Use color tokens by name (`background`, `surface-container`, `on-surface`, `on-surface-variant`, `primary`, `status-fix`, `status-unavailable`, `status-gray`, `outline`, `outline-variant`). Never write a raw hex in a component. Never invent a token; add it to `DESIGN.md` first.
- Dark theme only. One accent: life green `primary`. No purple, no orange, no pumpkins, ghosts or skulls.
- Fonts: Newsreader for headings and paper titles, Inter for UI, JetBrains Mono for numbers, dates, DOIs, hashes, versions, code and uppercase labels. Never Public Sans.
- Radius: 8px controls and chips, 12px cards and tables. Borders, not shadows. Shadows only on tooltip, dialog and menu.

## Status labels

- Show the five public labels verbatim: "Reproducible" (green), "Reproducible with a tested fix" (amber), "Code or data unavailable" (muted red), "Not automatically repairable" (gray), "Not checked yet" (dashed gray outline, no fill). The label text comes from data; colors come from `lib/labels.ts`.
- "Link dead" and "Could not be checked" are link states only. "Last check failed on <date>" is a neutral note next to an unchanged label.
- Never call a paper dead, wrong, broken or failed. Never add tags like PASS or MISSING beside a label.
- Claim verdicts are lowercase: replicated, partial, not replicated, could not be checked. Qualitative claims carry "LLM assessment, low confidence".

## Pulse line

- Stroke 1.5px, round caps. Beat for Reproducible (green) and tested fix (amber), solid flat line for unavailable (red) and not repairable (gray), dashed gap for a check that did not finish, fully dashed for not checked yet.
- Board sparkline is 96x24px with the last 12 checks, 8px per check. Give it `role="img"` and a text alternative.
- Motion: the newest beat traces in once over 600ms. Nothing loops. Under `prefers-reduced-motion` draw it static with no fade.

## Build rules

- shadcn/ui components and Tailwind CSS utilities only. No other UI library, no CSS-in-JS, no Material Symbols font (use lucide-react).
- Server Components by default. Client Components only for interactivity. Never import from `services/`, `packages/` or `scripts/`.
- The panel never calls the resolver. Do not show a resolved title before the `resolve_target` job has written one.
- Never write "Replicated on a sample". Use "Replicated on critical cells" only as the product document defines it.
- Stitch mock content is fictional. Never copy its titles, DOIs, domains or ORCID iD into code or fixtures. Use synthetic seed data and reserved domains.

## Accessibility

- WCAG AA on every screen. Muted text is `on-surface-variant`; `outline` is for borders and never for text.
- Form controls get a 1px `outline` border. Focus is a visible 2px `primary` ring on every interactive element.
- Status is never color alone: text plus dot or line shape; diffs keep `+` and `-`.
- 1440x900 and 768x1024 with no horizontal page scroll; primary actions stay in the viewport.
