---
inclusion: always
---

# Repo structure and module boundaries

## Layout

```
notebook-necromancer/
├── .kiro/               # Kiro: steering, specs, hooks, agents, settings. Always committed.
├── apps/web/            # Next.js panel: sign-in, targets, pulse board, report, run timeline, badge
├── services/worker/     # Python engine: queue consumer and pipeline stages
├── services/sandbox/    # Sandbox Docker images and execution policy
├── packages/necromancer-mcp/  # MCP server for external sources
├── recipes/             # Open recipe library, one YAML file per recipe
├── supabase/            # Schema, migrations, database roles and policies
├── demo/                # Demo papers and recorded runs
├── scripts/             # Python helper scripts for hooks and CI (python scripts/<name>.py)
├── docs/                # product, roadmap, architecture, Kiro write-up, disclosure
├── docker-compose.yml   # Engine: worker + sandbox image
└── pyproject.toml       # Repo-level dev tools and shared ruff/mypy settings
```

Each spec under `.kiro/specs/<name>/` owns one area; code for that area lives in the matching module.

| Spec | Lives in |
| --- | --- |
| worker-foundation | `services/worker` (`core`: settings, HTTP policy, cache, database roles and migrations runner, blob store, stage contract) |
| resolver | `services/worker` (resolver stage, Kaggle and Colab adapters) |
| link-pulse | `services/worker` (link pulse stage) |
| code-pulse | `services/worker` (environment, cache, execution) and `services/sandbox` |
| repair-loop | `services/worker` (signature, recipes, repair agent, cell protection) and `recipes/` |
| verifier | `services/worker` (claims, mapping, comparison, cheat check) |
| reports | `services/worker` (report JSON, diff, PDF) |
| web-panel | `apps/web` and `supabase/` |
| scheduler-events | `services/worker` (event trigger, missed jobs) |
| necromancer-mcp | `packages/necromancer-mcp` |

Exact package and module names are set in each spec's `design.md`.

## Boundaries

- **Pipeline stages talk through the database,** not through each other's internals. Each run is a state machine (`queued → resolving → link check → building environment → running → repairing → verifying → reported`); every stage writes its own record and can resume.
- **The repairer and the verifier are separate.** Repair code never imports verifier code and never queries `claims`. Only the verifier reads `claims`. This is also enforced by database permissions: the repairer's role has no privileges on `claims`.
- **Model calls go only through the model adapter.** No other module imports a provider SDK.
- **Sandbox runs go only through the code-pulse sandbox runner.** No other module starts containers.
- **External sources** (Wayback, Software Heritage, Zenodo, arXiv, OpenAlex) are implemented once. Whether the worker imports them from `packages/necromancer-mcp` as a library or calls the MCP server is decided in the necromancer-mcp design.
- **The web panel** reads and writes Supabase and enqueues jobs; it never runs engine code itself.
- **`scripts/`** holds dev and CI helpers only. Product code never imports from it.
- **Recipes** are data (YAML), validated against a schema. Recipe code paths never contain paper-specific values.

## Naming

- Python: packages and modules `snake_case`, classes `PascalCase`, tests in `<project>/tests/test_<module>.py`.
- TypeScript: components `PascalCase.tsx`, routes follow App Router conventions, utilities `kebab-case.ts`.
- Database: tables and columns `snake_case`, plural table names (`users`, `targets`, `papers`, `artifacts`, `runs`, `findings`, `claims`, `recipes`, `reports`).
- Specs: `.kiro/specs/<spec-name>/{requirements,design,tasks}.md`; requirement IDs `R1`, `R2`, ... per spec.
