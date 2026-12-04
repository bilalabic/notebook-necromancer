<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/banner-static.svg">
    <img src="docs/assets/banner.svg" width="100%" alt="Notebook Necromancer: tests the code behind scientific papers and repairs what breaks. A pen line on graph paper runs flat across failed checks, lifts, then beats again in green beside an illustrative specimen tag.">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-4a4033?labelColor=1e1913"></a>
  <a href="https://notebook-necromancer.vercel.app"><img alt="Live Panel: notebook-necromancer.vercel.app" src="https://img.shields.io/badge/Live%20Panel-notebook--necromancer.vercel.app-86cdb4?labelColor=1e1913"></a>
  <a href="docs/product.md"><img alt="Kiroween 2026: Resurrection" src="https://img.shields.io/badge/Kiroween%202026-Resurrection-4a4033?labelColor=1e1913"></a>
  <a href="https://github.com/bilalabic/necromancer-crew"><img alt="Kiro Crew: necromancer-crew" src="https://img.shields.io/badge/Kiro%20Crew-necromancer--crew-cfa85f?labelColor=1e1913"></a>
</p>

Research code dies quietly. Links rot, packages move on, and a notebook that ran on the day a paper was published stops running with nobody noticing. **Notebook Necromancer** keeps watching the code and data behind scientific papers after publication, rebuilds publication-date environments in a locked-down sandbox, repairs broken plumbing without touching the science, and reports only fixes it tried and proved. When data is truly gone, it says so instead of guessing.

Built for journal editors verifying submissions, lab teams and institutional repositories monitoring groups of papers, and researchers checking whether a paper's code still runs before building on it.

