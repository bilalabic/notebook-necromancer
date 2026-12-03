# Sandbox image: one build per paper Python version (--build-arg PAPER_PYTHON=3.x).
# Build context: services/sandbox. Tools live in /opt/necro; the paper's Python lives in /opt/python.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=ghcr.io/astral-sh/uv@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb /uv /usr/local/bin/uv

ARG PAPER_PYTHON=3.12

ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY tool-requirements.lock /tmp/tool-requirements.lock
RUN uv venv /opt/necro \
    && uv pip install --python /opt/necro/bin/python --require-hashes --no-deps \
        -r /tmp/tool-requirements.lock \
    && uv python install "${PAPER_PYTHON}" \
    && rm /tmp/tool-requirements.lock

COPY necro_sandbox/ /opt/necro_pkg/necro_sandbox/

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin necro \
    && chmod -R a+rX /opt

ENV PYTHONPATH=/opt/necro_pkg

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/opt/necro/bin/python", "-m", "necro_sandbox.run"]