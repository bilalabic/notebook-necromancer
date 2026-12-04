# Disclosure: tools used besides Kiro

- `docs/product.md` and `docs/roadmap.md` were drafted with Claude.
- Google Stitch: web panel screen designs and the design system behind DESIGN.md (project 4829088655282585398).
- necromancer-crew vendors the third-party skill `frontend-design` from anthropics/skills (commit 6e83444ffacecd38b93d1be8381967de84a427f6, Apache-2.0). Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `web-design-guidelines` from vercel-labs/agent-skills (commit 5a37a6329fbad3666c3207392a6a7c0110e92efb, MIT as declared in that repository's README). It bundles a snapshot of `command.md` from vercel-labs/web-interface-guidelines (commit 434b7f91364665f2f733b310ec54809bf8f37937, MIT). Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `impeccable` from pbakaus/impeccable (commit 85c3eeb74b44bf31aa9a3e88f29d92eb166b41c1, Apache-2.0), without its `scripts/` folder. Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `hallmark` from Nutlope/hallmark (commit 04977e15f3dfd6ee4b74c887dac3eb52665d6c92, MIT), without its hook and installer scripts. Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `motion-animate` (upstream name `animate`) from motiondivision/ai-kit (commit 293de53a125d2f1626a5a315fe33d99b0b5349a6, MIT as declared by the Motion team). Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `beautify-github-readme` from oil-oil/beautify-github-readme (commit 44492582b4ef6ce050c285bd58bef64a20a67945, MIT). Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `good-readme` from adewale/good-readme (commit 17c42e29537ab9316339b73d57cbc74316cf01bd, MIT). Only its frontmatter was adapted for Kiro Crew.
- necromancer-crew vendors the third-party skill `diagram-design` from cathrynlavery/diagram-design (commit 8a6398c954b61fd98e0a7cfbd4f384ec10e1b7d6, MIT), without scripts/report_issue.py. Only its frontmatter was adapted for Kiro Crew.
- The README banners, social preview cards, diagrams and README copy of both repositories were drafted with Kiro (Claude Sonnet 5.5) using the vendored beautify-github-readme, good-readme, diagram-design, frontend-design and hallmark skills; diagram HTML sources are in docs/assets/diagrams/. The demo GIF and screenshots were captured from apps/web with Playwright by Kiro (Claude Haiku 5.5).
- From 2026-12-03 23:50 (Istanbul time, UTC+03:00), development continued with Claude Code (Anthropic) after the Kiro Crew credits ran out. Claude Code follows the steering files, specs and task plans that Kiro created earlier (`CLAUDE.md` points to them), and keeps the same orchestration: one integration branch per plan, one review per plan at landing, one squash commit per plan on `main`. Plans finished this way:
  - repair-loop, part 1 (36 steps: the repair loop, model adapter and recipes), landed in PR 13.
  - scheduler-events (45 steps: the job queue, worker, router, intake and confidential cleanup), landed in PR 17.
  - Standalone fix: the database and blob store settings work with the Supavisor pooler and Supabase Storage (`core/db.py`, `core/blobstore.py`).
