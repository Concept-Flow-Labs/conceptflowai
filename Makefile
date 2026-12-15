UV ?= uv
PNPM ?= $(if $(shell command -v corepack 2>/dev/null),corepack pnpm,pnpm)
DOCKER ?= docker
API_PORT ?= 8000
NATIVE_API_PORT ?= 8001
NATIVE_WEB_PORT ?= 8000
NATIVE_HOME ?= $(CURDIR)/.conceptflowai
ENV_SERVICES ?= api migrations artifacts runtime
SANDBOX_IMAGE_TAG ?= conceptflowai-python:local-v1
SANDBOX_DIRECTORY ?= /tmp/cfa-python-$(shell id -u)
SANDBOX_DOCKER_HOST ?= unix:///var/run/docker.sock
SANDBOX_DOCKER_BINARY ?= $(shell command -v $(DOCKER))
COMPOSE = $(DOCKER) compose -f infra/compose/development.yml
UV_CACHE_DIR ?= $(CURDIR)/.cache/uv
UV_PYTHON_INSTALL_DIR ?= $(CURDIR)/.cache/uv/python
export UV_CACHE_DIR UV_PYTHON_INSTALL_DIR

.PHONY: connection-worker connection-once help bootstrap bootstrap-python bootstrap-node env-init dev-up identity-up objectstore-up dev-down db-roles migrate dev-api dev-web check-web build-web artifact-worker artifact-scan-once artifacts-cleanup runtime-worker runtime-once runtime-reconcile runtime-dispatch planning-worker planning-once planning-reconcile planning-purge delivery-worker delivery-once delivery-reconcile lint format typecheck test test-unit test-contracts test-js-contracts test-integration test-oidc generate-contracts check-contract-drift check build compose-check
.PHONY: scheduler-setup scheduler-worker scheduler-once
.PHONY: python-sandbox-build python-sandbox-broker
.PHONY: plan-integration-isolated test-integration-isolated test-integration-harness
.PHONY: operations-help test-docs
.PHONY: package standalone native-init native-backend native-web help-dev
.PHONY: backup-check restore-drill
RESTORE_ARGS ?=

help:
	@printf '%s\n' \
	  'Start the installed app: conceptflowai start' \
	  'First-time setup requires DATABASE_URL in .env and conceptflowai init-db.' \
	  'Keep the terminal open while you use the browser. Press Ctrl+C to stop.' \
	  'For installation and your first workflow, see README.md.' \
	  'For contributor build and test commands, run make help-dev.'

