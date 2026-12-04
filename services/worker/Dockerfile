FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && apt-get clean \
    && find /var/lib/apt/lists -type f -delete

WORKDIR /srv/services/worker
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY --from=necromancer_mcp . /srv/packages/necromancer-mcp
RUN uv sync --locked --no-dev

RUN groupadd --gid 10001 necro \
    && useradd --create-home --uid 10001 --gid 10001 necro \
    && mkdir -p /var/cache/necromancer-mcp /runs /envs /data \
    && chown -R necro:necro /srv /var/cache/necromancer-mcp /runs /envs /data
USER necro

ENV PATH="/srv/services/worker/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    NECRO_MCP_CACHE_DIR=/var/cache/necromancer-mcp

ENTRYPOINT ["python", "-m", "necromancer_worker"]
