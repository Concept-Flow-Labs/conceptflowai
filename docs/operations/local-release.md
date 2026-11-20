# Local release and support boundary

This document describes the supported self-hosted **local development/test**
profile and the evidence to retain for a candidate build. It complements the
[operations runbook](local-operations.md); it does not authorize provisioning,
migration, external provider calls or deletion. Retain the actual installed revision
and executed acceptance results in local operator-held release records; a source
checkout alone does not establish installation status.

## Native wheel installation

The [README standalone instructions](../../README.md#install-and-start) describe the
single-owner local profile: Python 3.13 or newer, a complete wheel and
`conceptflowai`. The bare command initializes or resumes the application and its
workers; `conceptflowai standalone` remains a launch alias. New installations use
username `admin` and password `admin`. Existing installations keep their saved
password and use username `admin`; `conceptflowai login` displays both values.
Infrastructure passwords and keys remain generated per installation.

To switch Python versions, stop the app, create a new virtual environment with
the desired interpreter, install the wheel there and start it with the same app
home. Saved workflows and past results live in the app home. Published revisions
record their execution environment, including the Python version. Validate and
republish workflows whose installed implementation has changed, then review
any schedules or webhooks that point to an older revision.

The profile uses bundled PostgreSQL 18.6 (dependency
`embedded-postgres==18.6.3`), the unchanged schema/role/RLS contracts, private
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
Windows native standalone is unsupported. See [ADR-014](../adr/0014-native-standalone.md)
for the native isolation and resource limits.

Standalone generates one private home and `config.json`, launches distinct
restricted workers, and preserves data on stop. Optional AI, mail and IMAP are
explicitly configured there; ambient application settings and checkout dotenv
files are ignored. Its local owner identity has no verified email address, so
reviewed email needs the server identity profile. Native workspace erasure and
live multi-user/provider certification are not asserted. A future schema or
PostgreSQL major-version change requires a reviewed migration/backup procedure;
startup refuses to silently upgrade an existing cluster.

`make package` builds both a complete wheel and a frontend-containing source
archive; CI installs the wheel outside the checkout and retains artifacts.
Publishing to PyPI is a separate authorized release step and has not been
performed. Keep actual test receipts with the installed wheel hash.

### Launcher commands

```sh
conceptflowai status
conceptflowai login                 # show this installation's username and password
conceptflowai config                # print the private configuration file path
conceptflowai stop                  # stop this owned installation from another terminal
conceptflowai doctor
conceptflowai --port 8080 --no-browser
conceptflowai --home "$HOME/my-workflows" --port 0 --no-browser
conceptflowai --python required     # require native confinement to pass
```

When replacing an earlier local wheel with the same version, activate its virtual
environment and reinstall the application:

```sh
python -m pip install --force-reinstall --no-deps /path/to/conceptflowai-0.1.0-py3-none-any.whl
```

The explicit `conceptflowai standalone` command remains an equivalent launch
alias. Use the same `--home` with every command for a custom installation.
`--port 0` selects an available port and prints its URL. Existing directories must be owned
by you, private (0700), and either empty or initialized by this launcher. The
launcher refuses an occupied port or a conflicting running installation. It never
adopts another PostgreSQL cluster or changes the existing server profile's data.
Run it as your ordinary user, without `sudo`.

### Configure an integration

Core report processing, private files, scheduling, connector catalog and JSON
triggers start automatically. Python functions start only when the native
confinement probe succeeds; `--python disabled` explicitly leaves them unavailable.
AI, outgoing email and IMAP intake stay disabled until configured. They are not
activated by discovering an API key elsewhere on your computer.

Run `conceptflowai config` to find the installation's private configuration file.
To turn on AI assistance with the built-in OpenAI policy, add a `planning` section
next to its existing `format` field. Replace the placeholder with your own key
and preserve any other integrations you have configured.

```json
{
  "format": "conceptflowai-native-config-v1",
  "planning": {
    "planning_enabled": true,
    "openai_api_key": "YOUR_OPENAI_API_KEY"
  }
}
```

For another provider, use `planning_providers` with its exact endpoint, credentials
and models. The [planning settings](../../infra/env/planning.env.example) list the
supported providers and fields. In this JSON file, use lower-case setting names.
Set models, endpoints and budgets for your account; contract-tested adapters do not
establish live account access. Use the [email](../../infra/env/delivery.env.example),
[IMAP](../../infra/env/connections.env.example) and
[connector](../../infra/env/connectors.env.example) examples for their service sections.
For IMAP and connector policy `owner_user_id`/`workspace_id`, `"local"` selects this
installation's owner/workspace. A configured connector still needs the normal
in-app connection grant and explicit approval before a create/update action.

Stop and restart standalone after editing. Keep `config.json` private (0600).
Shared file/table limits set in `api` are applied consistently to the scanner,
runtime and optional IMAP worker.
The launcher validates the settings, creates separate private worker profiles,
and supplies real provider credentials only to the matching worker. The API gets
masked policy metadata. Database passwords, storage keys, paths and broker pins
are managed automatically and cannot be overridden in this user file. Standalone
reads neither the checkout's `.env` files nor ambient provider settings. Do not
edit generated `installation.json`, `profiles/` or database files.

The complete installation directory contains credentials and user data. Preserve
it when resuming; a backup must cover the stopped database and private object files
together. Files and outputs still follow the configured retention periods. This
single-owner local profile does not provide a verified email address, so reviewed
email delivery remains unavailable until a verified identity is provided by the
server profile. Native Python has no network, credential or host-data access, but
its resource monitors differ from Docker cgroups. See
[the native architecture and limits](../adr/0014-native-standalone.md).

## Server profile: supported versions and deployment shape

| Component        | Repository baseline                                               |
| ---------------- | ----------------------------------------------------------------- |
| Application      | `conceptflowai` / frontend `0.1.0`; repository MIT license        |
| Python           | Package requires `>=3.13`. The API image pins `python:3.13.18-slim-bookworm`. |
| Node / pnpm      | Node `22.15.0` (web requires `>=22.12,<23`); pnpm `10.11.0`       |
| Python installer | uv `0.9.11`; exact dependency resolution in `uv.lock`             |
| PostgreSQL       | `17.12-bookworm`; PostgreSQL remains the durable authority        |
| Redis            | `7.4.12-bookworm`; identifier-only runtime wakeups                |
| Object storage   | Silo `RELEASE.2026-11-12T00-00-00Z`; private/versioned S3 profile |
| Local identity   | Keycloak `26.8.2`, existing registered loopback callback          |

These are the configured/tested baselines, not a compatibility promise for other
major versions, storage services or reverse proxies. Image tags remain distinct
from immutable release digests. The current host Python may differ from the
image patch version; capture the final image's installed metadata separately.

The API serves the compiled frontend and requires the configured PostgreSQL,
Redis and optional private storage. Scanner, runtime, scheduler, planning, source
import, delivery and connector broker processes use separate restricted database
and storage identities.
The purge operator is an explicit command, not an API/background worker. There is
no hosted environment setting: application/API public origins are matching
loopback origins and `APP_ENV` accepts only `development` or `test`.

## Feature and principal gates

In the separately operated server profile, all optional switches below default to false. Enabling a switch does not create
its database principal, policy, provider registration or credentials.

| Switch                                | Additional requirement                                                                                                                      |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `ARTIFACTS_ENABLED`                   | Private/versioned bucket, separate scanner and API storage permissions                                                                      |
| `REPORT_NODES_ENABLED`                | Artifacts enabled in API; matching flag and installed implementation pins in runtime                                                        |
| `PYTHON_NODES_ENABLED`                | Separately operated broker, reviewed immutable runner image, matching API/runtime socket and image pins; no Docker authority in API/runtime |
| `JSON_TRIGGERS_ENABLED`               | Python or connector JSON profile, current schema grants, owner-only paused creation and exact activation; timer worker also needs this flag |
| `CONNECTORS_ENABLED`                  | Schema `0019_connector_catalog`, restricted broker LOGIN/NOLOGIN helper, matching public source pin/socket, reviewed exact account policy and active owned grant; separate encrypted vault/keyring |
| `SCHEDULES_ENABLED`                   | Restricted scheduler principal; activated report with fresh-input collection or activated JSON timer with explicit fixed inputs             |
| `PLANNING_ENABLED`                    | Reviewed provider/model/origin/pricing policy, explicit context consent and separate planning worker                                        |
| `DELIVERY_ENABLED`                    | Verified sender/recipient, reviewed exact payload or scoped standing authorization, separate delivery worker                                |
| `CONNECTIONS_ENABLED`                 | Reviewed IMAP endpoint/account policy, explicit private grant and separate source worker; recurring cadence is opt-in per grant             |
| `WORKSPACE_DELETION_REQUESTS_ENABLED` | Owner-only exact plan/ETag request; immediately fences new workspace work                                                                   |
| `OPERATIONS_PURGE_ENABLED`            | Separate restricted operator, independent erasure-journal watermark and reviewed drain attestations                                         |

Use the separate ignored environment files documented in the repository. Before
an upgrade, compare the live revision with the exact candidate migration chain,
review every new role/grant and provision only the specifically authorized roles.
Worker migrations assert their restricted principals; they do not silently create
LOGIN roles. A broad `make db-roles` changes more than one feature's access and is
not a substitute for that review. Use migration credentials only for the reviewed
migration; application and worker processes never receive them. Do not migrate
an existing database merely to make an acceptance fixture pass.

## Upgrade, rollback and support

Stop new admissions and dispatchers before changing authoritative schema or
implementation pins. Retain a paired, verified metadata/native-object backup,
the prior image ID, current schema revision, private configuration version and
independently held erasure/revocation watermarks. Exercise the candidate migration
and recovery path in a fresh isolated fixture first. Start the matching API and
workers only after schema/readiness checks pass; inspect capabilities before
reenabling optional features.

For connector recovery, retain the broker keyring separately from the database
ciphertext. Restore with the broker and all admissions stopped; review account
grants, OAuth client bindings, policy/credential generations and uncertain
external effects before reenabling them. A restored old database must not
silently revive previously revoked credentials or approved writes. Losing the
keyring requires reconnecting accounts; keys are never included in a public
release archive.

Prefer a reviewed forward fix after new data has been accepted. There is no
general automatic downgrade path: several downgrades intentionally refuse while
their feature rows exist. Never truncate those rows, disable triggers or change
publication/input pins to force rollback. An older executable may also reject a
newer schema. Restore keeps the deployment paused for external journal replay
and reconciliation of uncertain effects. [Synthetic restore drill](local-operations.md#synthetic-restore-drill)

Published implementation hashes are immutable. A code change can require explicit
new publication, schedule activation or provider/grant review. A rollback cannot
undo a remotely accepted email, connector write or model/mailbox call. Unknown
outcomes preserve their conservative quota/ledger state and require their documented recovery path.

For support retain logical resource IDs, safe codes, state/attempt/lease versions,
timestamps and the exact source/image/schema fingerprints. Use the
[operations runbook](local-operations.md) for triage and redaction. Incident owner,
support contact, response times and patch cadence still need named operational
owners before hosted use; no support SLA is implied by local acceptance.

## Current profile limits

| Area            | Default boundary                                                                                                                                                            |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Reports         | Manual/activated linear CSV or selected XLSX worksheet → optional text/decimal filter → exact aggregates → PDF; no arbitrary Python, branches, loops or email workflow node |
| JSON workflows  | Separate linear typed input → function/connector → result; no report mixing; functions have no host/credential/network access, connectors use the scoped broker; no automatic retry |
| Connectors      | 80 versioned operations/13 families; exact account/resource/field policies, one explicit page, 256 KiB JSON/96 KiB binary, up to 30 seconds / 3 requests; writes require exact approval and never automatically replay |
| Function bounds | 64 KiB source,256 KiB input/output each, depth 32 and 10,000 values; 30 seconds,256 MiB memory,16 PIDs, one CPU; one code container at a time                               |
| JSON starts     | Authenticated manual inputs or owner-activated bearer webhook/fixed-input timer; exact revision, schema, implementation and authorization rechecks                          |
| Upload/table    | 25 MiB, 10,000 data rows, 200 columns; selected XLSX header row 1–20; unsupported active content/formulas reject                                                            |
| Runtime         | 100 nodes / 200 edges, 10 active runs per workspace, 30-minute run deadline, 100 MiB run artifact allowance                                                                 |
| Fresh inputs    | 20 schedule bindings per workspace, 1,000 pending collection items; one immutable validated source is consumed by one successful parse                                      |
| AI planning     | 500,000 tokens / USD1 per workspace UTC day; 40,000 tokens / USD0.02 reservation per attempt, at most three attempts / two validation repairs                               |
| Report notice   | Link only, verified account owner, 10 actor / 20 workspace possible submissions per UTC day; uncertain submission never automatically retries                               |
| IMAP intake     | Reviewed read-only TLS account; up to five messages / 25 MiB per import, one active import by default, 5,000 bounded requests per policy/day                                |
| Retention       | Source/planning content defaults to seven days, bounded by configured ceilings and active pins; signed links retain their short capability lifetime                         |

Configuration can lower these limits; selected ceilings and immutable policy
snapshots remain authoritative. XLSX uses bounded stored values and explicit
worksheet/header selection rather than formula calculation. Provider adapters and
synthetic tests do not establish that a real account, OAuth registration, sender,
mailbox or model quality review is complete. Connector implementations require
the separately enabled broker, operator policy and active user grant; installed code does not imply a connected account. See the
[complete capability and setup guide](../connectors.md).
Function generation proposes source through the existing planning policy and
ledger; it does not approve code or establish model quality. The separate Docker
runner is a local trust boundary, not certification for hostile multi-tenant
hosting. See [ADR-012](../adr/0012-json-python-workflows.md) and the
[Python setup](../developer-tasks.md#enable-isolated-python-functions).

## License inventory and reproducible browser notices

The application retains its existing MIT license; this does not relicense its
dependencies or infrastructure services. `pnpm-lock.yaml` records resolution and
integrity, while installed package metadata supplies license declarations/texts.
The production web build now emits:

```text
apps/web/dist/assets/THIRD_PARTY_NOTICES.txt
```

The existing static route serves it at
`/app/assets/THIRD_PARTY_NOTICES.txt`. Generation runs offline after Vite using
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

The local host inventory on that date contained 93 Python distributions matching
their locked versions (95 total lock entries; host lacks `colorama` and `tzdata`)
and 37 pnpm production entries with MIT/ISC/BSD-3-Clause declarations. This is
host metadata evidence, not an inventory of the final Linux image. In particular,
Python `psycopg`/`psycopg-binary` declare LGPL-3.0-only, `certifi` declares MPL-2.0,
and Pillow declares MIT-CMU. Silo is a separate AGPLv3 service as recorded in
[ADR-003](../adr/0003-private-artifacts.md). Preserve upstream notices and review
the actual distribution/source obligations before shipping. This inventory is
not a legal/compliance certification.

## Evidence after the final image build

Use the pinned pnpm executable; this checkout provides
`.tools/pnpm/node_modules/.bin/pnpm`. An ambient pnpm of another version is not
equivalent. Retain these outputs in a new private evidence directory:

```sh
umask 077
mkdir -m 700 .cache/release-evidence-FINAL
.tools/pnpm/node_modules/.bin/pnpm --version
.tools/pnpm/node_modules/.bin/pnpm --filter @conceptflowai/web... licenses list --prod --json > .cache/release-evidence-FINAL/web-licenses.json
.tools/pnpm/node_modules/.bin/pnpm --filter @conceptflowai/web notices
shasum -a 256 uv.lock pnpm-lock.yaml apps/web/dist/assets/THIRD_PARTY_NOTICES.txt
```

After the final `make build`, substitute its reviewed immutable local image ID.
The following inspection starts no application worker, uses no environment file,
mount, published port or network, and captures installed Python declarations:

```sh
release_image_id=sha256:REPLACE_WITH_FINAL_IMAGE_ID
docker image inspect "$release_image_id" --format '{{.Id}} {{json .RepoDigests}}'
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --entrypoint python "$release_image_id" -c 'import importlib.metadata as m,json,platform; print(json.dumps({"python":platform.python_version(),"packages":sorted([{"name":d.metadata["Name"],"version":d.version,"license_expression":d.metadata.get("License-Expression"),"license":d.metadata.get("License"),"license_files":d.metadata.get_all("License-File",[])} for d in m.distributions()],key=lambda d:d["name"].lower())},sort_keys=True))' > .cache/release-evidence-FINAL/image-python-licenses.json
```

Retain `make check`, frontend build, isolated integration, migration round-trip,
browser journey and recovery evidence for that same source/image candidate.
The final-image helper defaults to an offline plan:

```sh
uv run --locked python infra/testing/image_smoke.py
```

After the final theme/source/assets are frozen, prepare its public expected
fingerprints in a new mode 0700 directory. Build the image, review its exact local
image ID, then request explicit execution of the bounded smoke:

```sh
uv run --locked python infra/testing/image_smoke.py --prepare --output /ABSOLUTE/PRIVATE/manifest.json
uv run --locked python infra/testing/image_smoke.py --execute --image-id sha256:FINAL_REVIEWED_ID --manifest /ABSOLUTE/PRIVATE/manifest.json --output /ABSOLUTE/PRIVATE/new-image-evidence.json
```

The helper creates one fresh owned container using the existing fixture lifecycle:
UID 10001, network none, read-only root, dropped capabilities, no-new-privileges,
bounded private tmpfs/resources, no host ports/mounts/environment files. It verifies
installed source/contracts/migrations/kernel pins and package/license metadata,
then starts Uvicorn only on its internal loopback for HTTP/static/security checks.
Readiness must return503 because the injected dependency probe is unavailable;
healthy PostgreSQL/Redis/storage acceptance remains the separate fixture gate.
Prepared inputs that changed, failed checks or incomplete owned-resource cleanup
fail the result. No provider/tenant data enters this smoke. Both commands leave
fresh private evidence without overwriting previous files; neither builds or
replaces an image. Only the explicit `--execute` mode invokes Docker.

Recapture dependency advisories for the final installed runtime and locked web
dependencies when network auditing is authorized. Existing `pip-audit` supports
`--format cyclonedx-json`, but its current serializer supplies package/version/
vulnerability records without license texts, file hashes or dependency edges;
`--dry-run` performs no vulnerability audit and emits no component inventory.
Keep that distinction in any release evidence.

Final image/OS/native-library SBOM coverage, fresh image scanning, immutable base
digest selection, signature/provenance generation and verification remain explicit
release work; no image scan/signing tool or production signing identity is
configured here. Select and pin that tooling before claiming these gates complete.
The host Python inventory and a clean package advisory result do not satisfy them.
