# Integration fixture operations and recovery

This contributor runbook covers the integration fixture used to test individual services. For the installed app, see the [standalone release guide](local-release.md). It is not a hosted service runbook or a sandbox certification. Inspect the installed schema
and retained local verification records before starting processes; a source checkout
does not establish which migrations or acceptance checks have run.
Keep application, migration, scanner, runtime, scheduler, source, delivery and
purge credentials in their separate ignored environment files.

## First inspection

Check `/health/live` for the API process and `/health/ready` for its required
database, Redis and private object storage. Readiness also checks the installed
schema revision. Inspect `/api/v1/capabilities` before testing optional features.
An older development schema must be migrated using reviewed credentials before
starting newer source; do not work around a failed readiness check.

Apply migrations through `0025_unsaved_previews` before starting the API and
runtime. The database can retain private preview runs without a saved workflow.
Use forward recovery after unsaved previews or DAG runs exist. In the runtime
worker environment, set `RUNTIME_WORKER_SLOTS` to one through eight to limit
concurrent steps per process. The default is four. Each run also observes
its published **Parallel steps per run** limit.

Use the private run, input, schedule, connection, notification and usage pages to
collect logical IDs, state, attempt number, safe error code and timestamps.
Record installed source/image/schema versions. Do not copy environment files,
session cookies, presigned URLs, raw model responses, mailbox contents or CSV
cells into tickets or general logs. Also exclude custom source, JSON inputs,
webhook tokens and broker capability files. Diagnostic exception origins contain only
code filenames/functions/line numbers.

## Work does not advance

- Runtime: check that the separate runtime worker is healthy and matches the
  published implementation pins. `make runtime-reconcile` recovers expired leases;
  `make runtime-dispatch` republishes identifier-only wakeups. SQL is authoritative
  if Redis hints are lost. An old publication needs explicit new publication after
  implementation changes. Never edit stored pins or force an attempt to succeed.
- Inputs: run the scanner with its own credentials. `make artifact-scan-once`
  performs one validation; a source upload is not ready merely because PUT
  succeeded. Use `--no-cleanup` when running a validation worker for acceptance.
  Retention cleanup is a separate mutating operation.
- Schedule: inspect activation, timezone, next occurrence, pending validated
  collection entries and available capacity. A paused, expired or attention-bound
  grant needs explicit review; changing a draft never changes an activated
  published revision. Do not re-enroll consumed inputs to manufacture retries.
- JSON trigger: check current owner membership/role, workflow state, exact pinned
  revision and reviewed activation. A webhook needs its bearer token and unique
  request key; an uncertain retry uses the same key/body. A JSON timer uses saved
  values, not a file collection. Inspect its recurrence, next occurrence and safe
  attention code. Archive pauses starts and restore does not reactivate them.
- Source import: inspect the exact job and connection grant. Unknown IO preserves
  conservative quota and cursor/receipt state; recurring imports pause for review.
  Reconnect requires the current exact scope. Never reset cursors, receipts or
  quota counters directly in SQL, and never delete or mark source messages.

## Isolated Python runner recovery

