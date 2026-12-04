# Sandbox image: one build per paper Python version (--build-arg PAPER_PYTHON=3.x).
# Build context: services/sandbox. Tools live in /opt/necro; the paper's Python lives in /opt/python.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Minimal native build toolchain for scientific Python sdists that lack prebuilt wheels
# (especially older pins on linux/arm64 such as xgboost/scipy/shap). Placed before
# PAPER_PYTHON so all sandbox tags share this layer; introduces no suid/sgid binaries.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        g++ \
        make \
        libc6-dev \
        libgomp1 \
        cmake \
        pkg-config \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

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

# No ENTRYPOINT: every container's Cmd defines its process (`uv ...` for installs, `python -m
# necro_sandbox.run` for notebooks). `python` is the tool venv, `uv` is /usr/local/bin/uv, and the
# paper's environment is reached by absolute path (/env/bin/python), never through PATH.
# UV_PYTHON_DOWNLOADS=never keeps `uv venv` offline: only the Python installed above is used.
ENV PATH=/opt/necro/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONPATH=/opt/necro_pkg \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

USER 10001:10001
WORKDIR /work