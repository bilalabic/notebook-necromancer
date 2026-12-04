# Contributing

Notebook Necromancer is built from Kiro specs. Read these before you change anything:

- `.kiro/steering/necro-rules.md`: the seven invariants. They are never relaxed, not even to make a run green.
- `.kiro/steering/tech.md`: the stack, the commands and the code style.
- `.kiro/steering/structure.md`: which module owns what.
- `docs/product.md`: what the product does and what it never does.

## Set up

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 24, and Docker for the sandbox and the compose stack. From the repository root:

```bash
uv sync
python scripts/verify.py
```

`verify.py` runs the lint, format, type and test checks of every Python project, plus lint and build for `apps/web`. CI runs the same command. Also run `python scripts/check_kiro_dir.py` and `python scripts/check_line_endings.py`.

## Pull requests

- Branch from `main` and open a pull request. Do not push to `main`.
- Use a Conventional Commit title, for example `fix(link-pulse): retry a dead Zenodo link once`. Pull requests are squash-merged.
- Keep a change to one concern, with a test that fails without it.
- Do not add a dependency with an open version range. Pin it in the lock file.
- Use LF line endings. `.gitattributes` enforces them.
- Never commit a real `.env`, a key, or a value taken from a paper's results.

## Reporting a bug

Open an issue with the paper or notebook involved, the run id if you have one, and what you expected. For a security problem, follow [SECURITY.md](SECURITY.md) instead.