**Live panel:** [notebook-necromancer.vercel.app](https://notebook-necromancer.vercel.app) · **Companion Kiro Crew repo:** [bilalabic/necromancer-crew](https://github.com/bilalabic/necromancer-crew) · **Architecture:** [docs/architecture.md](docs/architecture.md) · **Judge tour:** [`/.kiro`](#quick-tour-for-judges-where-to-start-in-kiro)

## Quick tour for judges (where to start in `/.kiro`)

All **72** files under `/.kiro` are tracked in git and enforced by CI (`python scripts/check_kiro_dir.py`).

| Directory | Contents | Where to look |
| --- | --- | --- |
| `.kiro/steering/` | **6** steering files: product brief, seven non-negotiable invariants, stack, boundaries, `DESIGN.md` rules, Kiroween rules | [necro-rules.md](.kiro/steering/necro-rules.md), [kiroween.md](.kiro/steering/kiroween.md) |
| `.kiro/specs/` | **10** specs (**177** requirements, **1,057** EARS `SHALL` criteria, **302** tasks, **4,526** lines of `design.md`, **12** `tasks*.yaml` plans) | [code-pulse](.kiro/specs/code-pulse/), [repair-loop](.kiro/specs/repair-loop/), [verifier](.kiro/specs/verifier/) |
| `.kiro/agents/` | **7** custom least-privilege agents (`pm`, `architect`, `builder`, `reviewer`, `tester`, `scout`, `designer`) | [necro-reviewer.json](.kiro/agents/necro-reviewer.json) |
| `.kiro/hooks/` | **5** IDE hooks: `claims` isolation guard, Python lint on save, task smoke tests, architecture doc updater, recipe validator | [guard-claims-access.json](.kiro/hooks/guard-claims-access.json) |
| `.kiro/settings/` | CLI reasoning defaults and MCP server configuration | [cli.json](.kiro/settings/cli.json), [mcp.json](.kiro/settings/mcp.json) |
| `necromancer-crew` | Synced agents, fail-closed `necro-guard` hook (**10,471** calls screened), **11** skills, night-shift & DAG write-up | [bilalabic/necromancer-crew](https://github.com/bilalabic/necromancer-crew) |

## See it

![Live panel walkthrough: the home page counters, the public pulse board, a paper page with its gold specimen tag and pulse history, and the inline report.](docs/assets/demo.gif)

![Live landing page and public pulse board backed by Supabase RPCs, showing paper intake input, live counters, and monitored papers with their condition labels and pulse traces.](docs/assets/board.png)

| Specimen tag and pulse history | Inline run report and claim table |
| --- | --- |
| ![A paper page on the live panel showing the gold specimen tag with its derived accession number and the PulseHistory trace over check dates.](docs/assets/paper-pulse.png) | ![The live inline report showing a finding card, extracted claims with verification statuses, and the run timeline.](docs/assets/report.png) |

Captures above are from the live deployment at [notebook-necromancer.vercel.app](https://notebook-necromancer.vercel.app), reading live Supabase and AWS EC2 worker state (`docs/assets/banner.svg` at the top uses an illustrative specimen tag). No paper's scientific result numbers are fabricated.

## How it works

Add a paper, a person, or an institution, pick how often to check, and pick where to be notified. The engine then runs one pipeline per paper.

![Six stages in order: resolver, link-pulse, code-pulse, repair-loop, verifier and reports. scheduler-events frames them as the queue, schedules and run state. necromancer-mcp feeds the first two with archive and bibliographic data.](docs/assets/pipeline.svg)

- **resolver** turns a paper, person, institution, sub-unit, notebook, or journal submission into papers with metadata, authorships, code and data links, and stored paper text. Deterministic code with no model calls.
- **link-pulse** checks every link and classifies it as alive, dead, recovered, or could not check, searching the Wayback Machine, Zenodo, Software Heritage, and figshare for dead links.
- **code-pulse** fetches code as of the publication date, builds a time-machine environment (`uv --exclude-newer`), and runs notebooks in a network-off Docker sandbox at four levels: `0` static check, `1` smoke test, `2` critical cells, `3` full replication.
- **repair-loop** tries known recipes first, then deterministic rules, then a blind repair agent with two tools. Every candidate fix runs in the sandbox before it can be reported.
- **verifier** extracts claims from the paper, maps each claim to its producing cell, and compares numbers with decimal arithmetic and stated tolerances. A model is used only for claim extraction, mapping fallback, figures, and qualitative claims.
- **reports** builds an immutable report from a finished run: schema-checked JSON, diff against the previous report, finding cards, PDF, SVG badge data, and Slack, Discord, or Telegram notifications.
- **scheduler-events** provides the PostgreSQL job queue (`FOR UPDATE SKIP LOCKED`), run state machine, retries, per-target schedules, ecosystem event triggers, and confidential journal submission intake.
- **necromancer-mcp** provides read-only clients for Wayback Machine, Software Heritage, Zenodo, arXiv, and OpenAlex, both as a worker library and as a local stdio MCP server.
- **web-panel** is the Next.js panel on Supabase: landing page, public pulse board, paper pages, inline reports, target intake, and removal requests.

Each part has a spec in `.kiro/specs/<name>/` with EARS requirements, a design, and a task plan. All ten spec designs are collected in [docs/architecture.md](docs/architecture.md), the system diagram is [docs/assets/architecture.png](docs/assets/architecture.png), and the product brief is [docs/product.md](docs/product.md).

**Current shipped state (2026-12-04):** All **10 of 10** feature plans (`worker-foundation`, `resolver`, `link-pulse`, `code-pulse`, `repair-loop`, `verifier`, `reports`, `scheduler-events`, `necromancer-mcp`, `web-panel`) are landed on `main` (**274/274** DAG steps, **38** merged PRs) and deployed live across Vercel ([notebook-necromancer.vercel.app](https://notebook-necromancer.vercel.app)), hosted Supabase (**7** least-privilege `necro_*` roles, strict RLS, **3** private S3 buckets), and AWS EC2 (`t4g.large` arm64, **6/6** permanent services running, **5/5** multi-arch GHCR sandbox images `py3.8`–`py3.12`). All **9** curated demo papers completed a clean end-to-end live run in **8m 53s** (**9/9** reported with PDFs and badges, **154** claims extracted, **0** false `Reproducible` badges; full telemetry in [docs/deploy-status.md](docs/deploy-status.md)).

## Honest by design

Seven invariant rules ([.kiro/steering/necro-rules.md](.kiro/steering/necro-rules.md)) are enforced in code, database roles, hooks, and property-based tests, and are never relaxed for a demo or to make a run green ([docs/product.md](docs/product.md)):

- **Lost data is never replaced.** Missing files or links end the run as `data missing`. Nothing is generated or substituted, and no retry or override turns `data missing` into `replicated`. Archive recoveries record the new address in the report.
- **Plumbing, not science.** Cells are labeled `plumbing` or `scientific` before repair. Any diff touching a scientific cell is rejected and flagged as `needs the author's attention`.
- **Blind repair.** The repair agent never sees target numbers and has no database privileges on `verifier_private.claims`. The verifier scans repaired code for matching paper constants and rejects any it finds.
- **Measured, not guessed.** `replicated` comes from numeric comparison. Qualitative claims carry `"LLM assessment, low confidence"`, and a person makes the final call.
- **Critical cells, said plainly.** `Replicated on critical cells` covers only the cells behind the main results on full data within budget; over budget, claims are reported as `could not be checked` rather than sampled.
- **Hands off.** Necromancer never opens a pull request, pushes, or publishes copies of anyone's code. Reports present tested fixes; the decision stays with the authors.
- **Removal on request.** Every public paper page includes a one-click removal request. Confidential journal submissions are deleted after the run and never appear on the public board.

A run ends in one of four outcomes, mapped verbatim to five public labels (the fifth covers papers with no completed check yet):

| Run outcome | Public label |
| --- | --- |
| `working` | Reproducible |
| `repaired` | Reproducible with a tested fix |
| `data missing` | Code or data unavailable |
| `unrepairable` | Not automatically repairable |
| no completed check | Not checked yet |

Link states stay separate from these labels: `link dead` and `could not be checked` are distinct findings, and external service outages are reported explicitly.

## Quick start

Prerequisites: Git, [uv](https://docs.astral.sh/uv/), Python 3.12, Node.js 24, and Docker (for engine images and sandbox/database tests). Commands match on Windows (PowerShell) and Linux except the copy line.

```powershell
# Windows (PowerShell)
git clone https://github.com/bilalabic/notebook-necromancer.git
cd notebook-necromancer
Copy-Item .env.example .env   # fill in only the keys you need
uv sync                       # repo dev tools: ruff, mypy, pytest, Hypothesis
npm --prefix apps/web ci
python scripts/verify.py      # every Python and web check, matching CI
npm --prefix apps/web run dev # panel at http://localhost:3000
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

Live panel routes (`/`, `/explore`, `/p/[paperId]`, `/targets`) query Supabase (`NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` in `apps/web/.env.local`), while `/design` renders the component reference offline. `verify.py` skips tests requiring Postgres (`NECRO_TEST_DATABASE_URL`) or Docker (`NECRO_DOCKER_TESTS=1`) when unset. Run `docker compose up --build` to build the engine images, or `docker compose config` to validate the compose file without building.

### Configuration

<details>
<summary>Environment variables and Kiro MCP server setup</summary>

Every variable is listed empty in [.env.example](.env.example): model API keys and model names, Supabase, GitHub, Kaggle, ORCID, notification channels, and engine settings. Public and confidential model keys are separated so confidential journal submissions never fall back to the public key.

Kiro's MCP servers ([.kiro/settings/mcp.json](.kiro/settings/mcp.json)) expand `${VAR}` from Kiro's process environment rather than `.env`. Set these as user environment variables, restart Kiro, approve each name under Settings → *Mcp Approved Env Vars*, and set `"disabled"` to `false`:

| Variable | Used by |
| --- | --- |
| `GITHUB_TOKEN` | GitHub MCP |
| `KAGGLE_API_TOKEN` | Kaggle MCP |
| `STITCH_API_KEY` | Stitch MCP (Kiro only) |

</details>

### Deploy

[docs/deploy.md](docs/deploy.md) is the ordered runbook for Vercel, Supabase, and AWS EC2; [docs/deploy-status.md](docs/deploy-status.md) tracks the verified live production rollout and M5 run telemetry.

## Built with Kiro

The repository was built with Kiro, and `/.kiro` is the place to read first.

- **Steering** in `.kiro/steering/`: **6** files covering the product brief, seven invariant rules, tech stack, repository boundaries, `DESIGN.md` rules, and Kiroween rules, loaded into every session.
- **Specs** in `.kiro/specs/`: **10** specs, each with EARS requirements, a design, and a task plan — **177 top-level requirements**, **1,057 numbered EARS `SHALL` criteria**, **302 planned tasks**, and **4,526 lines** of `design.md`.
- **Custom agents** in `.kiro/agents/`: **7** least-privilege agents: `necro-pm`, `necro-architect`, `necro-builder`, `necro-reviewer` (read-only), `necro-tester`, `necro-scout`, and `necro-designer`.
- **Hooks** in `.kiro/hooks/`: **5** IDE hooks guarding `claims` access under `services/worker`, linting Python on save, running task smoke tests, rebuilding `docs/architecture.md`, and validating new recipes against their schema.
- **MCP servers** in `.kiro/settings/mcp.json`: GitHub (write tools disabled), Playwright, Kaggle, and Stitch, plus the product's own `necromancer-mcp` package.
- **Automated & property-based tests:** **5,564 tests** in this repository — **5,178** Python pytest tests (including **320 Hypothesis `@given`** across **103** files) and **386** Playwright web tests across **38** spec files (**262** unit + **124** E2E) — plus **318** pytest tests in `necromancer-crew` (**5,882 tests combined**).
- **Kiro Crew** drove the build through **12** `tasks*.yaml` plans (**274/274** DAG steps landed); the 7 synced agents, fail-closed `necro-guard` hook (**10,471** tool calls screened), **11** skills, and build write-up live in [bilalabic/necromancer-crew](https://github.com/bilalabic/necromancer-crew).

## License & Contributing

[Apache-2.0](LICENSE). Tools used besides Kiro are disclosed in [docs/disclosure.md](docs/disclosure.md). See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for contribution and vulnerability-reporting guidelines.

Made by Bilal Abiç at [Ilynt Labs](https://ilyntlabs.com).
