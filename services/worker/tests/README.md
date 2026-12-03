# Worker tests

Run from the repo root: `uv run --locked --directory services/worker pytest`.

Tests marked `db` need `NECRO_TEST_DATABASE_URL`. Tests marked `docker` need the compose test
stack and skip unless `NECRO_DOCKER_TESTS=1` is set; the default run and `scripts/verify.py`
never set it.

## Docker tests

The `docker` tests start real sandbox containers through the gate. They do not build or start
anything themselves.

CI runs them in the separate `docker-tests` job: it builds the sandbox image
(`docker compose build sandbox`), starts the gate and egress services
(`docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build gate egress`),
runs `pytest -m docker`, and always ends with `docker compose ... down -v`.

Local run from the repo root (PowerShell):

```powershell
docker compose build sandbox
docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build gate egress
$env:NECRO_DOCKER_TESTS = "1"; $env:NECRO_GATE_URL = "http://127.0.0.1:2376"
uv run --locked --directory services/worker pytest -m docker
docker compose -f docker-compose.yml -f docker-compose.test.yml down -v
```

A module-level check skips the tests with a message when `NECRO_GATE_URL` is unset or the gate
does not answer `/_ping`.
