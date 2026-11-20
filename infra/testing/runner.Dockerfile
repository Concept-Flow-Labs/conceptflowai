ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER 0:0
WORKDIR /harness
COPY pyproject.toml uv.lock README.md LICENSE alembic.ini hatch_build.py ./
COPY src ./src
COPY tests ./tests
COPY migrations ./migrations
COPY packages ./packages
COPY infra ./infra
# This context is staged from an explicit allowlist; it contains no local env,
# credentials, Git metadata, host virtualenv, browser dependencies or Docker socket.
RUN apt-get update \
    && apt-get install -y --no-install-recommends procps \
    && rm -rf /var/lib/apt/lists/* \
    && command -v ps >/dev/null \
    && mkdir -p apps/web \
    && cp -R /app/web apps/web/dist \
    && uv sync --locked --group dev --no-editable \
    && mkdir /evidence && chown -R 10001:10001 /harness /evidence
ENV PATH="/harness/.venv/bin:/usr/local/bin:/usr/bin:/bin" HOME="/tmp" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["/harness/.venv/bin/python", "/harness/infra/testing/runner.py"]
