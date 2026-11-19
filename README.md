# ConceptFLowAI

Turn an ordinary-language request into an understandable, reusable workflow.

Implementation includes OIDC login, server-managed sessions, isolated personal
workspaces, private CSV/XLSX artifacts, persistent drafts, immutable publication and a
durable runtime. Installed report nodes parse CSV or a selected XLSX worksheet,
optionally filter rows with typed text/decimal predicates, calculate exact decimal
totals, render a trusted PDF and return a private download.
The compact local web app includes a graphical workflow editor, upload previews,
run history, fresh-input collections and reviewed recurring reports. Optional
services add bounded AI planning, reviewed report email and read-only IMAP intake.
Provider contracts are tested locally; real-account and model-quality evidence
have separate limits described below.
See [PROGRESS.md](PROGRESS.md) for package and feature status, verification
evidence, open decisions and the next implementation tasks.
The product and engineering requirements are in [PROJECT_SPEC.md](PROJECT_SPEC.md).

## Local setup

Prerequisites: Python 3.13, Node 22 (the tested version is in `.node-version`),
pnpm 10.11.0, uv 0.9.11, and Docker with Compose. Install
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
[pnpm](https://pnpm.io/installation) using their official instructions.
Dependencies are pinned in `uv.lock` and `pnpm-lock.yaml`.

The following commands are for a **fresh disposable database** and new local
environment files. `make db-roles` runs the complete role script, including
credential changes for existing development principals; it is not a resume step.

```sh
cp .env.example .env
cp .env.migrations.example .env.migrations
cp .env.artifacts.example .env.artifacts
cp .env.runtime.example .env.runtime
make bootstrap
make dev-up
make objectstore-up
make db-roles
make migrate
make identity-up
```

For an existing checkout, preserve your local environment files and add missing
settings from the corresponding examples. In particular, `.env` needs
`REPORT_NODES_ENABLED=true`; `.env.runtime` needs that flag and the separate
`OBJECT_STORE_RUNTIME_ACCESS_KEY`/`OBJECT_STORE_RUNTIME_SECRET_KEY` storage
identity. Both examples define `RUN_ARTIFACT_MAX_BYTES=104857600`. Inspect the
current schema and pending migrations before running `make migrate` with the
separate migration principal. Review any missing role grants or storage policies
as a scoped change; preserve existing credentials and bucket data. Do not rerun
the broad `make db-roles` script on an existing database or replace API credentials
with worker credentials. Optional worker setup remains separate from enabling a
feature. See [local operations](docs/operations/local-operations.md) for recovery
and [local release](docs/operations/local-release.md) for principal/migration gates.

Start these four long-running processes in separate terminals:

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
`make dev-down` stops those services
while retaining their volumes. Compose credentials are for disposable local data.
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

Core endpoints (additional planning, delivery, input, schedule, connection, usage,
notification and deletion routes are listed in generated `/docs`):

| Route                                                  | Behavior                                                                                                               |
| ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------- |
| `GET /health/live`                                     | Process liveness; does not contact dependencies                                                                        |
| `GET /health/ready`                                    | Bounded PostgreSQL/Redis checks and private/versioned storage checks when artifacts are enabled; failures return `503` |
| `GET /api/v1/capabilities`                             | Current local feature availability and configured limits                                                               |
| `GET /api/v1/auth/login`                               | Start authorization-code sign-in with PKCE                                                                             |
| `GET /api/v1/auth/callback`                            | Verify one-time login state and provider identity; issue a session                                                     |
| `GET /api/v1/auth/session`                             | Current user, session expiry and CSRF token                                                                            |
| `POST /api/v1/auth/logout`                             | Revoke the current session; requires CSRF header and trusted Origin                                                    |
| `GET /api/v1/workspaces`                               | List the signed-in user's workspace memberships                                                                        |
| `GET /api/v1/workspaces/{id}`                          | Read an authorized workspace; inaccessible IDs return `404`                                                            |
| `POST /api/v1/artifacts/uploads`                       | Reserve an owned CSV/XLSX upload and issue a signed PUT URL                                                            |
| `POST /api/v1/artifacts/{id}/complete`                 | Pin the uploaded object version and enqueue validation; `202`                                                          |
| `GET /api/v1/artifacts/{id}`                           | Owned metadata, state, expiry and safe validation error                                                                |
| `GET /api/v1/artifacts/{id}/preview`                   | Bounded JSON preview after validation                                                                                  |
| `GET /api/v1/artifacts/{id}/download`                  | Reauthorize and issue a short-lived link to the exact validated version                                                |
| `POST /api/v1/workspaces/{id}/workflows`               | Create a named empty/template-derived draft with an idempotency key                                                    |
| `GET /api/v1/workspaces/{id}/workflows`                | Filtered workflow library with your latest run and active schedule count                                               |
| `POST /api/v1/workspaces/{id}/workflow-import-preview` | Review a bounded portable JSON package against current installed capabilities; no workflow creation                    |
| `POST /api/v1/workspaces/{id}/workflow-imports`        | Create a named, unpublished draft from the reviewed package with an idempotency key                                    |
| `GET /api/v1/templates`                                | Authenticated installation template versions, prerequisites and current compatibility                                  |
| `POST /api/v1/templates/{version_id}/instantiate`      | Create a fresh unpublished draft from one explicitly reviewed template version                                         |
| `GET /api/v1/workflows/{id}`                           | Metadata and latest published revision number                                                                          |
| `POST /api/v1/workflows/{id}/archive`                  | Archive read-only and pause every schedule; exact lifecycle `If-Match`, idempotency key, no body                       |
| `POST /api/v1/workflows/{id}/unarchive`                | Restore without reactivating schedules; exact lifecycle `If-Match`, idempotency key, no body                           |
| `GET /api/v1/workflows/{id}/draft`                     | Saved definition, draft edit token and strong ETag                                                                     |
| `PATCH /api/v1/workflows/{id}/draft`                   | Apply a bounded domain edit batch with exact `If-Match`                                                                |
| `POST /api/v1/workflows/{id}/validate`                 | Contract, installed-code and artifact-reference blockers; no execution                                                 |
| `POST /api/v1/workflows/{id}/publish`                  | Publish the exact draft only after all publication checks pass                                                         |
| `GET /api/v1/workflows/{id}/revisions`                 | Bounded immutable history; optional `before` revision                                                                  |
| `GET /api/v1/workflows/{id}/revisions/{revision}`      | Exact immutable definition and pinned dependency hashes                                                                |
| `GET /api/v1/workflows/{id}/export`                    | Portable unresolved JSON package; optional `revision`                                                                  |
| `POST /api/v1/workflows/{id}/runs`                     | Atomically accept a pinned manual run; requires installed implementations                                              |
| `GET /api/v1/workflows/{id}/runs`                      | Bounded history of your runs for this workflow                                                                         |
| `GET /api/v1/runs/{id}`                                | Private input/output snapshots, state and run ETag                                                                     |
| `GET /api/v1/runs/{id}/steps`                          | Step state/attempt timeline                                                                                            |
| `GET /api/v1/runs/{id}/steps/{step_id}`                | Private step output and safe attempt history                                                                           |
| `GET /api/v1/runs/{id}/events`                         | Ordered bounded events; supports `after` sequence and `limit`                                                          |
| `POST /api/v1/runs/{id}/cancel`                        | Cancel using the exact current run ETag                                                                                |

Only `APP_ENV=development` and `test` are supported. The public application/API
origins must match and use a loopback host. Health and deployment capabilities are
public; session, workspace and workflow data require authentication. Hosted deployment is
not available at this stage.

Configuration loads from environment variables and `.env`; environment variables
take precedence. Database/Redis URLs are required and redacted from configuration
representations. Unknown `.env` keys, invalid origins, unsupported driver schemes
and limits outside the platform ceilings fail startup. `.env.example` documents
every currently supported setting. Sign-in requires both `OIDC_ISSUER_URL` and
`OIDC_CLIENT_ID`; confidential providers may additionally set `OIDC_CLIENT_SECRET`.
OIDC issuer URLs are local-only in this profile. Sessions expire after
`AUTH_SESSION_TTL_SECONDS` (default eight hours); login attempts expire after
`AUTH_LOGIN_TTL_SECONDS` (default ten minutes). Provider calls have a bounded
`AUTH_REQUEST_TIMEOUT_SECONDS`. Private artifacts require `ARTIFACTS_ENABLED=true`
and the `OBJECT_STORE_*` settings in `.env.example`; disabling the flag removes
artifact routes. Optional planning, delivery and IMAP providers use separate
operator-reviewed endpoint/account policies; they are not configured through OIDC.

`REPORT_NODES_ENABLED=true` enables the installed report kernel and requires
artifacts to be enabled. Set it in both API and runtime-worker environments;
disabling it keeps saved workflows readable but blocks report publication and
execution. Runtime storage credentials grant bounded source reads and generated
output writes separately from API and cleanup permissions.

## Optional AI planning

WP-09 adds **Describe a workflow** and **Suggest changes**. A proposal is reviewed
before it changes a draft. Publication and execution remain separate actions.
The installed planner builds manual CSV/XLSX reports. Select a validated workbook
worksheet and header row before requesting an XLSX plan. Unsupported workflow
email nodes, schedules, branches and date filtering are explained explicitly.

The versioned planner can propose a new text/decimal filter from an unfiltered
context when its literal values are present in your request or approved
clarification answers. Text remains verbatim; numeric constants use exact decimal
tokens. Unsupported or inferred values require clarification, and quoted empty
text represents an explicit empty-string match. Review the filter and scope
before applying it. Existing filtered workflows are edited directly in the graph;
their constants are not sent to a provider for further suggestions.

To enable local testing, preserve `.env`, add `PLANNING_ENABLED=true` and configure
an explicit provider/model policy (`OPENAI_API_KEY` supports the default policy).
Create ignored `.env.planning` from its example only if it does not already exist,
and use matching flag/provider/model policies in API and worker configuration.
After the separate restricted planning principal and reviewed migrations are in
place, run `make planning-worker` in a fifth terminal. Never put worker credentials
into the API configuration. Key presence by itself does not enable planning.
Bounded synthetic OpenAI calls have exercised authentication, schema and proposal
compilation; the full corrected live corpus and human quality review remain open.
See `PROGRESS.md` for the current evidence and daily budget before further calls.
No provider key belongs in the browser or a chat message.

The default explicit OpenAI policy selects `gpt-6-luna` with no provider fallback.
Local limits are USD1/500,000 tokens per workspace/day; each job reserves at most
three attempts of USD0.02/40,000 tokens, with at most two validation repairs,
4,096 output tokens and 60 seconds per call. Reservations are quota accounting,
not a provider invoice. Unknown dispatched usage retains the conservative attempt
allowance until a final usage receipt; retries never erase already spent usage.
Default retained planning content expires after seven days (maximum thirty).
`make planning-reconcile` recovers expired leases; `make planning-purge` removes
expired private prompts/results/repair checkpoints, retaining minimal hashes and
usage evidence. Raw model responses never become access-log messages.

The provider selection is an operator policy, not a client-supplied URL. Optional
`PLANNING_PROVIDERS` is a JSON array in each private environment file. Example for
an explicitly allowed local Ollama model (replace its exact installed model ID):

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

Cloud policies also require `api_key` in the private policy file and their exact
reviewed HTTPS origin. Never copy a real key into documentation. A model may
configure `input_microusd_per_million`, `output_microusd_per_million`, and
`cached_input_microusd_per_million`, and `cache_write_microusd_per_million`;
missing input/output prices explicitly mean
**token-only** accounting, with unknown monetary cost. Review and pin a new
`PLANNING_POLICY_VERSION` when changing policy/prices. Current-day budgets reject
policy resets; unreconciled actual overages block future admissions.

| Protocol profile              | Implemented contract                               | Live verification                                                         |
| ----------------------------- | -------------------------------------------------- | ------------------------------------------------------------------------- |
| `openai_responses`            | Official Responses + strict envelope + native SSE  | Bounded synthetic live evaluation; full corpus/human quality gate pending |
| `anthropic_messages`          | Official Messages + structured format + native SSE | No account configured                                                     |
| `gemini_interactions`         | Interactions v1 + JSON schema + native SSE         | No account configured                                                     |
| `azure_openai_v1`             | Reviewed Azure resource v1 Responses + native SSE  | No deployment configured                                                  |
| `openai_compatible_chat`      | Explicit allowlisted Chat protocol + native SSE    | Each endpoint/model needs its own verification                            |
| `openai_compatible_responses` | Explicit allowlisted Responses + native SSE        | Each endpoint/model needs its own verification                            |
| `ollama_chat`                 | Native chat/schema + NDJSON; opt-in loopback HTTP  | No local model configured                                                 |

All seven profiles have deterministic HTTP/stream contract tests. This does not
imply every model implements the same schema subset or generates correct graphs.
The UI polls durable jobs; raw streamed proposals are never applied. Only prompt,
current draft, selected validated **column names** and XLSX worksheet/header
selection enter model context; data rows, filenames, credentials and storage URLs
are excluded. External providers
require explicit consent. `PLANNING_EXTERNAL_PROCESSING_ALLOWED=false` disables
external models deployment-wide. `PLANNING_EXTERNAL_WORKSPACE_DENYLIST` is a JSON
array of workspace UUIDs with the same restriction; configure it in both API and
worker. Provider lists and submission/dispatch checks honor that workspace policy.

The current versioned 100-case synthetic corpus is `tests/fixtures/planning_cases.v2.json`.
The v1 corpus and historical live scores remain unchanged. Version2 covers the
approved whole-file and explicit Count nonempty behavior; offline fixtures do
not establish live model accuracy.
Its integrity and exact-decimal oracle tests establish coverage and known sample
results, not live accuracy. Replay recorded synthetic model outputs with:

```sh
python -m conceptflowai.planning.evaluation --responses recorded-responses.json --output evaluation.json
```

Input is a JSON array of `{ "case_id": "...", "candidate": "model JSON text" }`.
Reports separate valid contracts, semantic checks, missing cases and required
human review of business questions/capability explanations. Incomplete coverage
or pending review exits2; failed deterministic checks exit1. This command makes
no model calls. See ADR-007 for the wire envelope and authority boundaries.

`make eval-ai-fixtures` runs the deterministic corpus/oracle checks.
`make eval-ai-live` previews one synthetic case without a provider call; explicit
`AI_EVAL_ARGS='--execute'` opts into its bounded live evaluation. Shared daily
reservations survive crashes and unknown usage. See the
[evaluation runbook](docs/operations/ai-evaluation.md) for budgets, continuation,
private evidence and the human review gate.

## Optional reviewed report email

WP-10 adds a separate **Send report** flow after a successful private PDF run.
The server renders the exact sender, verified account recipient, subject, text
and authenticated application link before review. Approve that payload explicitly,
or create a separate bounded standing authorization for one immutable workflow
revision, execution hash, sender/account, verified address and template version.
Standing scopes have expiry, daily and total use limits. They are selected
explicitly when preparing a notice. A changed email address or source permission
pauses future dispatch; it never redirects an existing authorization.

The initial product sends link-only notices. PDFs, CSV rows, attachments, custom
bodies and additional recipients are excluded. The link requires the account's
normal application authorization and respects the PDF's ordinary expiry. A run
keeps its successful status while delivery has its own approval/submission status.
**Accepted** means the provider accepted submission; inbox delivery is a separate
external outcome. No real sender/service is configured in this workspace.

Create ignored `.env.delivery` from its example only if it does not already exist,
and configure matching reviewed `DELIVERY_PROVIDERS` policies in API/worker files.
After the separate restricted delivery principal and reviewed migrations are in
place, run `make delivery-worker`. `DELIVERY_ENABLED` defaults false;
a policy also requires the operator's `sender_verified=true` assertion after
completing provider/account verification. API and worker database principals stay
separate; worker credentials must not replace API credentials. There is no default
mail sender or implicit email provider. Keep provider keys/tokens in private files.

Example SMTP policy shape (placeholder values; verify the sender before enabling):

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

SMTP supports required STARTTLS or implicit TLS, certificate/hostname verification,
PLAIN and XOAUTH2. HTTP profiles are `resend`, `postmark`, `sendgrid`, `mailgun`,
`ses_v2`, `gmail` and `graph`; each pins its official operator-selected endpoint
and sender. Their native request/response contracts are covered by synthetic
HTTP tests; local TLS capture peers verify SMTP. Gmail/Graph need separately
obtained appropriate OAuth grants; adapters do not silently broaden scopes.
These contract tests do not establish live sender authorization or inbox delivery.
Read-only IMAP intake has its own reviewed grant lifecycle, described below.

The delivery worker records a durable dispatch marker before network IO and fences
late attempts. Unknown/lost responses become **Outcome unknown** and never return
to the send queue automatically. A new idempotency key cannot create a second
notice for the same run/action. Only a definitive rejection permits an explicit,
bounded retry of the same reviewed content. A Message-ID is trace metadata.
Resend's documented idempotency retention is 24 hours; other profiles make no
universal duplicate-safety promise. Reconciliation is a separate read-only action;
without verifiable provider evidence it retains the unknown outcome and directs
an operator to the provider's records. It never resends or assumes missing means
not sent. The current profiles report unavailable automated lookup explicitly.

Local limits default to 10 possible submissions per actor/day, 20 per workspace/day,
three explicitly requested attempts and a one-hour approval window within a
24-hour delivery lifetime, further bounded by PDF expiry. Unknown submissions
retain their quota charge. Waiting for approval holds no worker lease. `make
delivery-reconcile` recovers expired claims; it does not resend uncertain effects.
The private setup endpoint explains missing configuration or unverified addresses
while email is disabled. See generated `/docs` delivery routes and ADR-008 for
the exact state/approval boundary and future runtime continuation seam.

## Optional recurring reports and mailbox inputs

**Inputs** creates immutable CSV/XLSX collection policies. Explicitly enroll a
validated owned file; a sample upload is not enrolled automatically. **Schedules**
binds a compatible collection to one immutable published revision using reviewed
interval, daily, weekly or monthly recurrence and an IANA timezone. Activation
pins the execution/source policy and limits. Each occurrence needs a fresh eligible
item; a successful source parse consumes it even if a later step fails. Empty
queues and overlapping runs do not reuse the last file. Pause, attention states,
history and eligible explicit release remain available for recovery.

`SCHEDULES_ENABLED` defaults false. The scheduler uses its own ignored
`.env.scheduler` and restricted principal; once provisioned, run `make
scheduler-worker`. The scoped `make scheduler-setup` utility is for initial local
scheduler credentials, not for replacing an existing worker configuration.

**Connections** implements read-only TLS IMAP attachment intake for
operator-approved accounts/folders. Owner-scoped grants require exact activation
review; importing existing messages needs separate consent. CSV/XLSX attachments
pass the normal private scanner before compatible enrollment. Immutable source
receipts deduplicate across reconnects. Pause, permanent revocation, linked manual
retry and optional explicitly reviewed polling intervals preserve quotas and
uncertain outcomes. The adapter never changes or deletes mailbox messages.
`CONNECTIONS_ENABLED` defaults false; its separate worker uses `.env.connections`
and `make connection-worker`. No real mailbox account is configured. Local TLS,
protocol and isolated full-pipeline tests establish the implemented contract, not
real-account acceptance.

Google Drive/Sheets, Slack, Teams, Notion and general webhook connectors, plus
managed OAuth registration/token-refresh flows, remain later integrations. These
services do not add AI, email, waits or branching nodes to the linear runtime.
See [the web guide](apps/web/README.md) for activation/recovery controls, usage,
notifications and owner deletion plan/status; see [local operations](docs/operations/local-operations.md)
for worker and restore boundaries.

## Try the report in the browser

Sign in, create a named report from the library and open its saved definition.
The report page offers quick settings for the workflow name, grouping columns
and maximum input rows. Choose **Edit graph** to configure individual steps and
connections. **Describe a workflow** and saved-draft suggestions use configured AI
planning; successful runs offer separately reviewed email when configured.
**Inputs**, **Schedules** and **Connections** expose their setup/activation states.
Feature flags, current permissions and operator configuration govern availability.

Save this as a UTF-8 `sales.csv` and select it in the editor:

```csv
region,product,revenue
North,A,0.10
North,B,0.20
South,C,-0.10
West,Huge,9007199254740993.01
West,Small,0.09
```

Wait for file validation and inspect the bounded preview. Publish the saved
workflow, then choose **Run report**. The run page polls real step states, shows
computed metrics and offers **Download PDF** after completion. With the default
region grouping, the result is:

| region | revenue_total       |
| ------ | ------------------- |
| North  | 0.30                |
| South  | -0.10               |
| West   | 9007199254740993.10 |

Figures remain decimal strings without floating-point conversion. Refunds and
duplicate rows count normally. Empty or malformed required metric cells reject
the run; values must be plain decimal numbers without currency symbols,
thousands separators or exponents. A `currency` column uses three uppercase
letters; multiple currencies require currency grouping and are never converted.
The aggregation kernel supports exact count/min/max/average through trusted
workflow configuration; averages without a bounded finite decimal representation
fail explicitly rather than round. The quick settings keep the existing metrics; the graphical inspector can
configure sum, strict count, Count nonempty, min, max and exact average.

Choose **All input rows (one totals row)** to produce one totals row without grouping.
With a filter, this means the retained rows. This uses
`table.aggregate@1.1.0`, installed alongside the unchanged1.0.0 contract. Empty
sources and mixed currencies without currency grouping still fail explicitly.
**Count nonempty** skips empty/whitespace cells in its selected column, includes
zero and returns integer zero for an existing all-blank group. It does not clean
rows for other metrics; ordinary **Count** and numeric calculations remain strict.

New drafts use1.1.0. Existing calculations require an explicit upgrade review;
changing a name, row limit or source format does not upgrade them silently.
The bounded `set_node_version` edit preserves step identity/order/layout/bindings.
Review and publish a fresh revision after a deployment changes installed code.
Old published revisions and schedules keep their exact original pins; no schedule
is automatically redirected or reauthorized. An unavailable publication disables
Run report and explains the required review.

Saved drafts survive reloads. Select the source file again after reloading an
editor. Unsaved changes must be saved and published before a run; stale draft
tokens require an explicit reload. Cancel requests use the current run version.
Private results expire according to retention and download links are issued on
demand. See [apps/web/README.md](apps/web/README.md) for frontend checks and current
list limits. The actual browser sign-in/upload/publish/run/private-PDF journey
and exact totals have passed against local services. The graphical creation journey, exact results, stale-edit recovery and
malformed-decimal feedback have also passed browser verification. The tracker
records packaging and operational verification separately.

## Create a workflow graphically

Choose **Start blank workflow** in the library, name it and add steps from the
palette. The current installed palette contains **Read CSV**, **Read Excel
worksheet**, **Filter rows**, **Calculate metrics**, **Create PDF** and **Report result**. You can add steps with buttons or
drag them onto the canvas. Select a step to configure it; apply its settings before
saving the draft. The first step and report output have sensible defaults and
can be changed in the inspector.

Connect the parsed table to an aggregation, its metrics to a PDF, and the PDF artifact
to the report result. Aggregations can also feed another aggregation's table
input. Drag compatible handles or use the **From step** / **To step** selectors.
Connections set both data bindings and execution order. The supported graph is
linear, with one incoming/outgoing control connection per step. Branches, loops
and arbitrary code remain unavailable.

One optional **Filter rows** step belongs directly after the reader and before
the first calculation. Choose **All** or **Any**, an exact source column, text
or decimal comparison, operator and literal value. Apply its settings before
saving; an unconfigured column blocks publication. Text is case-sensitive and
never trimmed; empty text can be matched explicitly. Numeric comparisons reject
blank/malformed values anywhere in the source, including otherwise excluded
rows. Date/time filters and automatic cleaning are outside this version.
Filter insertion/removal reconnects its neighboring report steps and preserves
their identities and layout. A successful filter with no matches produces a
zero-row table; aggregation then reports `TABLE_EMPTY` and no PDF is produced.
Successful filtered PDFs state “Filtered rows: N of M; no temporal filter.”

**Save draft** persists the graph and node positions with an exact edit token.
Incomplete drafts can be saved; validation explains what still blocks publication.
Deleting a producer leaves unresolved references visible until repaired. A stale
save or publication requires **Reload saved draft**, with an explicit warning
before replacing local edits. Moving a node changes layout, not execution.

Once validation passes, choose **Publish saved draft**, then **Open report and
runs** to select a private CSV/XLSX and run the immutable revision. XLSX runs
require the worksheet and header row captured in the published reader. Run inspection uses
that pinned revision's labels and metric bindings, shows attempt history and safe
CSV row/column failures, and issues private PDF downloads. The fixed PDF template
supports at most 12 grouping and metric columns. Keyboard users can use the step
list, connection selectors and move buttons; compact screens provide separate
canvas/list/settings views.

## Reuse a workflow

The workflow library defaults to **Active** workflows. Choose **Draft**,
**Published**, **Archived** or **All** to change the server-side filter; load more
to continue that filtered list. Search matches the workflows already loaded.
Cards show ownership as **You** or **Workspace member**, alongside **Your last run**
and **Your active schedules**. Run and schedule summaries include only your records.

Choose **Archive workflow**, review its effects, then confirm. Archiving makes the
saved workflow read-only, blocks new runs and pauses all its schedules, including
those owned by other workspace members. Work already accepted can finish. History,
exports and saved-draft duplication remain available. **Restore workflow** permits
editing and new runs again; schedules stay paused until their owners explicitly
reactivate them. A duplicate is a fresh, active, unpublished draft.

API clients can use `state=active|draft|published|archived|all` on the library;
`active` is the default and `draft`/`published` exclude archived workflows. Archive
and restore commands require the current metadata's numeric `lifecycle_etag` as
`If-Match`, a stable `Idempotency-Key`, the usual CSRF/Origin headers and an empty
body. The lifecycle token is independent of the draft's UUID edit token. An exact
retry returns its original acknowledgement, even after a later state change;
fetch current workflow metadata before presenting the resulting state.

Open **Templates** or **Browse templates** in the workflow library to choose a
bundled example. Select its exact version and review the required columns, file
format, worksheet/header settings and current compatibility. The catalog includes
regional CSV reports with legacy/current versions, a regional XLSX report and a
whole-file CSV report with exact revenue sum and Count nonempty for products.
These are file-to-report examples; no external account is required.

Give the copy a name and choose **Create editable draft**. It gets a fresh identity
and stays unpublished until explicitly reviewed and published. Choose a new private
file before running it. If a version is incompatible with the current installation,
**Create setup draft** preserves its exact settings for repair; copying never
installs code or bypasses publication checks. Catalog updates do not change saved
workflows or automatically upgrade node versions. This installation-level catalog
is operator curated; user publishing, sharing and marketplace are later scope.

In the library's **Import workflow** panel, select an exported `.json` file up to
1 MiB of UTF-8 text. The server previews the package's name, steps, required inputs,
setup warnings and current validation issues. Review the preview, enter a
**New workflow name** and choose **Import as draft**. Standard installed CSV/XLSX report
templates can then use a newly selected private file. Unsupported steps or unresolved
inputs remain visible in a draft that needs setup before publication and report runs.

On a report page, **Duplicate saved draft** captures the saved server draft's export
and follows the same review/import process. Unsaved edits and layout are not copied.
Both paths retain supported step settings and exact node versions, while removing
private literal/default values, source files and account bindings. Connected accounts
and authorization scopes, published revisions, runs, approvals and schedules are
not transferred. The result has a fresh workflow identity and remains unpublished.

If creation returns an uncertain result, **Retry draft import** resends the same
captured package, name and request key; it does not reread the source draft. Check
the workflow library before starting another review. Package checksums detect
inconsistency, not authorship or trust. Import does not fetch URLs, install plugins,
upgrade node versions, publish, run or activate connectors. No new migration or
configuration is needed beyond the existing workflow setup.

## Local sign-in

Open `http://localhost:8000/api/v1/auth/login` after starting the API and identity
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

## Private CSV and XLSX artifacts

The local S3 service is the pinned, maintained [Silo release](https://github.com/pgsty/silo/releases),
a standalone AGPLv3 dependency. Its API and worker users have separate scoped
policies; only the worker can delete object versions. The API's bucket-read
permission also permits version listing under Silo's compatibility rules;
credentials remain server-side and no public API exposes that operation.
Production hosting, dependency-license review and storage operations remain
release gates.

1. Sign in and select your workspace from `GET /api/v1/workspaces`.
2. `POST /api/v1/artifacts/uploads` with `workspace_id`, `file_name`,
   `media_type: "text/csv"`, `size_bytes` and a lowercase hex `sha256` of the original
   bytes. Include `Origin`, `X-CSRF-Token` and a unique `Idempotency-Key`.
3. PUT the original bytes to `upload_url` with the returned `upload_headers`.
   Size, content type and SHA-256 are signed; preserve them exactly. This URL is
   valid for at most fifteen minutes. Repeating the same reservation key/body
   returns the same artifact; changing the body with that key returns `409`.
4. Complete the artifact, then poll its metadata. `SCAN_PENDING`/`SCANNING` means
   the separate worker has not finished. Use `make artifact-scan-once` to process
   one job or `make artifact-worker` for continuous processing.
5. Once `READY`, fetch its JSON preview or follow the download response's signed
   URL. Downloads preserve the original bytes and exact validated object version,
   even if a later upload overwrites the current storage key.

Artifact mutations require the same session, trusted Origin and CSRF token as
logout. Uploads require owner/admin/builder membership. Only the uploader can
read their file data; workspace membership alone does not grant another person's
preview or download. Inaccessible IDs return `404`; expired inputs return `410`.
Signed URLs are short-lived bearer capabilities: keep them private. Download
links last at most sixty seconds by default and never outlive artifact retention.

The current profile accepts UTF-8 CSV (including a BOM), comma delimiter and a
first-row header. It bounds file size (25 MiB), rows (10,000), columns (200), field
characters (10,000), preview rows (20) and preview JSON (64 KiB). Invalid encoding,
duplicate/empty headers, inconsistent row widths, disguised HTML/PDF/archive data,
size/checksum mismatches and exceeded bounds fail validation. Header-only CSV is
structurally valid with zero data rows; the report aggregation node rejects an
empty table when executed.
Preview truncation is explicit and does not stop validation of later rows.

`csv-structural-v1` is structural validation, not an antivirus service or a claim
that spreadsheet formulas are safe to execute. Formulas and HTML in cells remain
inert JSON strings; original downloads retain their exact content. The installed
PDF renderer escapes source text and uses only the bundled trusted template and
font assets. It performs no URL fetching or authored HTML/template execution.
Generated CSV exports remain future node work.
XLSX uploads use `.xlsx` and the exact MIME type
`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`. Inspection
returns bounded worksheet metadata; select an exact worksheet name and a physical
header row from 1–20. A sole visible eligible worksheet can be preselected; multiple
worksheets require a choice. Preview `GET /api/v1/artifacts/{id}/preview` accepts
`sheet_name` and `header_row`; it uses retained metadata and does not decompress
files in the API. The same selection is persisted in `file.read_xlsx`.

Stored numeric XML values retain exact decimals. Dates/times become ISO text
without guessing a timezone; serial 60 in the 1900 date system is rejected.
Formulas, including cached results, and error cells make a worksheet ineligible.
Macros, external data and active embedded content are rejected for the workbook.
Merged title cells wholly above the header are allowed; header/data merges are
rejected. The parser checks ZIP/XML structure and expansion bounds before using
openpyxl in a separate trusted process with a 30-second/512-MiB guard. These are
resource controls for the installed parser, not an arbitrary-code sandbox.
See [ADR-009](docs/adr/0009-bounded-xlsx.md) for limits and normalization policy.

No file parsing runs inside API request handlers.

Artifacts retain for seven days by default. Run `make artifacts-cleanup` to expire
metadata/previews and collect expired or unreferenced object versions older than
the one-hour grace period. Continuous workers run cleanup periodically. Large
cleanup batches return an opaque `next_cursor`; continue with
`python -m conceptflowai.artifacts.worker --cleanup-once --cursor <cursor>` using
the locked environment. One janitor is recommended; additional validation workers
can use `--no-cleanup`. Expired native cursors restart safely from the beginning.
Cleanup always rechecks current database references and defers listing anchors.
Keep the worker database and bucket paired; pause cleanup during restore or
reconciliation. Accepted runs now pin their exact input snapshots through a bounded run deadline.
The locking expiry sweep releases ordinary metadata only after those pins allow
it; physical cleanup waits for the metadata transition before deleting canonical
snapshots. Ordinary expired file links remain unavailable to new requests.

The bucket allows browser CORS only for HTTP/HTTPS `localhost:8000`, supported
methods and the signed headers. If changing public origins, update the OIDC client
callbacks and bucket CORS together. `.env.artifacts.example` documents worker
settings, including `ARTIFACT_DATABASE_URL` and separate
`OBJECT_STORE_WORKER_ACCESS_KEY`/`OBJECT_STORE_WORKER_SECRET_KEY` aliases.

## Workflow drafts and publication

After `make migrate`, create a workflow with
`POST /api/v1/workspaces/{workspace_id}/workflows`. Send JSON such as
`{"name":"Sales report","description":"Regional totals"}` with `Origin`,
`X-CSRF-Token` and `Idempotency-Key`. An optional `definition` can contain a
workflow template. The server always assigns a fresh workflow identity and draft
revision zero. Empty graphs and incomplete node configuration can be saved; the
response reports their validation issues. Creation retries with the same key and
body return the same workflow; a changed body conflicts.

Read `/api/v1/workflows/{id}/draft` and preserve its quoted `ETag`. Send that exact
value as `If-Match` when patching. For example:

```json
{
  "operations": [
    {
      "op": "update_node_config",
      "node_id": "aggregate",
      "changes": { "group_by": ["region", "product"] }
    }
  ]
}
```

Edits are atomic batches of up to 100 domain operations. Supported operations are
`add_node`, `remove_node`, `update_node_config`, `set_node_version`, `set_binding`, `connect_control`,
`disconnect_control`, `set_metadata`, `set_input_schema`, `set_outputs`,
`set_policy`, `set_layout` and `set_entry_node`; their exact fields are in OpenAPI.
Configuration changes merge top-level keys. Removal clears control edges and
leaves data references as visible validation issues until repaired. Every accepted
edit returns a new token and impact summary. Stale tokens return `409`; a missing
precondition returns `428`; weak, wildcard or multiple ETags return `422`. Retry
an uncertain edit by reading the saved draft and reconciling its token/content.
The whole definition is bounded to 1 MiB/32 levels with finite, valid Unicode JSON.

All active workspace members may read workflow definitions. Only owner/admin/
builder members may create, edit or publish. Definitions contain configuration;
artifact data remains uploader-only. Publication rechecks literal artifact
references for the publisher, workspace, validation state and expiry in the same
database transaction. Runtime acceptance and result commits check current input
authorization again. Workflow creator attribution remains after membership revocation;
revocation removes access while shared history remains available to other members.

The installed report kernel includes `file.read_csv`, `file.read_xlsx`, `table.filter`, `table.aggregate`,
`report.render_pdf` and `artifact.output` when `REPORT_NODES_ENABLED=true`.
Capabilities report the installed types and execution availability. Disabling
the flag or referencing absent code produces `NODE_IMPLEMENTATION_UNAVAILABLE`;
HTTP requests and workflow templates cannot install code.

Publication requires the exact `If-Match`
and an `Idempotency-Key`, revalidates the draft, pins code/manifest/template
asset digests, and atomically creates a monotonically numbered immutable revision.
It rotates the draft token without changing the saved draft's revision zero.
Retries using the original publication key/token return the original revision;
changed commands conflict. Display/layout changes preserve the definition hash;
operational settings or pinned code/assets change the execution hash. Published
revision numbers, draft tokens and graph schema versions are separate values.
A published revision alone never activates a schedule or starts a run.

Exports are private attachment responses with `no-store`. They include safe
registered configuration, schemas and node dependencies, while removing source
identity, connection IDs, layout and literal input/output values. Literal values
become explicitly unresolved form inputs; schema sample constraints are removed.
The compatibility manifest lists unresolved bindings/connection aliases and never
grants activation. Unsupported input-schema shapes return a safe export error.
Credential-shaped fields, signed URLs and obvious bearer/private-key material are
rejected on draft admission. Review authored names, descriptions, column labels
and configuration before sharing: arbitrary secrets pasted into prose cannot be
reliably detected. An export digest detects changes; it grants no authority.

Filtered workflows currently disable export, duplication and import through that
portable sanitizer: filter constants need a reviewed unresolved-parameter format
before they can leave the private definition. Saved definitions and private
report runs remain available; this restriction never removes a filter silently.

To preview an import, send the original file text as `package_json` to
`POST /api/v1/workspaces/{workspace_id}/workflow-import-preview` with `Origin` and
`X-CSRF-Token`. The raw package is limited to 1 MiB of UTF-8 text. The server checks
the closed export envelope and original checksum, independently sanitizes the
definition and checks the current installed registry. The response reports required
inputs, fixed setup warnings, validation issues and the reviewed `document_hash`;
preview creates no workflow or runtime resources. Compatibility declarations in a
package do not grant access or establish installed code.

Send the same `package_json`, that hash as `reviewed_hash` and an explicit `name`
to `POST /api/v1/workspaces/{workspace_id}/workflow-imports`, adding an
`Idempotency-Key`. Import reparses and sanitizes the package, rechecks the current
editable role and workspace lifecycle, and uses the existing transactional draft
creation path. Retry the exact captured body/key after an uncertain response.
Unknown node versions and unresolved bindings can remain incomplete drafts;
publication independently rechecks the current installed code and permissions.
Import never publishes or activates resources, and stores no raw package text.

Catalog copies use `POST /api/v1/templates/{template_version_id}/instantiate`
with `workspace_id`, `name` and the listed `document_hash` as `reviewed_hash`, plus
`Origin`, `X-CSRF-Token` and `Idempotency-Key`. The server looks up the verified
shipped version rather than accepting a definition from the client, independently
sanitizes it and reauthorizes creation. A stale reviewed hash returns
`TEMPLATE_REVIEW_CHANGED`; an uncertain response should retry the same selected
version/body/key. Exact version and package hash participate in the operation's
idempotency digest. No migration, new role or external service is needed.

Draft restoration, archival and draft test-runs remain later lifecycle work.
Recurring activation is handled by the separate scheduling service described
above. See [ADR-004](docs/adr/0004-workflow-publication.md).

## Durable manual runtime

The runtime supports manual, linear, single-step-at-a-time workflows. The
installed report kernel executes the shared CSV/XLSX-to-PDF definitions. Parser and
aggregate outputs are private typed JSON table artifacts; complete metrics are
passed to the PDF node within explicit bounds. Previews may be truncated with a
visible flag; required node output is never silently truncated. The source file,
table schema fingerprints and generated artifacts retain bounded provenance.

A run request has this shape:

```json
{ "revision": 1, "inputs": { "sales_file": "<owned CSV artifact UUID>" } }
```

Send `Origin`, `X-CSRF-Token` and `Idempotency-Key`. The API validates the exact
revision's code/manifest/template hashes, form schema, current role and owned
READY input artifacts. One PostgreSQL transaction commits the run/input snapshot,
steps, initial outbox wakeup/event, workspace capacity reservation and retention
pins. The response is `202` with a polling `Location`; no workflow work runs in
HTTP handlers. Repeating the same key/body returns the accepted run; changed
inputs conflict. Owner/admin/builder/operator roles can start their own runs.
Run payloads, step outputs and events remain initiator-only with active membership,
including within shared workspaces. A workspace administrator receives no implicit
access to another member's private file/run data.

Use `make runtime-worker` in a separate terminal for execution, wakeup dispatch and
reconciliation. One-shot commands are `make runtime-once`,
`make runtime-dispatch` and `make runtime-reconcile`. Workers claim durable SQL
state, record attempts/input digests, then execute trusted nodes in bounded child
processes outside transactions. Parents heartbeat leases and terminate children
on cancellation, lease loss or attempt deadline; a child watchdog stops orphaned
work if its parent is killed. These trusted processes are not an arbitrary-code
sandbox. Only installed side-effect-free deterministic nodes are admitted.

Result commits check the current fence, authorization and hard deadline, then
atomically save the result, advance the next step and add its wakeup/event. Safe
transient failures and abandoned leases retry with bounded exponential backoff
and jitter, at most three attempts. Invalid input, revoked authorization and
unclassified node errors do not automatically retry. Reconciliation rotates fairly
through active runs, recovers expired leases/due retries, repairs missed wakeups,
and settles abandoned cancellation/expiry. Redis contains only bounded identifier
hints; lost/duplicate hints and transport outages do not remove accepted SQL work.

The initial policy caps each run at 1,800 seconds (or a lower configured/graph
limit), each step at its installed manifest timeout and one active step per run.
`RUNTIME_MAX_ACTIVE_RUNS` reserves up to ten active runs per workspace atomically
across initiators. It is shown in capabilities. Pins retain physical input versions
only until the immutable run deadline and release on a terminal state. Expiry still
blocks new ordinary artifact previews/download links; pins grant no new access.

Cancel with `POST /api/v1/runs/{id}/cancel`, CSRF/Origin and the exact quoted run
`ETag` as `If-Match`. This uses a separate integer state version from the draft
edit token. A queued run cancels immediately; an active run becomes
`CANCEL_REQUESTED` and its next fenced heartbeat/result or expired-lease
reconciliation settles `CANCELLED`. Completed steps remain historical and no
cancelled attempt can publish late output or start another step.

The linear execution kernel does not include draft test-runs, failed-run resume,
external-effect/approval waits, loops, branches, AI nodes, billing or arbitrary
code. Planning, recurring admission and reviewed post-run email are separate
services with their own authorization and durable state. The
Temporal comparison included an actual interrupted-worker/devserver-restart spike;
[ADR-005](docs/adr/0005-durable-runtime.md) records why the current narrow profile
uses one PostgreSQL authority and when that decision must be revisited.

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
in [packages/workflow-schema](packages/workflow-schema/README.md). Python adds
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
and hosted packaging remain release work. Dedicated browser-test,
AI evaluation and local backup/restore checks are documented separately. The
[synthetic restore proof](docs/operations/restore-proof.md) checks paired metadata
and native object recovery in disposable fixtures; it never authorizes promotion.
The [local operations runbook](docs/operations/local-operations.md) covers safe
triage, worker recovery, uncertain outcomes and the remaining hosted-release gates.
See the [local release profile](docs/operations/local-release.md) for supported
versions, feature flags, upgrade limits and packaged third-party notices, and the
[developer task guide](docs/developer-tasks.md) for targeted verification commands.

## Continuing development

Read [AGENTS.md](AGENTS.md), [PROGRESS.md](PROGRESS.md), and the relevant sections
of the specification before editing. Update the tracker with actual completed
subtasks, command results and remaining work after every implementation session.
Architecture choices and gates are recorded in the
[foundation ADR](docs/adr/0001-foundation.md) and
[identity/tenancy ADR](docs/adr/0002-identity-tenancy.md), plus the
[artifact ADR](docs/adr/0003-private-artifacts.md) and
[workflow publication ADR](docs/adr/0004-workflow-publication.md) and
[durable runtime ADR](docs/adr/0005-durable-runtime.md).

### Local operator erasure and recovery

Owner requests fence new work; physical deletion requires the separate restricted
operator environment and an independently authenticated erasure journal. Review
[the workspace-erasure runbook](docs/operations/workspace-erasure.md) before using
the explicit plan, record, purge or restore-fence commands. `make operations-help`
prints the CLI without connecting to a service. No live erasure has been executed;
`PROGRESS.md` records each schema and acceptance checkpoint.
