---
inclusion: fileMatch
fileMatchPattern: "apps/web/**"
---

# Design system (placeholder)

This file will be replaced by the `DESIGN.md` exported from Google Stitch (colors, typography, component rules). Until then, follow the direction agreed in `docs/roadmap.md` → "Design process" and do not invent final tokens.

Agreed direction:

- Signature motif: an ECG pulse line. Dead = flatline, revived = live pulse. No pumpkins, ghosts or purple/orange Halloween palette.
- Dark theme first; a lab-instrument feel with one vivid "life" green accent.
- Status palette: Dead (gray), Repairable (amber), Revived (green), Data missing (muted red).
- Type: expressive serif for headings, clean sans for UI, monospace for numbers and code.
- Components: shadcn/ui with Tailwind. Data tables with inline pulse sparklines, finding cards with before/after diffs, claim tables, a run timeline.
- Desktop 1440px first, responsive to tablet. WCAG AA contrast.
