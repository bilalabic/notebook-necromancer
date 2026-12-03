# Docker socket gate: allows only container create, start, wait, logs and remove.
# Build context: services/sandbox. Pass DOCKER_GID = the group id of the host docker socket.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG DOCKER_GID=999

RUN groupadd --gid "${DOCKER_GID}" dockersock \
    && useradd --uid 10001 --gid dockersock --no-create-home --shell /usr/sbin/nologin gate

WORKDIR /app
COPY gate/ /app/gate/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NECRO_GATE_BIND=0.0.0.0 \
    NECRO_GATE_PORT=2375

USER gate:dockersock
EXPOSE 2375
CMD ["python", "-m", "gate.necro_gate"]