help-dev:
	@printf '%s\n' \
	  'bootstrap         Install locked Python and Node dependencies' \
	  'env-init          Create missing integration fixture role env files; preserve existing files (ENV_SERVICES selects services)' \
	  'dev-up/dev-down   Start/stop PostgreSQL, Redis and private object storage; retain data' \
	  'objectstore-up    Start and provision the versioned private object store' \
	  'identity-up       Start dependencies and the optional local Keycloak provider' \
	  'db-roles          Provision the restricted local application database role' \
	  'migrate           Apply migrations with the separate migration principal' \
	  'dev-api           Start the development API on localhost:8000' \
	  'dev-web           Start the browser app on 8000; API uses API_PORT=8001' \
	  'check-web         Check browser lint/types/tests and API-type drift' \
	  'build-web         Build the production browser assets' \
	  'package           Build the complete pip-installable wheel and source archive' \
	  'standalone        Start the native local app after build-web and database setup' \
	  'native-init       Prepare the PostgreSQL database from DATABASE_URL in .env' \
	  'native-backend    Start the native API and workers with source reload' \
	  'native-web        Start Vite for the native backend in a second terminal' \
	  'artifact-worker   Run the separate artifact validation worker' \
	  'artifact-scan-once Process one pending artifact validation job' \
	  'artifacts-cleanup Expire metadata and collect eligible orphan object versions' \
	  'runtime-worker   Run the separate durable workflow runtime worker' \
	  'runtime-once     Process one eligible runtime step' \
	  'runtime-reconcile Recover expired leases, cancellations and missed wakeups' \
	  'runtime-dispatch Dispatch pending identifier-only outbox wakeups' \
	  'python-sandbox-build Build the separately reviewed local Python runner image' \
	  'python-sandbox-broker Start the isolated runner; requires immutable SANDBOX_IMAGE_ID' \
	  'scheduler-setup Generate private credentials for the two restricted local scheduler roles' \
	  'scheduler-worker Admit scheduled JSON workflows' \
	  'scheduler-once  Process one bounded due-binding batch' \
	  'connection-worker/connection-once Import reviewed read-only mailbox sources' \
	  'connector-describe Print public adapter implementation/catalog pins without loading secrets' \
	  'connector-broker Start the optional scoped OAuth/provider credential broker' \
	  'operations-help  Inspect the explicit local erasure operator commands' \
	  'planning-worker  Process bounded AI planning jobs with the separate worker role' \
	  'planning-once    Process one eligible planning job' \
	  'planning-reconcile/planning-purge Recover leases / purge expired private prompts' \
	  'delivery-worker  Process approved post-run report notices with a restricted role' \
	  'delivery-once    Process one eligible delivery or read-only reconciliation' \
	  'delivery-reconcile Recover expired delivery leases without blind resend' \
			  'backup-check      Check a supplied BACKUP_MANIFEST; external recovery gates remain explicit' \
	  'restore-drill     Preview isolated metadata/native-object recovery; RESTORE_ARGS=--execute opts in' \
	  'lint/typecheck    Check formatting, lint rules and Python types' \
	  'format            Apply Python formatting' \
	  'test-unit         Run isolated API/config/domain tests' \
	  'test-security     Run targeted security checks and disposable SQL/Redis acceptance' \
	  'test-runtime-faults Run bounded child/recovery checks and disposable SQL/Redis acceptance' \
	  'test-contracts    Validate shared fixtures in Python and JavaScript' \
	  'test-docs         Check public guide links and code examples' \
	  'generate-contracts Generate TypeScript from the shared JSON Schema' \
	  'test-integration  Test real dependencies (requires dev-up)' \
	  'plan-integration-isolated Preview disposable Linux integration resources; no Docker actions' \
	  'test-integration-isolated Run the reviewed isolated harness; never uses dev services' \
	  'test-oidc         Test real local Keycloak sign-in (requires identity-up)' \
	  'check             Run lint, types and isolated tests' \
	  'build             Build the API container image' \
	  'compose-check     Validate the development Compose configuration'

bootstrap: bootstrap-python bootstrap-node

bootstrap-python:
	@command -v $(UV) >/dev/null || { printf '%s\n' 'Install uv as documented in docs/development.md, then retry make bootstrap.' >&2; exit 1; }
	$(UV) sync --locked

bootstrap-node:
	@command -v node >/dev/null || { printf '%s\n' 'Install Node.js 22.15.0 as documented in docs/development.md.' >&2; exit 1; }
	@command -v $(firstword $(PNPM)) >/dev/null || { printf '%s\n' 'Install Corepack or pnpm 10.11.0 as documented in docs/development.md.' >&2; exit 1; }
	$(PNPM) install --frozen-lockfile

env-init:
	$(UV) run --locked python -m conceptflowai.local_environment $(ENV_SERVICES)

dev-up:
	$(COMPOSE) up -d --wait

identity-up:
	$(COMPOSE) --profile identity up -d --wait

objectstore-up:
	$(COMPOSE) up -d --wait objectstore objectstore-init

dev-down:
	$(COMPOSE) --profile identity down

db-roles:
	$(COMPOSE) exec -T postgres psql -U conceptflowai -d conceptflowai -v ON_ERROR_STOP=1 < infra/compose/initdb/010-roles.sql

migrate:
	$(UV) run --locked alembic upgrade head