Follow the [broker setup](../development.md#enable-isolated-python-functions) and
match its immutable image ID in the API/runtime/planning/scheduler profiles that
participate. Only API/runtime receive the local owner-only socket/capability;
neither needs Docker authority. Readiness validates actual container confinement
before source executes. An unavailable or changed runner must fail closed rather
than fall back to host execution or the trusted control-node process.

Stop admissions while investigating. Preserve the broker's owner-only `jobs/`
journal, safe error codes and owned container IDs. An uncertain cleanup blocks
new jobs; restarting the broker attempts recovery of only its recorded jobs.
Do not prune unrelated Docker containers, erase the journal to bypass a failure,
relax network/capability limits or replace the image pin with a tag. Inspect the
recorded owned resources with the operator's Docker authority and resolve their
state before restarting. The broker's normal shutdown removes its socket and
capability; after a crash, investigate ownership and any journaled jobs before
removing its stale socket/capability. Never delete another process's active files.

Changing an image, runtime source or installed contracts can invalidate old
publications. Retain the prior image and explicit migration/pin records, review and
republish the workflow, then create/activate replacement triggers. Do not patch
stored publication hashes, source approvals or trigger authority. A passing sample
function test cannot establish every input's behavior; retain output-schema and
resource failures as normal run evidence. No automatic Python retries occur.

## External or uncertain outcomes

`make planning-reconcile` recovers expired planning leases. An unknown provider
receipt retains its reservation; missing cost is not zero. Review and apply the Action proposal before publishing the workflow.

`make delivery-reconcile` recovers expired delivery claims. `INDETERMINATE` means a
provider may have accepted the message; it is not permission to resend. Use the
supported read-only provider lookup where available and retain unresolved states
for operator review. Cancellation cannot retract an accepted message. No real
sender or mailbox account is configured in the current local acceptance profile.

## Deletion and restore

Owner deletion requests fence new work. Physical deletion requires an independent
latest erasure-journal watermark, exact reviewed plan, restricted operator and
storage/provider drain attestations. Follow [workspace erasure](workspace-erasure.md).
Do not run the operator against the development workspace merely to test it.

Keep restored deployments paused until the old deployment is fenced, latest
external erasure/revocation journals are replayed, external outcomes reconciled
and queued work reviewed. To check a local backup's manifest, archive integrity
and freshness, run `make backup-check BACKUP_MANIFEST=/absolute/path`.

### Synthetic restore drill

Run `make restore-drill` to preview the PostgreSQL and Silo recovery test offline.
Execution uses the local API image and the pinned PostgreSQL and Silo images
already present on the host. Coordinate with other Docker test jobs, review the
preview, then run one of these commands from the repository root.

```sh
make restore-drill RESTORE_ARGS=--execute
# To run the same drill with its integration test assertions:
CFA_METADATA_RESTORE=1 uv run --locked pytest tests/integration/test_metadata_restore.py
```

The drill creates synthetic users, a private CSV, a published JSON workflow,
a paused timer and a queued run in UUID-labelled containers and volumes on an
isolated loopback network. It captures a PostgreSQL dump and a stopped Silo
volume, then restores both into fresh volumes. It verifies restricted roles,
cross-tenant access controls, publication and retention pins, and the owner's
ability to download an older object version by its original ID despite a newer
delete marker.

The target API and workers stay stopped, its grants stay paused and the queued
run stays unexecuted. The drill verifies a separately held journal watermark and
replays a deletion recorded after the snapshot through the restricted operator
API. It checks that repeating replay preserves the fence and the retention pin.

The drill records the image IDs, source fingerprints, verification results and
cleanup status in a mode-0600 receipt under `/private/tmp`. If Docker reaches a
command deadline, the receipt reports `NATIVE_DOCKER_COMMAND_TIMEOUT` and the
stage that was running. Cleanup covers
only the labelled test resources. The receipt always reports
`promotion_allowed=false`. Production recovery also requires key recovery,
latest journal and provider reconciliation, old-deployment fencing and measured
recovery time and data-loss limits.

## Local acceptance and release limits

Use the UUID-owned disposable integration profiles in
[the harness guide](../../infra/testing/README.md), never development data cleanup.
Record test counts, timings, failure codes and resource removal. The isolated suite
measures only its synthetic fixture; observed percentiles and RSS are not customer
SLOs or a sustained-load claim.

Before hosted use, responsible owners still need to define incident response and
support contacts, real provider accounts and approvals, encryption/key recovery,
WAL/PITR and retention policy, measured RPO/RTO, patching, a human pilot and release
review. Local automated acceptance does not complete those owner-dependent gates.

## Integration fixture versions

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

In the integration fixture, all optional switches below default to false. Enabling a switch does not create
its database principal, policy, provider registration or credentials.

| Switch                                | Additional requirement                                                                                                                      |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `ARTIFACTS_ENABLED`                   | Private/versioned bucket, separate scanner and API storage permissions                                                                      |
| `PYTHON_NODES_ENABLED`                | Separately operated broker, reviewed immutable runner image, matching API/runtime socket and image pins; no Docker authority in API/runtime |
| `JSON_TRIGGERS_ENABLED`               | Python or connector JSON profile, current schema grants, owner-only paused creation and exact activation; timer worker also needs this flag |
| `CONNECTORS_ENABLED`                  | Schema `0019_connector_catalog`, restricted broker LOGIN/NOLOGIN helper, matching public source pin/socket, reviewed exact account policy and active owned grant; separate encrypted vault/keyring |
| `SCHEDULES_ENABLED`                   | Restricted scheduler principal; activated JSON timer with explicit fixed inputs             |
| Recognized AI key or `PLANNING_ENABLED` | Provider and model policy, explicit context consent and separate planning worker                                                       |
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
[first inspection](#first-inspection) for triage and redaction. Incident owner,
support contact, response times and patch cadence still need named operational
owners before hosted use; no support SLA is implied by local acceptance.

The integration fixture runs Silo as a separate AGPLv3 service. Preserve its upstream notices.

## Evidence after the final image build

Use the pnpm version pinned in `package.json` and save the output in a fresh
private directory.

```sh
umask 077
mkdir -p .cache
mkdir -m 700 .cache/release-evidence-FINAL
pnpm --version
pnpm --filter @conceptflowai/web... licenses list --prod --json > .cache/release-evidence-FINAL/web-licenses.json
pnpm --filter @conceptflowai/web notices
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

Prepare the expected source and asset fingerprints in a new mode-0700 directory.
Build the image and pass its exact local image ID to the smoke test.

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
