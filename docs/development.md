# Contributor setup and verification

## Run from source without Docker

On macOS or Linux, install Git, Make, [uv](https://docs.astral.sh/uv/getting-started/installation/),
and Node.js 22.15.0. When Corepack is on your PATH, the Make targets run
`corepack pnpm` with the version pinned in `package.json`. Otherwise, install
[pnpm 10.11.0](https://pnpm.io/installation). From the repository root, install
the locked dependencies once:

```sh
make bootstrap
```

Set `PNPM=pnpm` on a Make command to select your standalone pnpm installation.

Create an empty database on your PostgreSQL server and set its administrator
`DATABASE_URL` in the repository root's private `.env`. The
[`.env.sample`](../.env.sample) lists the setting. Run `make native-init`
once to apply migrations and create restricted service accounts.
[PostgreSQL setup and credentials](operations/local-release.md#configure-postgresql)

In the first terminal, run `make native-backend`. It starts the loopback API on
port 8001 and supervises the runtime, scheduler,
artifact worker, and connector broker. The native sandbox starts when its
confinement check passes. The launcher also starts any configured planning,
mailbox intake, and delivery workers. Saving Python or JSON source changes
under `src/` restarts the API and workers together. The API is briefly
unavailable during the restart, and Vite can stay running.

In a second terminal at the repository root, run `make native-web`. When the
backend is ready, open [the app](http://localhost:8000/app/). Vite handles
frontend hot reload and proxies API requests, including local sign-in and file
transfers. On a fresh workspace, sign in with `admin` / `admin`.

The development workspace keeps records in your PostgreSQL database and private
files in the checkout's ignored `.conceptflowai/` directory. It uses the standalone single-owner sign-in, SQL
queues, and private local file storage. The Docker contributor workspace has
separate data and uses Keycloak and Redis. Configure optional native integrations
using the [standalone configuration guide](operations/local-release.md#configure-an-integration).
For this workspace's config path run
`uv run --locked conceptflowai config --home .conceptflowai`.

Press Ctrl+C in each terminal to stop. Use
`CFA_DEV_RELOAD=false make native-backend` to disable the backend watcher.
Restart the backend manually after changing `.env` or workspace configuration.
To observe a service in another terminal, for example,
run `tail -f .conceptflowai/logs/runtime.log`. To use different ports, pass the
same `NATIVE_API_PORT` and `NATIVE_WEB_PORT` values to both Make commands.
`NATIVE_HOME` selects a different private workspace. Pass the same value to
`make native-init` and `make native-backend`.

## Start with Docker Compose

Install Git and Docker with Compose v2. Run these commands from the checkout in
a macOS/Linux shell or WSL. Docker runs the pinned Python, uv, Node and pnpm
toolchains.

```sh
./infra/compose/dev.sh up
```

Open [the dev app](http://localhost:8000/app/) and sign in with `admin` /
`admin`. Startup applies database migrations and starts PostgreSQL, Redis,
Keycloak, the API, Vite, and the runtime worker. Use the
same command to resume. The stack stores its development data in named Docker
volumes under the `conceptflowai-contributor` project.

```sh
./infra/compose/dev.sh check   # Run the same make check suite as CI
./infra/compose/dev.sh logs -f api web runtime
./infra/compose/dev.sh down
```

Python API edits auto-reload, and Vite applies frontend edits in the browser.
The runtime worker and the optional planning worker reload Python and JSON
source under `src/` inside their existing containers. Check worker logs for
the reload when retrying a request after an edit.

To turn off source watching while you use the app, start with
`CFA_DEV_RELOAD=false ./infra/compose/dev.sh up` or
`CFA_DEV_RELOAD=false ./infra/compose/dev.sh up-python`. Add `--no-build`
when your local images are up to date. You can also set `CFA_DEV_RELOAD=false`
in the private root `.env` to keep this setting across launches. Apply
bind-mounted source edits with `./infra/compose/dev.sh restart api web runtime`
and restart `planning` too if it is enabled. To turn automatic reload back on,
run your startup command with `CFA_DEV_RELOAD=true`.

After changing dependencies, shared packages, configuration files, migrations,
or broker code, rerun the startup command for your mode (`up` or `up-python`).
Startup reuses the project, removes orphaned services, and removes the planning
worker when OpenAI planning is disabled. The migration container exits after
applying migrations. `down` removes project containers and preserves named volumes.

The contributor stack and the [host-process integration fixture](#integration-fixture-setup)
use the same localhost ports. Stop a running host-process fixture before starting
the contributor stack. The integration fixture also covers optional external
integrations such as email delivery and custom AI providers. Use
[standalone](operations/local-release.md#native-wheel-installation) for native
launcher and macOS sandbox testing.

### Run custom Python in the contributor stack

```sh
./infra/compose/dev.sh up-python
```

This builds the Python runner, pins its image ID, and starts the isolated broker
before the API and runtime worker. Repeating `up-python` reuses the same project,
its containers where possible, and its data volumes. Compose can rerun migrations on startup. Docker checks its build cache on a
regular startup. For a faster startup with existing, up-to-date images, run
`./infra/compose/dev.sh up-python --no-build`. The plain `up` mode also accepts
`--no-build`. The Docker socket is mounted only in the broker and defaults to
`/var/run/docker.sock`. Set `CFA_DEV_DOCKER_SOCKET` if your local Docker installation
uses a different socket path. The broker checks engine confinement before
enabling Python. Use the broker profile only on a trusted local Docker engine.
If the broker reports a cleanup failure, follow the
[isolated runner recovery procedure](operations/local-operations.md#isolated-python-runner-recovery).

### Enable OpenAI in the contributor stack

Set `OPENAI_API_KEY` in the repository root's private `.env` and rerun
`./infra/compose/dev.sh up-python`. The API advertises the OpenAI
preset using a public marker, and the planning worker receives the real key as
a Compose secret. Keep `PLANNING_ENABLED` and
`PLANNING_EXTERNAL_PROCESSING_ALLOWED` unset or `true` to list the provider.
To apply key changes, rerun the same startup command. Compose replaces the
planning worker when the key changes and keeps it running on an unchanged startup.

Open **Settings** to choose the provider and model for Action code and branching
proposals. Allow external AI processing in Settings to use OpenAI with the
canvas. AI Nodes run a separate dated model configured at startup.
[Enable AI Nodes in Compose](../README.md#contributing)

Use
`./infra/compose/dev.sh logs -f planning` to inspect the worker's status.
The API and planning worker reload Python source automatically when source
watching is enabled. If a request failed with `PLANNING_CONTEXT_CHANGED`, submit
a new request after the worker reloads.
For custom provider policies or endpoints, see
[the host-process integration setup](#configure-ai-providers).

## Build a wheel from this repository

The package supports Python 3.13 and newer. The checkout uses 3.13 by default
so contributors can test the minimum version. Use Node.js 22.15.0,
[pnpm 10.11.0](https://pnpm.io/installation) and [uv 0.9.11](https://docs.astral.sh/uv/getting-started/installation/). From the
repository root, without starting Docker or creating environment files:

```sh
make bootstrap
make package
```

`make package` builds the browser assets and writes the wheel and source archive
to ignored `dist/`. The source archive includes the compiled frontend and can
rebuild a wheel without Node. A direct wheel build from a fresh checkout must
first build the frontend; packaging rejects missing/incomplete assets. Install
the resulting wheel in a separate virtual environment using the [install instructions](../README.md#install-and-start).

The wheel compatibility job installs that same build with pip on CPython 3.13,
3.14 and 3.15 on macOS and Linux, plus the latest stable Python 3 on Linux.
It compiles and validates a Python-authored workflow, signs in to the local
app, runs the Map Fields workflow, and checks optional database driver imports.
macOS also requires the isolated function runner and result downloads to pass.
Each matrix job tests split and coalesced IMAP responses over local TLS,
CSV/XLSX attachment recognition, and TLS and authentication settings for both
MySQL drivers. To run the connector test modules locally, select an interpreter
as shown below.

```sh
uv run --locked --python 3.15 pytest tests/unit/test_imap_source.py \
  tests/unit/test_connector_database.py tests/unit/test_connector_broker.py
```

Run `make help-dev` to list contributor commands. The [integration fixture](#integration-fixture-setup) exercises individual services during development.

## Targeted local verification

`make test-runtime-faults` exercises worker deadlines, cancellation, lost leases
and recovery of queued work. `make test-security` checks session and tenant
isolation, graph validation, broker permissions, quotas and provider requests.
Both run their focused tests first, then start a disposable PostgreSQL/Redis
environment. Preview each recipe with `make -n` and use the local images listed
in the [integration harness guide](../infra/testing/README.md).

## JSON/Python workflow verification

`make test-unit` includes schema assignability, isolated-broker policy/transport,
function generation/approval/dispatch and JSON-trigger admission/HTTP contracts.
`make test-contracts` checks shared workflow fixtures in Python and JavaScript.
`make check-web` checks the typed authoring, preflight and trigger controls.

Run the isolated `database` profile to test trigger permissions, replay, timers,
quotas and concurrent archive/admission requests. The `normal` profile also
covers optional storage integration. To test custom Python on the server,
build the runner with `make python-sandbox-build`, inspect its immutable image
ID and configure the broker. [Runner setup](#enable-isolated-python-functions)

### Workflow integration tests and live AI evaluation

Use the disposable database described in [Integration fixture setup](#integration-fixture-setup).
The isolated `database` profile includes these tests. To run just the workflow
scenarios with the fixture's migration and app-role database URLs already set,
run the following command.

```sh
CFA_REQUIRE_INTEGRATION=1 uv run --locked pytest tests/integration/test_workflow_scenarios.py
```

The suite exercises the API, PostgreSQL, the runtime worker, and the Action
broker protocol. It checks each step's bound input digest, output, attempt
history, and run events. The default run uses fixture Python execution and AI
responses, including invalid responses. Use `--log-file=.cache/workflow-e2e.log`,
`--log-file-level=INFO`, and `--log-disable=httpx` to save ordered event and
attempt metadata without HTTP request URLs. The test trace omits workflow
inputs, outputs, and credentials.

Set `CFA_TEST_WORKFLOW_NATIVE_SANDBOX=1` to run the same Actions in the native
sandbox on a supported macOS or Linux host. To include four live AI evaluations,
provide the worker credential as a private `AI_NODE_API_KEY`. The following
example selects GPT-5.6 Luna through the OpenAI Responses API. For other model
routes, see the [AI Node guide](workflows.md#ai-nodes).

```sh
export AI_NODE_MODEL=gpt-5.6-luna
export AI_NODE_ROUTE='{
  "id":"openai",
  "profile":"openai_responses",
  "endpoint":"https://api.openai.com/v1/responses",
  "allowed_origins":["https://api.openai.com"],
  "reasoning_effort":"none"
}'
CFA_REQUIRE_INTEGRATION=1 CFA_TEST_WORKFLOW_NATIVE_SANDBOX=1 CFA_TEST_LIVE_AI=1 \
  uv run --locked pytest tests/integration/test_workflow_scenarios.py
```

The live tests send synthetic email bodies to the selected provider and may
incur usage charges. They compare the extracted roles and names against fixed
expected values, including a missing-name case. The workflow renders email text
for inspection.

## Integration fixture setup

Contributors use separate processes to test service integration, Keycloak identities and the Docker Python runner.
Install Git and a terminal/build environment (`make`), then the prerequisites below.
Commands use a macOS/Linux-style shell; on Windows use a supported development
shell such as WSL. These commands are not needed for standalone use.

Prerequisites: Python 3.13 or newer, Node 22 (the tested version is in `.node-version`),
pnpm 10.11.0, uv 0.9.11, and Docker with Compose. Install
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
[pnpm](https://pnpm.io/installation) using their official instructions.
Dependencies are pinned in `uv.lock` and `pnpm-lock.yaml`.

Clone the repository and open its directory (all commands below run there):

```sh
git clone https://github.com/shubhamdipt/conceptflowai.git
cd conceptflowai
```

Start Docker before proceeding. The following commands are for a **fresh disposable database** and new local
environment files. `make db-roles` runs the complete role script, including
credential changes for existing development principals; it is not a resume step.

```sh
make bootstrap
make env-init
make dev-up
make objectstore-up
make db-roles
make migrate
make identity-up
```

For an existing checkout, preserve your local environment files and add missing
settings from the [API template](../infra/env/api.env.example) or the corresponding
[worker template](../infra/env/). `make env-init`
creates only missing core files and preserves existing values. Inspect the
current schema and pending migrations before running `make migrate` with the
separate migration principal. Review any missing role grants or storage policies
as a scoped change; preserve existing credentials and bucket data. Do not rerun
the broad `make db-roles` script on an existing database or replace API credentials
with worker credentials. Optional worker setup remains separate from enabling a
feature. See [local operations](operations/local-operations.md) for recovery
and [principal and migration requirements](operations/local-operations.md#feature-and-principal-gates).

Start these four long-running processes in separate terminals, each opened in
the repository directory. Leave them running while you use the app:

```sh
# Terminal 1: API behind the development web proxy
make dev-api API_PORT=8001

# Terminal 2: browser app and same-origin API proxy
make dev-web

# Terminal 3: private upload validation and cleanup
make artifact-worker

# Terminal 4: durable workflow execution
make runtime-worker
```

Open `http://localhost:8000/app/`; API documentation is available directly at
`http://127.0.0.1:8001/docs` during Vite development. The Vite
server proxies `/api` and `/health` to port `8001`; keep both public origins,
Keycloak callbacks and storage CORS set to `http://localhost:8000`.
`make dev-up` starts PostgreSQL, Redis and private
object storage. `make objectstore-up` provisions its private versioned bucket.
`make dev-down` stops those services and Keycloak while retaining their volumes.
To stop the host processes, press Ctrl+C in their terminals. To return later,
restart Docker services and the four processes; preserve your environment files
and existing database, and do not repeat the fresh-database setup. Compose credentials are for disposable local data.
PostgreSQL uses local port `55432` and Redis `56379` to avoid existing services.
The optional Keycloak identity profile uses port `8081`. Keep `.env.migrations`
separate from the API environment; it contains the development migration
principal. The API uses `conceptflowai_app`, which cannot own tables or bypass RLS.
The fresh-database role script establishes the restricted principals; it must not
be used to refresh an existing installation's credentials.
S3 uses port `9000` and its development operator console uses `9001`. Run
`make artifact-worker` in a separate terminal for background file validation and
cleanup. `.env.artifacts` holds the separate worker principal and storage identity;
keep it separate from the API environment. The default setup runs API/worker
processes on the host and dependency services in Docker. `.env.runtime` holds the
separate restricted runtime-worker database and storage identities.

To use built assets instead of the Vite server, stop the two development servers,
run `make build-web`, then `make dev-api` on its default port `8000`. The API
automatically serves `apps/web/dist` at `/app` and keeps `/docs` available on the
same origin; leave both workers running. `WEB_ASSETS_DIRECTORY` can select an
explicit build directory. This is local production-style asset serving, not a
hosted deployment.

### Environment files

For integration tests, run `make env-init` from the repository root after
`make bootstrap`. It creates missing core files with owner-only permissions
(0600), using the [fixture API template](../infra/env/api.env.example) and the role-specific templates in
[infra/env](../infra/env/). It preserves existing files and their permissions.

| Private file       | Used by           | Needed for                                                                              |
| ------------------ | ----------------- | --------------------------------------------------------------------------------------- |
| `.env`             | API               | Core application settings, API database/storage identity and optional provider policies |
| `.env.migrations`  | Alembic           | Schema changes using the separate migration principal                                   |
| `.env.artifacts`   | Artifact worker   | Private file validation and cleanup                                                     |
| `.env.runtime`     | Runtime worker    | Published workflow execution                                                            |
| `.env.planning`    | Planning worker   | Optional AI assistance                                                                  |
| `.env.delivery`    | Delivery worker   | Optional reviewed email                                                                 |
| `.env.scheduler`   | Scheduler worker  | Optional recurring admission; generated by `make scheduler-setup`                       |
| `.env.connections` | Connection worker | Optional read-only IMAP intake                                                          |
| `.env.connectors`  | Connector broker  | Optional external account policies, credentials and vault configuration                 |
| `.env.operations`  | Erasure operator  | Separately reviewed local deletion/recovery operations                                  |

Worker-only settings, including database credentials and polling intervals,
belong in the corresponding worker file. The planning worker can also use
recognized AI settings from the root `.env`. An exported setting takes
precedence over the worker’s file, followed by the shared `.env` value.

The split-service fixture uses `redis://localhost:56379/0` for the API and runtime
worker by default. To use a different Redis endpoint for that fixture, set
`REDIS_URL` in `.env` and `.env.runtime`.

Optional templates contain disabled features or placeholder credentials. Creating
a file does not activate a service. Scheduler setup generates its restricted
password separately and refuses an existing `.env.scheduler`; it is intentionally
excluded from `env-init`. Keep actual environment files private and out of Git.
Restrict existing private files to mode 0600 as well; `env-init` does not repair
their permissions. For the four core server files:

```sh
chmod 600 .env .env.migrations .env.artifacts .env.runtime
```

Apply the same permissions to optional private files you have created. Public
`infra/env/*.env.example` templates contain fixtures and should remain tracked.

### Fixture sign-in

Open `http://localhost:8000/api/v1/auth/login` after starting the API and identity
profile. Sign in with username `admin` and password `admin`. The fixture account
has the verified email address `demo@example.com`. The separate Keycloak console
uses `conceptflowai-admin` / `conceptflowai-admin-local`. Use these public fixture
credentials only in local development.

Keycloak imports this fixture when it creates the realm. If your local realm
still has the old `demo` login, open the [Keycloak console](http://localhost:8081/admin/),
select the **conceptflowai** realm, and temporarily enable **Edit username**
under **Realm settings** → **Login** if it is off. In **Users**, select **demo**,
change **Username** to `admin`, and save. Under **Credentials**, reset the password
to `admin` with **Temporary** off. Restore **Edit username** to its previous
setting. Editing the existing account preserves its workspace and data.

First sign-in creates a personal workspace. Accounts map to the verified OIDC
issuer/subject pair, so matching or changed email addresses do not link accounts.
Provider tokens remain inside the exchange and are discarded. The browser holds
an opaque `Secure`, `HttpOnly`, `SameSite=Lax` session cookie; the database stores
its hash. Cookie security stays enabled for local development. Use `localhost`
with a browser supporting the [Secure-cookie localhost exception](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#secure),
or serve the API over HTTPS with a local certificate. Programmatic cookie clients
should use an HTTPS test origin. All private responses disable caching. Session
state survives API restarts.

For logout, send `X-CSRF-Token` from the session response and an `Origin` equal to
`APP_PUBLIC_ORIGIN`. Deactivation permanently deletes existing sessions; restoring
an account requires a fresh sign-in. Logout revokes the application session; it
does not sign the browser out of Keycloak. Team invitations, role management,
provider back-channel logout, administrator MFA and hosted account policies remain
separate features/gates.

Login and callback requests share a Redis limit of 20 per minute per client
address and application origin. Local launchers disable proxy-header trust so
forged forwarded addresses cannot bypass it. Any future reverse-proxy deployment
must explicitly configure trusted proxies. Uvicorn access logs omit query strings
to keep authorization codes out of logs.

## Operator and developer reference

Only `APP_ENV=development` and `test` are supported. Application/API public
origins must match and use loopback. Keep OIDC callbacks and object-store CORS in
sync with `http://localhost:8000`. In the integration fixture, configuration comes from private environment
files/environment variables; startup rejects unknown settings and unsupported
origins or limits. [Fixture API settings](../infra/env/api.env.example)

The API, migration tool and each worker use separate restricted database/storage
principals. Never replace API credentials with worker credentials. Preserve
existing private files and data; adding a flag or key does not provision a role,
apply a migration or activate a service. See the [feature/principal gates](operations/local-operations.md#feature-and-principal-gates)
before optional setup or upgrades. The public `infra/env/*.env.example` templates contain
local fixtures; real environment files, credentials and generated outputs remain
ignored. Create private files with restrictive permissions (`umask 077`).

### Optional service configuration

The table and `make` commands below apply to the **integration fixture**. Standalone
starts its configured optional workers automatically.
[Standalone integration settings](operations/local-release.md#configure-an-integration)

| Service          | API/worker flag              | Separate worker configuration                                                                                      | Worker command                         |
| ---------------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------- |
| AI planning      | A recognized provider key, or `PLANNING_ENABLED=true` with a custom policy | [Planning worker settings](../infra/env/planning.env.example) → private `.env.planning` | `make planning-worker` |
| Python functions | `PYTHON_NODES_ENABLED=true`  | API/runtime image and socket settings; separate [runner setup](#enable-isolated-python-functions)                  | `make python-sandbox-broker` + runtime |
| JSON triggers    | `JSON_TRIGGERS_ENABLED=true` | API Python or connector profile; scheduler also enables this flag for timers                                                    | API; timer uses scheduler              |
| Reviewed email   | `DELIVERY_ENABLED=true`      | [delivery.env.example](../infra/env/delivery.env.example) → private `.env.delivery`                                   | `make delivery-worker`                 |
| Schedules        | `SCHEDULES_ENABLED=true`     | [scheduler.env.example](../infra/env/scheduler.env.example); initial setup utility generates private `.env.scheduler` | `make scheduler-worker`                |
| IMAP inputs      | `CONNECTIONS_ENABLED=true`   | [connections.env.example](../infra/env/connections.env.example) → private `.env.connections`                          | `make connection-worker`               |
| Workflow connectors | `CONNECTORS_ENABLED=true` | [connectors.env.example](../infra/env/connectors.env.example) → private `.env.connectors`; reviewed broker digest/socket | `make connector-broker` |

Create optional private files only for services you intend to configure:

```sh
make env-init ENV_SERVICES=planning
make env-init ENV_SERVICES=delivery
make env-init ENV_SERVICES=connections
```

These commands preserve existing files. They prepare configuration for services
whose accounts, database roles and object-store permissions you have provisioned.
For the separately reviewed erasure operator, `ENV_SERVICES=operations` prepares
its placeholder configuration; it never enables purge. API and worker need
matching reviewed policies/flags, separately provisioned restricted principals
and current migrations. For initial local scheduler credentials, use
`make scheduler-setup`; do not pre-create `.env.scheduler` or use the utility to
replace an existing configuration. Do not rerun broad `make db-roles` on an
existing installation. No real sender or mailbox is preconfigured.

### Enable isolated Python functions

Standalone uses its separately pinned native policy automatically, with no Docker
image or socket. The following setup is for the **integration fixture**.

Complete the [integration fixture setup](#integration-fixture-setup) first. For a
manual Python workflow, keep these services running:

| To do this | Services you need |
| --- | --- |
| Sign in, edit, and save a draft | PostgreSQL, Redis, and Keycloak (`make identity-up`), plus the API (`make dev-api API_PORT=8001`) and Vite (`make dev-web`). Enable AI and Python in the API to add **Action Nodes**. |
| Test a function and validate a published workflow before running it | The same services plus the isolated Python broker (`make python-sandbox-broker` with the image and socket settings below). |
| Run the published workflow | Keep the broker running and start `make runtime-worker` in another terminal. |
| Generate Python source with AI | Configure a provider and start `make planning-worker`. |

For workflows with uploaded files, provision object storage with `make objectstore-up`
and run `make artifact-worker` for upload validation. If you are resuming an
existing fixture and `.env.runtime` is missing, run `make env-init ENV_SERVICES=runtime`
to create it from the runtime template, then review its database and storage settings.

This optional profile runs general Python in disposable restricted containers,
through a separately operated broker. It is intended for local development/test;
Docker and the broker are trusted infrastructure. It does not certify safe
multi-tenant hosting of hostile code. The API and runtime process need no Docker
socket access; only the broker holds engine authority. The local socket uses an
owner-only capability file. Processes sharing that OS user are not isolated from
one another.

First review/apply the current migration chain in an isolated fixture, then the
intended local database using its migration principal. JSON triggers require
schema `0018_json_triggers`, existing restricted scheduler and operations helper
roles, and the new grants. This migration adds no new LOGIN credential. Preserve
existing role passwords and use the normal [upgrade review](operations/local-operations.md#upgrade-rollback-and-support).

Build the runner separately from the application image and inspect its immutable ID:

```sh
make python-sandbox-build
docker image inspect conceptflowai-python:local-v1 --format '{{.Id}}'
id -u
docker context inspect --format '{{.Endpoints.docker.Host}}'
```

Use that exact `sha256:…` ID, your numeric user ID and the reviewed Unix Docker
endpoint below. Linux commonly uses `unix:///var/run/docker.sock`; Docker Desktop
uses its context's local Unix endpoint. In a separate terminal:

```sh
make python-sandbox-broker \
  SANDBOX_IMAGE_ID=sha256:REPLACE_WITH_REVIEWED_IMAGE_ID \
  SANDBOX_DIRECTORY=/tmp/cfa-python-REPLACE_WITH_UID \
  SANDBOX_DOCKER_HOST=unix:///REPLACE_WITH_LOCAL_DOCKER_SOCKET
```

`make python-sandbox-broker` creates a missing directory with mode 0700, preserves existing
permissions, and starts no API/worker. The broker refuses an unsafe directory,
existing socket/capability file, mutable image tag or ineffective confinement.
Use a short absolute socket path because Unix socket names have platform limits.
The Docker executable is resolved from `DOCKER`; an explicit absolute path can be
supplied with `SANDBOX_DOCKER_BINARY`. The broker does not load application
environment files and clears ambient credentials before invoking Docker.

Add matching settings to the existing private `.env` and `.env.runtime`, preserving
their different credentials:

```dotenv
PYTHON_NODES_ENABLED=true
SANDBOX_IMAGE_DIGEST=sha256:REPLACE_WITH_REVIEWED_IMAGE_ID
SANDBOX_SOCKET_PATH=/tmp/cfa-python-REPLACE_WITH_UID/runner.sock
```

If the API reports `Python functions require a pinned image and isolated broker socket`,
check that both `SANDBOX_IMAGE_DIGEST` and `SANDBOX_SOCKET_PATH` are set where
Python is enabled. Use the immutable image ID and the socket path from the broker
command. Restart the API and runtime worker after reviewing configuration.
Then follow [Create a Python function workflow](workflows.md#create-a-python-function-workflow)
to save, test, publish, and run it from the browser.

To generate functions, enable Python in `.env.planning` and use the same image ID
as the API. Configure the same planning policy
and start the planning worker. It needs no sandbox socket. Function tests and
preflight require a running broker. You can save and review drafts without
executing code.

For webhooks add `JSON_TRIGGERS_ENABLED=true` to `.env`. For JSON timers also set
`SCHEDULES_ENABLED=true` in `.env`; in `.env.scheduler` enable
`SCHEDULES_ENABLED`, `PYTHON_NODES_ENABLED` and `JSON_TRIGGERS_ENABLED`, set the same
`SANDBOX_IMAGE_DIGEST`, and start
`make scheduler-worker` with its own restricted credentials. It admits work and
gets no broker capability, object-store credentials or provider keys. These flags
do not create or activate any trigger. Keep the broker and runtime worker running
for manual, webhook and timer execution.

The default runner image contains Python's standard library. An operator may
build a reviewed dependency image while preserving the required bootstrap,
entrypoint, nonroot user and permitted environment. No per-run package install or
image pull is allowed; network remains disabled. Approve and pin the new immutable
ID in every participating process, review and republish workflows, then recreate
and activate their triggers. Do not embed credentials in an image. Unrestricted
network, arbitrary host files and runtime dependency installation are outside this
profile; use dedicated connectors for external actions when supported.

Each function has at most 30 seconds, 256 MiB RAM, 16 processes and one CPU. Source is
limited to 64 KiB; input/output JSON to 256 KiB each, depth 32 and 10,000 values. The broker
serializes code containers and checks actual confinement before accepting work.
For failed readiness checks or cleanup errors, follow the
[isolated runner recovery procedure](operations/local-operations.md#isolated-python-runner-recovery).

### Connector broker fixture

Existing databases must precreate the restricted
`conceptflowai_connector_worker` LOGIN and `conceptflowai_connector_authorizer`
NOLOGIN roles, with no role memberships or elevated privileges, before migration
`0019_connector_catalog`. Grant only database CONNECT to the worker; migration
grants narrow function access. Have the database operator set a password using
their normal secret workflow. Do not rerun the broad development role initializer
over an existing installation to make this work. Review/apply migrations with
the migration owner, never the application/runtime/broker login.

Prepare the profile and private socket directory:

```sh
make env-init ENV_SERVICES=connectors
install -d -m 700 .secrets/connectors
make connector-describe
```

`connector-describe` prints public installed implementation/catalog hashes and
dependency versions without reading the broker environment file. After any
connector code, trusted helper, catalog or pinned dependency change, review and configure the new
`CONNECTOR_BROKER_DIGEST` in API/runtime and any planner/scheduler admitting these
workflows. Set the same `CONNECTOR_SOCKET_PATH` in API/runtime/broker. Set
`CONNECTORS_ENABLED=true` only for the reviewed services. Restart them together;
existing runs retain their pins and are not silently repinned.

In private `.env.connectors`, set the restricted `CONNECTOR_DATABASE_URL`, an
operator-generated base64 32-byte AES key in `CONNECTOR_VAULT_KEYS`, its
`CONNECTOR_VAULT_ACTIVE_KEY`, account policies, optional OAuth clients, and static
`CONNECTOR_SECRETS`. For example, generate key material locally with
`openssl rand -base64 32`, then place it only in the private profile. A keyring is
JSON such as `{"local-v1":"REPLACE_WITH_GENERATED_BASE64_KEY"}`. Keep old keys while
their ciphertext exists; save/refresh re-encrypts with the active key. Back up
keys separately from database ciphertext. Losing the keys requires reconnecting.

Start the separate process with `make connector-broker`. It loads only the
connector profile and rejects the wrong PostgreSQL login. The API, runtime and
planner receive no provider credentials or vault key. Optional driver extras
must be installed into the broker's environment and the locked environment
updated/reviewed as appropriate; for example
`uv sync --locked --group dev --extra connector-mysql`.

### Configure AI providers

In the integration fixture, one credential can configure both the API and planning
worker. The API lists the available models. The worker makes the provider calls.

1. Run `make env-init ENV_SERVICES=planning` from the repository root to
   create the private worker file. Existing settings are preserved.
2. Put your provider key in the root `.env`. For example, set
   `ANTHROPIC_API_KEY` to your Anthropic key. Azure also requires its endpoint
   and deployment name. [All provider keys](operations/local-release.md#ai-provider-keys)
3. If an older `.env` or `.env.planning` sets `PLANNING_ENABLED=false`, remove
   the line from that file to allow automatic setup. Enable Python Actions in the API and worker. [Worker settings](../infra/env/planning.env.example)
4. Restart the API with its usual command and start or restart `make planning-worker` in
   a separate terminal. Open **Settings** to choose an available model, then use **Generate code** on an Action.
   [Generate a function with AI](workflows.md#generate-a-function-with-ai)

If you keep provider secrets exclusively in worker settings, set the API’s
provider key to the literal value `worker-only` in `.env` and put its real value
in `.env.planning`. The API can advertise that provider with the public marker.

To select a custom model or endpoint, set `PLANNING_ENABLED=true` and set
`PLANNING_PROVIDERS` to a JSON array in both files. Match model IDs, endpoints and approved origins. For
providers that require a key, use `"api_key":"worker-only"` in the API policy
and the real credential in the worker policy. A custom policy with the same
provider ID takes precedence over its preset.

Seven tested protocol profiles cover `openai_responses`,
`anthropic_messages`, `gemini_interactions`, `azure_openai_v1`,
`openai_compatible_chat`, `openai_compatible_responses` and `ollama_chat`.
For a local Ollama model, the policy below uses the exact ID of a model you
have installed. Replace `operator-reviewed-model` with that ID.

```json
[
  {
    "id": "ollama",
    "label": "Local model",
    "profile": "ollama_chat",
    "endpoint": "http://localhost:11434/api/chat",
    "allowed_origins": ["http://localhost:11434"],
    "allow_local_http": true,
    "models": [
      { "id": "operator-reviewed-model", "label": "Reviewed local model" }
    ]
  }
]
```

The OpenAI preset includes price limits. The other presets track tokens. To
enforce a monetary limit for one of those providers, set prices on its model
in a custom provider policy. Model pricing fields are `input_microusd_per_million`,
`output_microusd_per_million`, `cached_input_microusd_per_million` and
`cache_write_microusd_per_million`. Missing input/output prices mean token-only
accounting, with unknown monetary cost. Review/pin a new
`PLANNING_POLICY_VERSION` when changing policy/prices; current-day policy resets
are rejected. The default workspace cap is 500,000 tokens per UTC day, with
40,000 tokens reserved per attempt and up to three attempts per job. A priced
model also uses the daily USD 1 cap and USD 0.02 reservation per attempt.
Calls allow up to 4,096 output tokens and 60 seconds. Unknown usage
conservatively retains allowance.

`make planning-reconcile` recovers expired leases. `make planning-purge` expires
private planning content after the configured retention period (default seven
days, maximum thirty). Review the workspace's remaining budget in **Usage**.

### Configure email, schedules and mailbox imports

**Email providers.** `DELIVERY_PROVIDERS` must identify an exact reviewed endpoint,
account and verified sender. Profiles cover SMTP, Resend, Postmark, SendGrid,
Mailgun, SES v2, Gmail and Microsoft Graph. SMTP requires STARTTLS or implicit TLS
with certificate/hostname validation and supports PLAIN/XOAUTH2. Gmail/Graph
require separately obtained OAuth grants; adapters do not register accounts or
broaden scopes. This placeholder SMTP shape deliberately has an unverified sender:

```json
[
  {
    "id": "smtp",
    "label": "Report mail",
    "profile": "smtp",
    "sender": "reports@example.invalid",
    "sender_verified": false,
    "account_identity": "reviewed-mail-account-v1",
    "smtp_host": "smtp.example.invalid",
    "smtp_port": 587,
    "smtp_allowed_servers": [["smtp.example.invalid", 587]],
    "smtp_security": "starttls",
    "smtp_auth": "plain",
    "smtp_username": "reports@example.invalid",
    "smtp_credential": "SET_LOCALLY"
  }
]
```

Set `sender_verified=true` only after real provider/account verification.
Notices go to the signed-in user's verified address and require explicit review
or a separately bounded standing authorization. Unknown outcomes retain quota and
are never blindly resent; `make delivery-reconcile` recovers claims without
resending. Defaults allow 10 possible submissions per actor/day, 20 per workspace/day,
three explicit attempts and a one-hour approval window within a 24-hour lifetime,
further bounded by PDF expiry. [Uncertain-outcome recovery](operations/local-operations.md#external-or-uncertain-outcomes)

**JSON timers and mailbox services.** Configure timers on the published
workflow. [JSON starts](workflows.md#start-from-a-webhook-or-json-timer)

For IMAP, configure `CONNECTION_PROVIDERS` with a
reviewed TLS endpoint/account/folder policy in API and worker, then grant explicit
user consent. Existing-message intake and polling each need their own review.
The adapter reads messages over TLS. [Mailbox setup](workflows.md#connect-a-mailbox)
and [worker recovery](operations/local-operations.md#work-does-not-advance)

### Files, versions and API contracts

CSV is UTF-8 (BOM allowed), comma-delimited, with nonempty unique first-row headers
and consistent row widths. Current upload ceilings are 25 MiB, 10,000 rows, 200 columns
and 10,000 characters per field. Previews are bounded and do not replace full
validation. XLSX uses one selected worksheet and header row with bounded ZIP/XML
inspection. The artifact worker parses uploads outside API handlers.

Artifacts expire after seven days by default. Worker cleanup removes eligible
expired/unreferenced versions; accepted runs temporarily pin exact input snapshots
through their bounded deadline. Expired links do not regain authorization through
a run pin. `make artifacts-cleanup` is an explicit one-shot cleanup; preserve
paired database/bucket state and pause cleanup during recovery.

Use the API's generated `/docs` for routes, payloads and current limits. Browser mutations
require the session, trusted Origin and CSRF token; independent webhook admissions
require their bearer token instead; drafts/publication use exact
ETags and idempotency keys. Published revisions pin installed implementation and
asset hashes. Exports are unresolved portable definitions and grant no authority.
To create a draft via the API, use the compiled graph as the `definition` in
`POST /api/v1/workspaces/{workspace_id}/workflows`. The app assigns the stored
workflow ID when creating the draft.
The installed runtime executes one step at a time. Conditional and
Multi-Conditions Nodes select one route in JSON workflows. SQL stores the
decision and skipped steps with the existing run state. A paired Merge Node
reads the selected route’s value and can continue to a shared successor.
Custom Python is admitted only
through the separately configured isolated profile, with one attempt per step.
For supported bindings, filters and contract fixtures, see the
[shared workflow schema](../packages/workflow-schema/README.md).

## Checks and contracts

```sh
make check
make test-docs
make build-web
make test-contracts
make test-integration
make test-oidc
make compose-check
```

`make check` runs Python lint, formatting, strict type checks, isolated tests,
JavaScript contract tests, frontend lint/types/unit tests and generated declaration
drift checks. `make build-web` additionally compiles and bundles the browser app.
`make test-docs` checks repository links and heading anchors in the public guides,
parses shell, JSON and Python snippets, loads the custom provider example, and
compiles and validates the documented SDK workflow offline.

Integration tests use the real services from `make dev-up` and the same `.env` configuration
as the API. `make test-integration` fails if configuration is missing or a
dependency is unavailable. Integration tests create UUID-named disposable databases
using `.env.migrations` and remove only those databases afterward. They check
forced RLS, membership/owner constraints, context reset, migrations, account
revocation and HTTP session authorization. Workflow tests cover stale/concurrent
edits, idempotent publication, immutable history, role changes, artifact references
and export redaction. The real report journey tests publish the installed nodes,
run through private storage and verify exact totals, PDF output and failure
behavior; isolated runtime tests also use explicit synthetic handlers. Artifact
tests additionally create
private versioned `conceptflowai-test-*` buckets and remove only those buckets.
They use public local operator fixture credentials, overridable with
`CFA_OBJECT_STORE_TEST_ADMIN_ACCESS_KEY`/`CFA_OBJECT_STORE_TEST_ADMIN_SECRET_KEY`.
CI provisions PostgreSQL/Redis/S3 and uses isolated test buckets for cleanup tests.
`make test-oidc` is a separate opt-in test against the real local Keycloak profile;
start it with `make identity-up`. It signs in the synthetic account through the
provider's authorization form and the application's callback, then verifies its
workspace and logout. It never uses a password grant or fake provider success.

The authoritative JSON Schema, shared fixture and generated TypeScript type are
in [packages/workflow-schema](../packages/workflow-schema/README.md). Python adds
control graph and static binding checks to structural validation. These are
definition checks; installed execution availability is reported separately by
capabilities. To regenerate declarations after a schema change:

```sh
make generate-contracts
make check-contract-drift
```

Regenerate frontend HTTP types after backend changes with `pnpm --filter
@conceptflowai/web generate:api`; `make check-web` verifies their drift.

`make build` builds the nonroot API image with compiled frontend assets in a
separate Node build stage. Run artifact and runtime workers separately with their
own credentials. Use the synthetic restore drill to check database metadata and
versioned objects together in disposable fixtures. [Restore drill](operations/local-operations.md#synthetic-restore-drill)

For supported versions, feature flags, upgrades and packaged third-party
notices, see the [local release guide](operations/local-release.md).