dev-api:
	$(UV) run --locked uvicorn conceptflowai.api.app:create_app --factory --host 127.0.0.1 --port $(API_PORT) --no-proxy-headers --reload

dev-web:
	$(PNPM) --filter @conceptflowai/web dev

check-web:
	$(PNPM) --filter @conceptflowai/web format:check
	$(PNPM) --filter @conceptflowai/web lint
	$(PNPM) --filter @conceptflowai/web typecheck
	$(PNPM) --filter @conceptflowai/web test
	$(PNPM) --filter @conceptflowai/web generate:api:check

build-web:
	$(PNPM) --filter @conceptflowai/web build

artifact-worker:
	$(UV) run --locked python -m conceptflowai.artifacts.worker

artifact-scan-once:
	$(UV) run --locked python -m conceptflowai.artifacts.worker --once

artifacts-cleanup:
	$(UV) run --locked python -m conceptflowai.artifacts.worker --cleanup-once

runtime-worker:
	$(UV) run --locked python -m conceptflowai.runtime.worker

python-sandbox-build:
	$(DOCKER) build -f infra/images/python-function.Dockerfile -t "$(SANDBOX_IMAGE_TAG)" .

python-sandbox-broker:
	@test -n "$(SANDBOX_IMAGE_ID)" || { printf '%s\n' 'Set SANDBOX_IMAGE_ID to the reviewed sha256 image ID; see docs/development.md.' >&2; exit 1; }
	$(UV) run --locked python -c 'from pathlib import Path; import sys; Path(sys.argv[1]).mkdir(mode=0o700, exist_ok=True)' "$(SANDBOX_DIRECTORY)"
	$(UV) run --locked python -m conceptflowai.sandbox.broker --socket "$(SANDBOX_DIRECTORY)/runner.sock" --image "$(SANDBOX_IMAGE_ID)" --docker-host "$(SANDBOX_DOCKER_HOST)" --docker "$(SANDBOX_DOCKER_BINARY)"

scheduler-worker:
	$(UV) run --locked python -m conceptflowai.scheduling.worker

scheduler-setup:
	$(UV) run --locked python -m conceptflowai.scheduling.setup

scheduler-once:
	$(UV) run --locked python -m conceptflowai.scheduling.worker --once

connection-worker:
	$(UV) run --locked python -m conceptflowai.connections.worker

connection-once:
	$(UV) run --locked python -m conceptflowai.connections.worker --once

operations-help:
	$(UV) run --locked python -m conceptflowai.operations.operator --help

backup-check:
	@test -n "$(BACKUP_MANIFEST)" || { printf '%s\n' 'Set BACKUP_MANIFEST to the reviewed manifest path.' >&2; exit 1; }
	$(UV) run --locked python -m conceptflowai.operations.backup "$(BACKUP_MANIFEST)"

restore-drill:
	$(UV) run --locked python -m conceptflowai.operations.metadata_restore $(RESTORE_ARGS)

runtime-once:
	$(UV) run --locked python -m conceptflowai.runtime.worker --once

runtime-reconcile:
	$(UV) run --locked python -m conceptflowai.runtime.worker --reconcile-once

runtime-dispatch:
	$(UV) run --locked python -m conceptflowai.runtime.worker --dispatch-once

planning-worker:
	$(UV) run --locked python -m conceptflowai.planning.worker

planning-once:
	$(UV) run --locked python -m conceptflowai.planning.worker --once

planning-reconcile:
	$(UV) run --locked python -m conceptflowai.planning.worker --reconcile-once

planning-purge:
	$(UV) run --locked python -m conceptflowai.planning.worker --purge-once

delivery-worker:
	$(UV) run --locked python -m conceptflowai.delivery.worker

delivery-once:
	$(UV) run --locked python -m conceptflowai.delivery.worker --once

delivery-reconcile:
	$(UV) run --locked python -m conceptflowai.delivery.worker --reconcile-once

lint:
	$(UV) run --locked ruff check .
	$(UV) run --locked ruff format --check .

format:
	$(UV) run --locked ruff format .

