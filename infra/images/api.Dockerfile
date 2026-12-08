FROM ghcr.io/astral-sh/uv:0.9.11 AS uv
FROM node:22.15.0-bookworm-slim AS web-build

WORKDIR /app
RUN corepack enable && corepack prepare pnpm@10.11.0 --activate
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc LICENSE ./
COPY apps/web/package.json ./apps/web/package.json
COPY packages/workflow-schema/package.json ./packages/workflow-schema/package.json
RUN pnpm install --frozen-lockfile
COPY apps/web ./apps/web
COPY packages/workflow-schema ./packages/workflow-schema
COPY packages/node-manifests ./packages/node-manifests
COPY docs/contracts ./docs/contracts
COPY src/conceptflowai/connectors/assets/catalog.v1.json ./src/conceptflowai/connectors/assets/catalog.v1.json
RUN pnpm build:web

FROM python:3.13.18-slim-bookworm

COPY --from=uv /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    WEB_ASSETS_DIRECTORY=/app/web \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE hatch_build.py ./
COPY alembic.ini ./
COPY migrations ./migrations
COPY src ./src
COPY packages ./packages
COPY infra/compose/initdb/010-roles.sql ./infra/compose/initdb/010-roles.sql
COPY --from=web-build /app/apps/web/dist ./apps/web/dist
RUN uv sync --locked --no-dev --no-editable
COPY --from=web-build /app/apps/web/dist ./web

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3).close()"

CMD ["uvicorn", "conceptflowai.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
