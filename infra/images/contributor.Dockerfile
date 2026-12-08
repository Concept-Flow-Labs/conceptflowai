FROM ghcr.io/astral-sh/uv:0.9.11 AS uv
FROM node:22.15.0-bookworm-slim AS node
FROM docker:28.5.2-cli AS docker-cli
FROM python:3.13.18-slim-bookworm AS toolchain

COPY --from=uv /uv /usr/local/bin/uv
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/corepack /usr/local/lib/node_modules/corepack
RUN ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
    && corepack enable pnpm \
    && apt-get update \
    && apt-get install -y --no-install-recommends make procps \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 /workspace /home/contributor

WORKDIR /workspace
ENV HOME=/home/contributor \
    PATH=/workspace/.venv/bin:$PATH \
    PYTHONPATH=/workspace/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never
USER 10001:10001

COPY --chown=10001:10001 pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-install-project --no-cache
COPY --chown=10001:10001 package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc ./
COPY --chown=10001:10001 apps/web/package.json ./apps/web/
COPY --chown=10001:10001 packages/workflow-schema/package.json ./packages/workflow-schema/
RUN pnpm install --frozen-lockfile && rm -rf .cache/pnpm
COPY --chown=10001:10001 Makefile README.md LICENSE alembic.ini hatch_build.py ./
COPY --chown=10001:10001 src ./src
COPY --chown=10001:10001 migrations ./migrations
COPY --chown=10001:10001 packages ./packages
COPY --chown=10001:10001 apps/web ./apps/web
COPY --chown=10001:10001 docs/contracts ./docs/contracts
COPY --chown=10001:10001 infra ./infra

FROM toolchain AS broker
USER root
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
