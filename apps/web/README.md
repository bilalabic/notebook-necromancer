# apps/web: Notebook Necromancer panel

Next.js 16 (App Router), React 19, Tailwind CSS 4 and shadcn/ui restyled to the "Archive after hours" direction. The design reference is `DESIGN.md` at the repo root; `/design` shows every component and state.

The pages read illustrative fixtures from `lib/demo/` until the web-panel plan wires Supabase. Paper and repository facts in the fixtures are real (`docs/demo-papers.md`); check histories and reports are illustrative.

```powershell
npm --prefix apps/web ci
npm --prefix apps/web run dev        # http://localhost:3000
npm --prefix apps/web run lint
npm --prefix apps/web run typecheck
npm --prefix apps/web run build
```
