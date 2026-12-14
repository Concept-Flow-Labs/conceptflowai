# Local release and support boundary

ConceptFlowAI runs as a single-owner standalone application. This guide covers
installation, integration settings, runtime limits and upgrades.

## Native wheel installation

Install the wheel in a Python 3.13 or newer environment, then
[configure PostgreSQL](#configure-postgresql) before starting the application.
[Installation instructions](../../README.md#install-and-start)

New installations use username `admin` and password `admin`. Existing installations
keep their saved password. Run `conceptflowai login` to display the username and password.
Infrastructure passwords and keys remain generated per installation.

To switch Python versions, stop the app, create a new virtual environment with
the desired interpreter, install the wheel there and start it with the same app
home and database. Workflow records live in PostgreSQL and local result files
live in the app home. Published revisions
record their execution environment, including the Python version. Validate and
republish workflows whose installed implementation has changed, then review
any schedules or webhooks that point to an older revision.

The profile connects to your PostgreSQL server and uses scoped database roles and row security, private
local versioned objects, a local owner sign-in flow and SQL-polling workers.
Docker, Redis, Keycloak, S3 and Node are not runtime prerequisites for this profile.
Node/pnpm are needed only when building the browser assets from a checkout.

We installed the same wheel into fresh macOS ARM64 environments with standard
CPython 3.13.4, 3.14.4 and 3.15.2. Each completed sign-in, CSV validation,
exact-decimal aggregation, private PDF download, isolated Python execution,
authenticated webhook replay and a naturally due scheduled run. The optional
MySQL adapter read and wrote data over verified TLS on all three versions.

On Debian Linux ARM64, a clean CPython 3.15.2 install completed the CSV-to-PDF
workflow and loaded the optional database drivers. Linux Python steps require
a working bubblewrap policy. The test container lacked that facility, so
Linux Python execution still needs verification on a host that provides it.
Windows native standalone is unsupported.

Standalone generates one private home and `config.json`, launches distinct
restricted workers, and preserves data on stop. For AI, the launcher recognizes
provider keys in the launch folder’s `.env` and in its process environment.
Configure IMAP in `config.json`. The local owner has no verified email address for report notices. Native workspace erasure and
live multi-user/provider certification are not asserted. A future schema or
PostgreSQL major-version change requires a reviewed migration/backup procedure;
startup checks the schema version before launching workers.

`make package` builds the wheel and a source archive containing the compiled
frontend. The CI workflow makes both files available as build artifacts.

### Configure PostgreSQL

Create a dedicated, empty database on a PostgreSQL server you administer. In
the folder where you will run ConceptFlowAI, create a private `.env` file and
set the administrator's database URL. For example:

```dotenv
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@127.0.0.1:5432/conceptflowai
```

Use your database name and credentials. URL-encode special characters in the
password. For a remote server, use `sslmode=verify-full` and configure the
server's CA with `sslrootcert` if needed. [PostgreSQL TLS settings](https://www.postgresql.org/docs/17/libpq-ssl.html)

Run `conceptflowai init-db` once. The migration chain needs a PostgreSQL
superuser to create restricted roles and assign function ownership. The
initializer checks that the database is empty and refuses to replace existing
ConceptFlowAI roles. PostgreSQL role names are cluster-wide, so each standalone
installation needs a server where those names are available. The API and workers
receive separate generated credentials. Use the same `.env` directory and
installation home for subsequent launches.

To keep data from an older bundled-database installation, back up and restore
its database and matching role credentials to your PostgreSQL server, and use
the same installation home. Run `conceptflowai upgrade` if the restored schema
needs migrations. Starting against an empty database creates a fresh workspace
after initialization.

### Launcher commands

```sh
conceptflowai init-db                # prepare the database from .env
conceptflowai start
conceptflowai status
conceptflowai login                 # show this installation's username and password
conceptflowai config                # print the private configuration file path
conceptflowai stop                  # stop this owned installation from another terminal
conceptflowai upgrade              # apply bundled migrations to the stopped installation
conceptflowai doctor
conceptflowai start --port 8080 --no-browser
conceptflowai start --home "$HOME/my-workflows" --port 0 --no-browser
conceptflowai start --python required  # require native confinement to pass
```

When replacing an earlier local wheel with the same version, activate its virtual
environment and reinstall the application:

```sh
python -m pip install --force-reinstall --no-deps /path/to/conceptflowai-0.1.0-py3-none-any.whl
```

For a schema upgrade, stop the installation and back up its database and home directory
before running `conceptflowai upgrade`. The command locks the installation,
uses the database administrator configured in `.env`, and runs the migrations before normal
startup. Use the same `--home` on all commands for a custom installation.

The explicit `conceptflowai standalone` command remains an equivalent launch
alias. Use the same `--home` with every command for a custom installation.
`--port 0` selects an available port and prints its URL. Existing directories must be owned
by you, private (0700), and either empty or initialized by this launcher. The
launcher refuses an occupied port or a conflicting running installation.
Run it as your ordinary user, without `sudo`.

### Configure an integration

Private file retention, JSON timers, connector catalog and JSON
triggers start automatically. Python functions start only when the native
confinement probe succeeds; `--python disabled` explicitly leaves them unavailable.
AI and IMAP intake require configuration.

#### AI provider keys

Put any of these keys in a private `.env` file in the folder where you run
`conceptflowai start`, or export the variable to the launcher’s environment.
Use a regular UTF-8 file up to 1 MiB and enter the key value directly. The
variable name selects the provider. Restart the app after editing the file.

| Provider | Provider ID | Key | Preset model | Provider guide |
| --- | --- | --- | --- | --- |
| OpenAI | `openai` | `OPENAI_API_KEY` | `gpt-6-luna` | [OpenAI model guide](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| Anthropic (Claude) | `anthropic` | `ANTHROPIC_API_KEY` | `claude-haiku-5-5` | [Claude model guide](https://platform.claude.com/docs/en/models/haiku-5-5/overview) |
| Google Gemini | `gemini` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `gemini-3.8-flash` | [Gemini setup](https://aistudio.google.com/docs/get-started) |
| Microsoft Azure OpenAI | `azure` | `AZURE_OPENAI_API_KEY` | Your deployment name | [Azure model requirements](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs) |
| Amazon Bedrock | `bedrock` | `AWS_BEARER_TOKEN_BEDROCK` | `openai.gpt-6-luna` in US East (N. Virginia) | [Bedrock model and region](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-6-luna.html) |
| Cohere | `cohere` | `COHERE_API_KEY` | `command-a-plus-05-2026` | [Cohere API guide](https://docs.cohere.com/docs/compatibility-api) |
| DeepSeek | `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` | [DeepSeek API guide](https://api-docs.deepseek.com/guides/responses_api/) |
| Mistral AI | `mistral` | `MISTRAL_API_KEY` | `mistral-small-2603` | [Mistral model guide](https://docs.mistral.ai/models/mistral-small-4-0-26-03) |
| Groq | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-20b` | [Groq model guide](https://console.groq.com/docs/model/openai/gpt-oss-20b) |
| xAI | `xai` | `XAI_API_KEY` | `grok-4.3` | [xAI model guide](https://docs.x.ai/developers/models/grok-4.3) |
| OpenRouter | `openrouter` | `OPENROUTER_API_KEY` | `openai/gpt-6-luna` | [OpenRouter model guide](https://openrouter.ai/openai/gpt-6-luna) |
| Together AI | `together` | `TOGETHER_API_KEY` | `Qwen/Qwen3.5-9B` | [Together structured outputs](https://docs.together.ai/docs/inference/chat/structured-outputs) |
| Fireworks AI | `fireworks` | `FIREWORKS_API_KEY` | `accounts/fireworks/models/kimi-k2p5` | [Fireworks structured outputs](https://docs.fireworks.ai/structured-responses/structured-response-formatting) |

For Anthropic, use a workspace-scoped key so the provider can identify the
workspace from the key alone. [Claude API authentication](https://platform.claude.com/docs/en/manage-claude/authentication)

Use one Gemini variable. When both are set in the same source, `GOOGLE_API_KEY` takes precedence.

Azure keys belong to a specific resource. Set all three values using your
resource URL and the deployment name from your Azure account.

```dotenv
AZURE_OPENAI_API_KEY=your-key-here
AZURE_OPENAI_ENDPOINT=https://YOUR-RESOURCE.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=your-deployment-name
```

In the graph editor, open **Describe a workflow or step** under **AI activity**
and check **Model provider** and **Model**. Each configured provider offers a
default model or, for Azure, the deployment you supplied. Your account needs access to that
model to make a request. Review the context and submit when ready. Each request
uses the provider you select. The Groq, Bedrock, and Together AI presets return the completed
structured response in one piece.

If you previously copied a template with `PLANNING_ENABLED=false`, remove
that line to enable discovery or keep it to disable AI. To block external
model processing, set `PLANNING_EXTERNAL_PROCESSING_ALLOWED=false`.

#### Custom models

In the same private `.env`, set `PLANNING_ENABLED=true` and supply
`PLANNING_PROVIDERS` as a JSON array. For example, to offer two models from
a local Ollama installation, replace the two IDs with models you have installed.

```dotenv
PLANNING_ENABLED=true
PLANNING_PROVIDERS='[{"id":"ollama","label":"Ollama","profile":"ollama_chat","endpoint":"http://localhost:11434/api/chat","allowed_origins":["http://localhost:11434"],"allow_local_http":true,"models":[{"id":"model-a","label":"Model A"},{"id":"model-b","label":"Model B"}]}]'
```

Restart the app and select the provider in the canvas to see its models.
Each policy supports 1–20 models. For a cloud provider, specify its HTTPS
endpoint, allowed origin, protocol and `api_key` in its policy. Use literal
values in the JSON. A custom policy replaces the preset for the same provider
ID. Other configured provider keys continue to offer their presets.

#### Advanced configuration

Run `conceptflowai config` to find the installation's private `config.json`.
You can keep provider settings there across launch directories. The example
below shows a `planning` section alongside the existing `format` field.
Use your own key and preserve any other sections.

```json
{
  "format": "conceptflowai-native-config-v1",
  "planning": {
    "planning_enabled": true,
    "openai_api_key": "YOUR_OPENAI_API_KEY"
  }
}
```

Existing installations can keep `planning_providers` in this file. An explicit
list here takes precedence over the launch environment and suppresses discovery
of provider keys from the shell and `.env`.

Set models, endpoints and budgets for your account; contract-tested adapters do not
establish live account access. For mailbox intake, use the policy fields in the [IMAP example](../../infra/env/connections.env.example) in the private `connections` section. For service accounts, follow the [connector setup](../connectors.md#operator-setup).
For IMAP and connector policy `owner_user_id`/`workspace_id`, `"local"` selects this
installation's owner/workspace. A configured connector still needs the normal
in-app connection grant and explicit approval before a create/update action.

Stop and restart standalone after editing. Keep `config.json` private (0600).
Shared file/table limits set in `api` are applied consistently to the scanner,
runtime and optional IMAP worker.
The launcher validates the settings, creates separate private worker profiles,
and supplies real provider credentials only to the matching worker. The API gets
masked policy metadata. For recognized AI settings, an explicit `config.json`
value takes precedence over an exported variable, followed by the value in the
launch folder’s `.env`. The launcher generates restricted database role
passwords, storage keys and broker pins. Keep `installation.json` and
`profiles/` private.

The complete installation directory contains credentials and user data. Preserve
it when resuming; a backup must cover the stopped database and private object files
together. Files and outputs still follow the configured retention periods. This
single-owner local profile does not provide a verified email address, so reviewed
email delivery is unavailable. The native Python runner uses `sandbox-exec` on macOS and
`bwrap` on Linux. Before enabling Python steps, it checks that the operating
system blocks private-file access, network connections and process creation.
The parent process monitors memory, thread counts and the execution deadline.
Run `conceptflowai doctor` to check availability on your computer.

## Current profile limits

| Area            | Default boundary                                                                                                                                                            |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Reports         | Manual/activated linear CSV or selected XLSX worksheet → optional text/decimal filter → exact aggregates → PDF; no arbitrary Python, branches, loops or email workflow node |
| JSON workflows  | Supports typed inputs and results, Python Actions, connector operations, AI Nodes, field mapping, conditions with paired merges, and [parallel paths with explicit joins](../workflows.md#parallel-paths-and-joins). Python Actions run in a sandbox and connectors use the scoped broker. |
| Recovery        | Eligible failed linear and exclusive-branch workflows can be resumed manually from saved checkpoints. See [Resume a failed workflow](../workflows.md#resume-a-failed-workflow) for eligibility and write safeguards. |
| Connectors      | Versioned operations with exact account, resource, and field policies. One explicit page, 256 KiB JSON or 96 KiB binary, up to 30 seconds and 3 requests. Writes require exact approval and automatic replay is disabled. See the [connector catalog](../connectors.md). |
| Function bounds | 64 KiB source, 256 KiB input/output each, depth 32 and 10,000 values. The native runner monitors a 256 MiB memory limit and a 16-thread limit.                               |
| JSON starts     | Authenticated manual inputs or owner-activated bearer webhook/fixed-input timer; exact revision, schema, implementation and authorization rechecks                          |
| Upload/table    | 25 MiB, 10,000 data rows, 200 columns; selected XLSX header row 1–20; unsupported active content/formulas reject                                                            |
| Runtime         | 100 nodes / 200 edges, 10 active runs per workspace, 30-minute run deadline, 100 MiB run artifact allowance                                                                 |
| Fresh inputs    | 20 schedule bindings per workspace, 1,000 pending collection items; one immutable validated source is consumed by one successful parse                                      |
| AI planning     | 500,000 tokens per workspace UTC day and 40,000 per attempt. Priced models also use the USD 1 daily cap and USD 0.02 reservation per attempt. Up to three attempts per job. |
| Report notice   | Unavailable for the standalone owner account, which has no verified recipient address                               |
| IMAP intake     | Reviewed read-only TLS account; up to five messages / 25 MiB per import, one active import by default, 5,000 bounded requests per policy/day                                |
| Retention       | Source/planning content defaults to seven days, bounded by configured ceilings and active pins; signed links retain their short capability lifetime                         |

Configuration can lower these limits; selected ceilings and immutable policy
snapshots remain authoritative. XLSX uses bounded stored values and explicit
worksheet/header selection rather than formula calculation. Provider adapters and
synthetic tests do not establish that a real account, OAuth registration, sender,
mailbox or model quality review is complete. Connector implementations require
the launcher-managed broker, an account policy and an active user grant; installed code does not imply a connected account. See the
[complete capability and setup guide](../connectors.md).
Function generation uses the configured planning provider and budget. Users
review the proposed source before accepting it. Python steps execute in the native runner after its isolation checks pass.
[Python function authoring](../workflows.md#create-a-python-function-workflow)

## License inventory and reproducible browser notices

The application retains its existing MIT license; this does not relicense its
dependencies or infrastructure services. `pnpm-lock.yaml` records resolution and
integrity, while installed package metadata supplies license declarations/texts.
The web UI serves Space Grotesk from the application bundle. The font's SIL
Open Font License is included in the notices generated by the production build.

```text
apps/web/dist/assets/THIRD_PARTY_NOTICES.txt
```

The deployed web app and Vite development server both serve notices at
`/app/assets/THIRD_PARTY_NOTICES.txt`. The production build generates the file
after Vite builds the app. The development command generates the same content
before Vite starts. Generation runs offline using
pnpm10's production dependency closure, copies the application license and actual
upstream LICENSE/LICENCE/COPYING/NOTICE files, and sorts exact names/versions.
It includes source references, content hashes and the lockfile hash, without
timestamps or host paths. Missing license declarations/texts fail the build.
Development-only packages are excluded; production peers/types can be included
even when a bundler emits none of their bytes.

One explicit exception covers `react-compiler-runtime@1.0.0`, whose installed
archive omits a standalone LICENSE. Its preserved source header points to the
React repository root license. The generator pins that source file's SHA-256,
declared MIT/repository metadata and the exact installed `react@19.3.1` LICENSE
hash/version, then copies that root text with provenance. Other missing licenses
have no generic fallback. React's official
[runtime source header](https://github.com/react/react/blob/main/compiler/packages/react-compiler-runtime/src/index.ts)
and [root MIT license](https://github.com/react/react/blob/main/LICENSE) were checked
on 19 November 2026; builds use only the pinned installed files, never remote HEAD.

Check the license metadata and notice files in the distributions you ship.
