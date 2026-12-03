<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/banner-static.svg">
    <img src="docs/assets/banner.svg" width="100%" alt="Notebook Necromancer: tests the code behind scientific papers and repairs what breaks. A pen line on graph paper runs flat across failed checks, lifts, then beats again in green beside an illustrative specimen tag.">
  </picture>
</p>

[![CI](https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml/badge.svg)](https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-4a4033?labelColor=1e1913)](LICENSE)
[![Kiroween 2026: Resurrection](https://img.shields.io/badge/Kiroween%202026-Resurrection-4a4033?labelColor=1e1913)](docs/product.md)

Research code dies quietly. Links rot, packages move on, and a notebook that ran on the day a paper was published stops running, usually with nobody noticing. Notebook Necromancer keeps watching the code and data behind a paper after publication. When something breaks, it tries to repair it inside a sandbox and reports only the fixes it tried and proved. When data is truly gone, it says so instead of guessing.

It is for journal editors who want a reproducibility report for each submission, lab teams and institutional repositories that look after many papers, and researchers who want to know whether a paper's code still runs before they build on it.

## See it

![The panel in motion: the public board, then a paper page with its pulse history, then the report with a tested fix.](docs/assets/demo.gif)

![The public board: counters, filters and one row per paper with its label and pulse line.](docs/assets/board.png)

| Pulse history of one paper | A tested fix in its report |
| --- | --- |
| ![A pen line with one tick per check where the notebook did not run, a lifted pen where a check did not finish, and a beat after a tested fix.](docs/assets/paper-pulse.png) | ![The report's tested fix shown as a diff, marked as tried in the sandbox and not applied to the authors' repository.](docs/assets/report-fix.png) |

The demo data is illustrative. The nine papers are real and their metadata is real, but the check histories and reports on these screens are fixtures made for the demo ([DESIGN.md](DESIGN.md), section 10). No paper's result numbers appear anywhere.

## How it works

Add a paper, a person or an institution, pick how often to check, and pick where to be notified. The engine then runs one pipeline per paper.

![Six stages in order: resolver, link-pulse, code-pulse, repair-loop, verifier and reports. scheduler-events frames them as the queue, schedules and run state. necromancer-mcp feeds the first two with archive and bibliographic data.](docs/assets/pipeline.svg)

- **resolver** turns a paper, person, institution, sub-unit, notebook or journal submission into papers with metadata, authorships, code and data links, and the stored paper text. It is deterministic code and calls no model.
- **link-pulse** checks every link and classifies it as alive, dead, recovered or could not check. For a dead link it searches the Wayback Machine, Zenodo, Software Heritage and figshare.
- **code-pulse** fetches the code as of the publication date, builds an environment with no package newer than that date, and runs the notebooks in a locked-down Docker sandbox at four levels: 0 static check, 1 smoke test, 2 critical cells, 3 full replication.
- **repair-loop** tries known recipes first, then deterministic rules, then a repair agent with two tools. Every candidate fix runs in the sandbox before it can be reported.
- **verifier** extracts the paper's claims, maps each one to the cell that produces it, and compares numbers with decimal arithmetic and stated tolerances. A model is used only for claim extraction, the mapping fallback, figures and qualitative claims.
- **reports** builds an immutable report from a finished run: a JSON file checked against a schema, a diff against the previous report, one card per finding, a PDF, badge data, and notifications to Slack, Discord or Telegram.
- **scheduler-events** is the engine's spine: a Postgres job table consumed with `FOR UPDATE SKIP LOCKED`, the run state machine, retries, per-target schedules, the ecosystem event trigger and journal submission intake.
- **necromancer-mcp** holds read-only clients for the Wayback Machine, Software Heritage, Zenodo, arXiv and OpenAlex, as a library the worker imports and as a local stdio MCP server for Kiro.
- **web-panel** is the Next.js panel on Supabase: the public board, paper pages, reports and the form for adding targets.

Each part has a spec in `.kiro/specs/<name>/` with EARS requirements, a design and a task plan. The per-spec designs are collected in [docs/architecture.md](docs/architecture.md), the whole system is drawn in [docs/assets/architecture.png](docs/assets/architecture.png), and the product brief is [docs/product.md](docs/product.md).

Status on 2026-12-03: `main` has the worker foundation, the resolver, code-pulse with its sandbox, necromancer-mcp, and the panel screens running on fixtures. The other stages are specified and being built; [docs/roadmap.md](docs/roadmap.md) is the plan.

## Honest by design

A reproducibility report is only useful if it can be trusted. Seven invariant rules ([necro-rules.md](.kiro/steering/necro-rules.md)) are enforced in code, covered by tests and checked in review, and are never relaxed, not for a demo and not to make a run green. The product brief ([docs/product.md](docs/product.md)) adds the rest of what follows.

- **Lost data is never replaced.** If a file or link is truly gone, the run ends as data missing. Nothing is generated, imputed or swapped for a similar dataset, and no later run, retry or manual override turns data missing into replicated. Recovering the original from an archive is allowed, and the new address goes into the report.
- **Plumbing, not science.** Cells are labeled plumbing or scientific before any repair. Only plumbing is repaired: versions, imports, paths, platform calls, cell order, hardware fallbacks. A fix that touches a scientific cell is rejected and reported as needing the author's attention.
- **Blind repair.** The repair agent never sees the paper's target numbers and has no database privileges on the `claims` table. The verifier scans repaired code for constants that match the paper's values and rejects any it finds.
- **Measured, not guessed.** Replicated comes from a measurement. Qualitative claims are marked "LLM assessment, low confidence", and a person makes the final call.
- **Critical cells, said plainly.** Replicated on critical cells means the cells behind the main results ran on the full data and matched. The rest of the notebook was not run, and the report says so. Level 2 never falls back to a sample: over its budget, claims are reported as could not be checked.
- **Hands off.** It never opens a pull request, pushes, or publishes a copy of anyone's code. The report carries the tried fixes, and the decision stays with the authors.
- **Removal on request.** Every public paper page has a one-click removal request. Confidential journal submissions are deleted after the run, are seen only by the editor, and never appear on the public board.

A run ends in one of four outcomes. The board shows one of five public labels, shown verbatim; the fifth is for papers with no completed check yet.

| Run outcome | Public label |
| --- | --- |
| working | Reproducible |
| repaired | Reproducible with a tested fix |
| data missing | Code or data unavailable |
| unrepairable | Not automatically repairable |
| no completed check | Not checked yet |

Link states are kept apart from these labels: a link that is dead and a link that could not be checked are different findings, and an outage of an external service is reported as one.

## Quick start

You need Git, [uv](https://docs.astral.sh/uv/), Python 3.12, Node.js 24 and, for the engine images, Docker. The commands are the same on Windows (PowerShell) and Linux except the copy line.

```powershell
# Windows (PowerShell)
git clone https://github.com/bilalabic/notebook-necromancer.git
cd notebook-necromancer
Copy-Item .env.example .env   # fill in only the keys you need
uv sync                       # repo dev tools: ruff, mypy, pytest, Hypothesis
npm --prefix apps/web ci
python scripts/verify.py      # every Python and web check, the same command CI runs
npm --prefix apps/web run dev # panel at http://localhost:3000 (redirects to /explore)
```

```bash
# Linux
git clone https://github.com/bilalabic/notebook-necromancer.git
cd notebook-necromancer
cp .env.example .env          # fill in only the keys you need
uv sync
npm --prefix apps/web ci
python scripts/verify.py
npm --prefix apps/web run dev
```

The panel reads fixtures, so it needs no keys. `verify.py` skips tests that need a Postgres (`NECRO_TEST_DATABASE_URL`) or Docker (`NECRO_DOCKER_TESTS=1`) when those are not set. To build the engine images, run `docker compose up --build`; `docker compose config` validates the file without building.

### Configuration

Every variable is listed, empty, in [.env.example](.env.example): the OpenAI keys and model names, Supabase, GitHub, Kaggle, ORCID, the notification channels and the engine's own settings. The public and the private OpenAI key are separate on purpose: a confidential job never falls back to the public one.

Kiro's MCP servers (`.kiro/settings/mcp.json`) expand `${VAR}` from the environment Kiro runs in, not from `.env`. Set these as user environment variables, restart Kiro, approve each name under Settings, "Mcp Approved Env Vars", then set that server's `"disabled"` to `false`.

| Variable | Used by |
| --- | --- |
| `GITHUB_TOKEN` | GitHub MCP |
| `KAGGLE_API_TOKEN` | Kaggle MCP |
| `STITCH_API_KEY` | Stitch MCP (Kiro only) |

### Deploy

[docs/deploy.md](docs/deploy.md) is the ordered runbook for the panel on Vercel, the database on Supabase and the engine on an AWS EC2 instance.

## Built with Kiro

The repository was built with Kiro, and `/.kiro` is the part to read first.

- **Steering** in `.kiro/steering/`: the product brief, the seven invariant rules, the tech stack, the repo structure, the design rules and the Kiroween rules, loaded into every session.
- **Specs** in `.kiro/specs/`: ten, each with EARS requirements, a design and a task plan. {{REQUIREMENTS}} requirements in total.
- **Custom agents** in `.kiro/agents/`: seven, each with its own model and permission rules. `necro-pm` plans, `necro-architect` writes specs, `necro-builder` implements one step at a time, `necro-reviewer` checks diffs against the invariants and is read-only, `necro-tester` writes tests, `necro-scout` finds demo papers, and `necro-designer` builds the panel screens.
- **Hooks** in `.kiro/hooks/`: five. They guard the `claims` table rule on every save under `services/worker`, lint Python on save, run the related tests when a spec task finishes, rebuild `docs/architecture.md` when a design changes, and validate every new recipe against its schema.
- **MCP servers** in `.kiro/settings/mcp.json`: GitHub with its write tools disabled, Playwright, Kaggle and Stitch, with Supabase prepared but off. The product also ships its own, `necromancer-mcp`.
- **Property-based tests** with Hypothesis pin the rules that suit them, such as never touching scientific cells and never turning data missing into replicated, alongside parsers and state machines. {{TESTS}} tests in total.
- **Kiro Crew** ran the build: each spec has a Crew Task Runner plan, and the agents, guard hook and skills are in a second repository, [necromancer-crew](https://github.com/bilalabic/necromancer-crew).

## License

[Apache-2.0](LICENSE). Tools used besides Kiro are disclosed in [docs/disclosure.md](docs/disclosure.md).

Made by Bilal Abiç at [Ilynt Labs](https://ilyntlabs.com).