typecheck:
	$(UV) run --locked mypy src tests migrations

test:
	$(UV) run --locked pytest -m 'not integration'

test-unit:
	$(UV) run --locked pytest tests/unit

test-contracts: test-js-contracts
	$(UV) run --locked pytest tests/contracts

test-js-contracts:
	$(PNPM) test:contracts

test-docs:
	$(UV) run --locked pytest infra/testing/test_documentation.py

generate-contracts:
	$(PNPM) generate:contracts

check-contract-drift:
	$(PNPM) --filter @conceptflowai/workflow-schema generate:check

test-integration:
	CFA_REQUIRE_INTEGRATION=1 $(UV) run --locked pytest tests/integration -m 'integration and not oidc'

plan-integration-isolated:
	$(UV) run --locked python infra/testing/isolated_integration.py

test-integration-isolated:
	$(UV) run --locked python infra/testing/isolated_integration.py --run

test-integration-harness:
	$(UV) run --locked python infra/testing/test_harness.py

test-oidc:
	CFA_REQUIRE_INTEGRATION=1 CFA_TEST_OIDC=1 $(UV) run --locked pytest tests/integration/test_local_oidc.py -m oidc

check: lint typecheck test test-js-contracts check-contract-drift check-web
	node --test infra/compose/contributor-loopback.test.mjs

build:
	$(DOCKER) build -f infra/images/api.Dockerfile -t conceptflowai-api:dev .

package: build-web
	$(UV) build

standalone:
	$(UV) run --locked conceptflowai start

native-init:
	$(UV) run --locked conceptflowai init-db --home "$(NATIVE_HOME)"

native-backend:
	$(UV) run --locked python infra/compose/reload-worker.py --exit-on-success \
	  conceptflowai.standalone.cli start --home "$(NATIVE_HOME)" --port "$(NATIVE_API_PORT)" --web-port "$(NATIVE_WEB_PORT)" --no-browser

native-web:
	CFA_VITE_API_TARGET="http://127.0.0.1:$(NATIVE_API_PORT)" $(PNPM) --filter @conceptflowai/web dev --port "$(NATIVE_WEB_PORT)"

compose-check:
	$(COMPOSE) --profile identity config --quiet
	$(DOCKER) compose --env-file /dev/null -f infra/compose/contributor.yml --profile identity --profile checks config --quiet
	CFA_SANDBOX_IMAGE_ID=sha256:0000000000000000000000000000000000000000000000000000000000000000 $(DOCKER) compose --env-file /dev/null -f infra/compose/contributor.yml -f infra/compose/contributor-python.yml --profile identity config --quiet
	python3 infra/testing/test_contributor_planning.py $(DOCKER)
	python3 infra/testing/test_contributor_launcher.py $(DOCKER)
	python3 infra/testing/test_contributor_reload.py

# Fixed coverage selections followed by the disposable PostgreSQL/Redis profile.
# These never run integration cleanup against existing development services.
.PHONY: test-runtime-faults test-security
test-runtime-faults:
	$(UV) run --locked pytest -q tests/unit/test_runtime_process_cleanup.py tests/unit/test_runtime_worker.py tests/unit/test_runtime_transport.py tests/unit/test_delivery_worker.py tests/unit/test_connection_worker.py
	$(UV) run --locked python infra/testing/isolated_integration.py --run --profile database

test-security:
	$(UV) run --locked pytest -q tests/unit/test_oidc.py tests/unit/test_workflow_documents.py tests/unit/test_runtime_kernel.py tests/unit/test_connection_broker.py tests/unit/test_delivery_domain.py tests/unit/test_python_function_planning.py tests/unit/test_planning_providers.py
	$(UV) run --locked python infra/testing/isolated_integration.py --run --profile database

.PHONY: connector-broker connector-describe
connector-describe:
	$(UV) run --locked python -m conceptflowai.connectors.broker --describe

connector-broker:
	$(UV) run --locked python -m conceptflowai.connectors.broker
