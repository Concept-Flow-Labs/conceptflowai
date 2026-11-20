# Contributor setup and verification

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
It signs in, runs a CSV report, downloads its PDF and checks the optional
database driver imports. macOS also requires the isolated function runner
to pass. Each matrix job tests split and coalesced IMAP responses over local TLS,
CSV/XLSX attachment recognition, and TLS and authentication settings for both
MySQL drivers. To run the connector test modules locally, select an interpreter
as shown below.

```sh
uv run --locked --python 3.15 pytest tests/unit/test_imap_source.py \
  tests/unit/test_connector_database.py tests/unit/test_connector_broker.py
```

Run `make help-dev` to list build, test and server commands. For independently
managed development services, see [server setup](#server-and-developer-setup).

## Targeted local verification

`make test-runtime-faults` runs the fixed runtime/IPC/transport/worker selections,
including real trusted-child deadline and parent-death checks. It then runs the
existing isolated `database` profile for durable outbox, leases, cancellation,
unknown delivery outcomes, revocation and recovery. This broader database suite
also checks related repository behavior.

`make test-security` runs fixed OIDC, graph/document, kernel, connection broker,
delivery permission and model-context/wire tests. It then runs the same disposable
PostgreSQL/Redis profile for HTTP authorization, tenant RLS, approval, quota and
lifecycle boundaries. Neither target certifies arbitrary-code isolation or a
hosted penetration test. The optional JSON/Python profile needs its separate
runner, SQL and browser acceptance described below.

Both commands require the existing locked environment and the local images listed
in [the integration harness guide](../infra/testing/README.md). Their integration
phase creates only UUID-labelled disposable resources and never uses development
database cleanup. It does not run providers, send messages or alter existing
account configuration. Object-store/report/restore journeys remain the separate
full storage profile. Use `make -n test-security` or `make -n test-runtime-faults`
to inspect exact recipes without running them. Running only a recipe's first
pytest command verifies its local selection, not the full target.

`seed-demo` and `test-e2e` are not implemented as success placeholders. The local
Keycloak realm already defines the public demo account, but seeding account data
and private workflows requires an explicitly selected disposable browser fixture
and authenticated application commands. The browser acceptance fixture supports
that real login and report journey through CUA; it is not a browser test runner.
A reproducible browser target needs that actual browser driver or a recorded
manual/CUA acceptance boundary. Frontend unit tests and HTTP OIDC tests do not
satisfy browser E2E. See [the browser profile](../infra/testing/README.md#separate-browser-acceptance-fixture)
for the available functional setup and its execution gates.

## JSON/Python workflow verification

`make test-unit` includes schema assignability, isolated-broker policy/transport,
function generation/approval/dispatch and JSON-trigger admission/HTTP contracts.
`make test-contracts` checks shared workflow fixtures in Python and JavaScript;
`make check-web` checks the typed authoring, preflight and trigger controls.
Mock/fake-engine tests are not proof of real container confinement or SQL RLS.

Run the isolated `database` profile for real trigger permission, replay, timer,
quota and archive/admission race checks; the normal profile also covers storage
and existing report journeys. No development database or dotenv file is used by
those fixtures. For actual Python execution, build the separate runner with
`make python-sandbox-build`, review the immutable image ID and follow
[broker setup](#enable-isolated-python-functions). Retain a real-engine
receipt for readiness, execution, timeout, cancellation, output bounds and owned
resource cleanup. Neither ordinary API image smoke nor a mocked broker replaces
that gate. Browser acceptance must exercise the saved schemas, proposal review,
exact source approval, typed preflight/run and JSON result for the same candidate.

The runner/image policy and privacy boundaries are recorded in
[ADR-012](adr/0012-json-python-workflows.md). Live provider model quality and hosted
sandbox review remain separate from deterministic integration coverage.

## Interpret planning evaluation scope

Planner instructions use the installed `average` operation name. Prompt
`report-planner-v4` adds aggregate1.1.0 whole-file totals and explicit Count
nonempty; the earlier v3 correction replaced the invalid `avg` spelling. The earlier oracle used `avg` in seven expected metric
fields, including one edit case; that spelling was invalid for the installed
manifest. Natural user wording remains unchanged and the original recorded runs
are retained. A corrected oracle does not retroactively relabel those records.

New evaluation reports use `planning_cases.v2.json` and a versioned scope
annotation for aggregate1.1.0. Whole-file grouping (`group_by: []`) is supported
for nonempty input. `count_nonempty` skips empty/whitespace strings and counts
zero; legacy `count` remains strict. The eight previously unavailable global
targets now have implementation support. Four v2 nonempty-count expectations use
the explicit approved operation, with blank/zero fixture coverage. All100 cases
remain in the target denominator; this is not a live-model quality pass.

Historical v1 targets and recorded verdicts stay unchanged. Annotating the legacy
1.0.0 contract still shows its eight unavailable global targets and strict-count
policy gap; annotating old count oracles against1.1.0 identifies the oracle-version
mismatch. The grouped-maximum case08 remains a recorded model-quality issue.
No version change rewrites original scores, grants a release pass or resets the
shared daily ledger. Use `--aggregate-version 1.0.0` for a legacy-contract sidecar.

To annotate an existing private checkpoint without model calls or modifying it:

```sh
uv run --locked python -m conceptflowai.planning.evaluation_scope \
  --checkpoint .cache/planning-evaluation/checkpoint-RUN_ID.json \
  --output .cache/planning-evaluation/scope-RUN_ID.json
```

The new mode 0600 sidecar preserves every target verdict, records the original
checkpoint hash and corpus-version difference, omits provider text/attempts and
never changes scores or grants a release pass. It refuses existing output files.
These notes never enter model context and do not expand the trusted runtime.

## Server and developer setup

This existing profile runs independently managed services and is useful for
server integration work, Keycloak identities and the Docker Python runner.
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
settings from the corresponding templates in `infra/env/`. `make env-init`
creates only missing core files; existing files are preserved without merging
or replacing their values. In particular, `.env` needs
`REPORT_NODES_ENABLED=true`; `.env.runtime` needs that flag and the separate
`OBJECT_STORE_RUNTIME_ACCESS_KEY`/`OBJECT_STORE_RUNTIME_SECRET_KEY` storage
identity. Both examples define `RUN_ARTIFACT_MAX_BYTES=104857600`. Inspect the
current schema and pending migrations before running `make migrate` with the
separate migration principal. Review any missing role grants or storage policies
as a scoped change; preserve existing credentials and bucket data. Do not rerun
the broad `make db-roles` script on an existing database or replace API credentials
with worker credentials. Optional worker setup remains separate from enabling a
feature. See [local operations](operations/local-operations.md) for recovery
and [local release](operations/local-release.md) for principal/migration gates.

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

These files are for the **server and developer setup** above. The standalone
`conceptflowai` command uses [one private JSON configuration](operations/local-release.md#configure-an-integration)
and creates its internal worker profiles automatically. Keep existing server
files when you still use that setup; they are not duplicates of the standalone
configuration, and the launcher does not import or migrate their credentials.

Public templates live together in [infra/env](../infra/env/). For the server setup,
`make env-init` creates the four missing core private files with owner-only
permissions (0600). It preserves existing files and their permissions, does not
print values, and starts no service. Run it from the repository root after
`make bootstrap`.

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

These files remain separate because each process has different permissions.
Workers never load the API's `.env`. Do not combine them into a shared file or
copy provider/session secrets into a worker that does not need them. Existing
root filenames and configuration precedence are unchanged: explicit process
environment variables override that process's own file. To customize a limit,
use the matching public template and configuration model; API settings are
listed in [api.env.example](../infra/env/api.env.example).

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

### Server sign-in

open `http://localhost:8000/api/v1/auth/login` after starting the API and identity
profile. The synthetic Keycloak account is `demo` with password
`conceptflowai-demo-local`; its verified contact is `demo@example.com`. These are
public development fixtures. The local Keycloak administrator is
`conceptflowai-admin` / `conceptflowai-admin-local`. Never use this realm or its
credentials in a hosted deployment. Startup imports a missing realm; an existing
realm is preserved, so later seed changes require deliberate administration.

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
sync with `http://localhost:8000`. In the server profile, configuration comes from private environment
files/environment variables; startup rejects unknown settings and unsupported
origins or limits. [api.env.example](../infra/env/api.env.example) documents the API settings.

The API, migration tool and each worker use separate restricted database/storage
principals. Never replace API credentials with worker credentials. Preserve
existing private files and data; adding a flag or key does not provision a role,
apply a migration or activate a service. See the [feature/principal gates](operations/local-release.md#feature-and-principal-gates)
before optional setup or upgrades. The public `infra/env/*.env.example` templates contain
local fixtures; real environment files, credentials and generated outputs remain
ignored. Create private files with restrictive permissions (`umask 077`).

### Optional service configuration

The table and `make` commands below apply to the **server profile**. Standalone
uses [one private JSON configuration](operations/local-release.md#configure-an-integration) and starts
its configured optional workers automatically.

| Service          | API/worker flag              | Separate worker configuration                                                                                      | Worker command                         |
| ---------------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------- |
| AI planning      | `PLANNING_ENABLED=true`      | [planning.env.example](../infra/env/planning.env.example) → private `.env.planning`                                   | `make planning-worker`                 |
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

These commands preserve existing files and leave optional features disabled.
They do not provision accounts, database roles or object-store permissions.
For the separately reviewed erasure operator, `ENV_SERVICES=operations` prepares
its placeholder configuration; it never enables purge. API and worker need
matching reviewed policies/flags, separately provisioned restricted principals
and current migrations. For initial local scheduler credentials, use
`make scheduler-setup`; do not pre-create `.env.scheduler` or use the utility to
replace an existing configuration. Do not rerun broad `make db-roles` on an
existing installation. No real sender or mailbox is preconfigured.

### Enable isolated Python functions

Standalone uses its separately pinned native policy automatically, with no Docker
image or socket. The following setup is for the **server profile**.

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
existing role passwords and use the normal [upgrade review](operations/local-release.md#upgrade-rollback-and-support).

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

Restart the API/runtime processes after reviewing configuration. To generate
functions, also enable Python and the same image ID in `.env.planning`, keep its
`REPORT_NODES_ENABLED` flag aligned with the API, configure the same planning policy
and start the planning worker. It needs no sandbox socket. Function tests and
preflight require a running broker; saving/reviewing drafts does not execute code.

For webhooks add `JSON_TRIGGERS_ENABLED=true` to `.env`. For JSON timers also set
`SCHEDULES_ENABLED=true` in `.env`; in `.env.scheduler` enable
`SCHEDULES_ENABLED`, `PYTHON_NODES_ENABLED` and `JSON_TRIGGERS_ENABLED`, set the same
`SANDBOX_IMAGE_DIGEST`, and align `REPORT_NODES_ENABLED` with the API. Start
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
See [ADR-012](adr/0012-json-python-workflows.md) for the execution, privacy and
trigger boundaries, and the [operations runbook](operations/local-operations.md)
for recovery.

**AI providers.** The operator selects exact models and endpoint origins, not the
browser. Seven tested protocol profiles cover `openai_responses`,
`anthropic_messages`, `gemini_interactions`, `azure_openai_v1`,
`openai_compatible_chat`, `openai_compatible_responses` and `ollama_chat`.
Each model/account requires its own verification. `OPENAI_API_KEY` supports the
default explicit OpenAI policy (`gpt-6-luna`); its presence alone does not enable
planning. There is no implicit provider fallback. Keep keys in private files.

`PLANNING_PROVIDERS` accepts a JSON array in each private API/worker file. This
shape illustrates an explicitly allowed local model; use its exact installed ID:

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

Cloud policies also require `api_key` and the exact reviewed HTTPS origin.
Optional model pricing fields are `input_microusd_per_million`,
`output_microusd_per_million`, `cached_input_microusd_per_million` and
`cache_write_microusd_per_million`. Missing input/output prices mean token-only
accounting, with unknown monetary cost. Review/pin a new
`PLANNING_POLICY_VERSION` when changing policy/prices; current-day policy resets
are rejected. Defaults cap workspace usage at USD 1 / 500,000 tokens per UTC day,
with at most three reserved attempts of USD 0.02 / 40,000 tokens per job, 4,096 output
tokens and 60 seconds per call. Unknown usage conservatively retains allowance.

`make planning-reconcile` recovers expired leases; `make planning-purge` expires
private planning content (default seven days, maximum thirty). Contract tests and
bounded synthetic OpenAI calls do not establish full live model quality. Review
[ADR-007](adr/0007-bounded-planning.md), the [AI evaluation runbook](operations/ai-evaluation.md)
and the current local Usage/budget records before additional live calls. Never reset
the live usage ledger.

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
further bounded by PDF expiry. See [ADR-008](adr/0008-post-run-delivery.md)
and [uncertain-outcome recovery](operations/local-operations.md#external-or-uncertain-outcomes).
Contract tests do not prove real sender authorization or inbox delivery.

**Recurring and mailbox services.** Review the exact published revision,
collection policy, recurrence and timezone before report-schedule activation;
each report occurrence needs a fresh file. JSON timers instead reuse their
explicitly saved values as described in [JSON starts](workflows.md#start-from-a-webhook-or-json-timer). For IMAP, configure `CONNECTION_PROVIDERS` with a
reviewed TLS endpoint/account/folder policy in API and worker, then grant explicit
user consent. Existing-message intake and polling each need their own review.
The adapter never changes/deletes messages. See [ADR-010](adr/0010-recurrence-and-fresh-inputs.md),
[web controls](../apps/web/README.md) and [worker recovery](operations/local-operations.md#work-does-not-advance).

### Files, versions and API contracts

CSV is UTF-8 (BOM allowed), comma-delimited, with nonempty unique first-row headers
and consistent row widths. Current upload ceilings are 25 MiB, 10,000 rows, 200 columns
and 10,000 characters per field. Previews are bounded and do not replace full
validation. XLSX uses one selected worksheet/header and bounded ZIP/XML inspection;
see [ADR-009](adr/0009-bounded-xlsx.md). Parsing occurs outside API handlers.

Artifacts expire after seven days by default. Worker cleanup removes eligible
expired/unreferenced versions; accepted runs temporarily pin exact input snapshots
through their bounded deadline. Expired links do not regain authorization through
a run pin. `make artifacts-cleanup` is an explicit one-shot cleanup; preserve
paired database/bucket state and pause cleanup during recovery. See
[private artifact design](adr/0003-private-artifacts.md).

Use the API's generated `/docs` for routes, payloads and current limits. Browser mutations
require the session, trusted Origin and CSRF token; independent webhook admissions
require their bearer token instead; drafts/publication use exact
ETags and idempotency keys. Published revisions pin installed implementation and
asset hashes. Exports are unresolved portable definitions and grant no authority.
The installed runtime is linear, with durable SQL state, bounded retries,
cancellation and separate private run access. Custom Python is admitted only
through the separately configured isolated profile, with one attempt per step.
See [publication](adr/0004-workflow-publication.md), [runtime](adr/0005-durable-runtime.md),
[filter contract](adr/0011-bounded-table-filter.md),
[JSON/Python profile](adr/0012-json-python-workflows.md) and the
[shared schema](../packages/workflow-schema/README.md).

## Checks and contracts

```sh
make check
make build-web
make test-contracts
make test-integration
make test-oidc
make compose-check
```

`make check` runs Python lint, formatting, strict type checks, isolated tests,
JavaScript contract tests, frontend lint/types/unit tests and generated declaration
drift checks. `make build-web` additionally compiles and bundles the browser app.
Integration
tests use the real services from `make dev-up` and the same `.env` configuration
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
linear graph and static binding checks to structural validation. These are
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
own credentials. Infrastructure image tags are pinned; release digest pinning
and hosted deployment remain release work. Native wheel packaging is available
through `make package`. Dedicated browser-test,
AI evaluation and local backup/restore checks are documented separately. The
[synthetic restore proof](operations/restore-proof.md) checks paired metadata
and native object recovery in disposable fixtures; it never authorizes promotion.
The [local operations runbook](operations/local-operations.md) covers safe
triage, worker recovery, uncertain outcomes and the remaining hosted-release gates.
See the [local release profile](operations/local-release.md) for supported
versions, feature flags, upgrade limits and packaged third-party notices, and the
[developer task guide](developer-tasks.md) for targeted verification commands.
