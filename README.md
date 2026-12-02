# Notebook Necromancer

[![CI](https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml/badge.svg)](https://github.com/bilalabic/notebook-necromancer/actions/workflows/ci.yml)
<!-- Placeholder: swap in the Necromancer reproducibility badge once the badge endpoint exists. -->

Notebook Necromancer watches the code and data links behind scientific papers, repairs notebooks that stopped running inside a sandbox, and reports only the fixes that were tried and proven to work.

## Setup

Prerequisites: Git, Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12 and Node.js 24.

```powershell
git clone https://github.com/bilalabic/notebook-necromancer.git
cd notebook-necromancer
Copy-Item .env.example .env   # fill in the keys you need
uv sync                       # repo dev tools: ruff, mypy, pytest, Hypothesis
docker compose up --build     # engine: worker + sandbox image
```

The engine services and the web panel (`apps/web`) are built from the specs under `.kiro/specs/`; until they land, `docker compose up` has nothing to build.

## Architecture

See [docs/architecture.md](docs/architecture.md). Product brief: [docs/product.md](docs/product.md). Setup and roadmap: [docs/roadmap.md](docs/roadmap.md).

## License

[Apache-2.0](LICENSE)
