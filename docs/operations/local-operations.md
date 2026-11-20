# Local operations and recovery

This runbook covers local CSV/XLSX reports and the optional isolated JSON/Python
profile. It is not a hosted service runbook or a sandbox certification. Inspect the installed schema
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

Follow the [broker setup](../developer-tasks.md#enable-isolated-python-functions) and
match its immutable image ID in the API/runtime/planning/scheduler profiles that
participate. Only API/runtime receive the local owner-only socket/capability;
neither needs Docker authority. Readiness validates actual container confinement
before source executes. An unavailable or changed runner must fail closed rather
than fall back to host execution or the trusted report subprocess.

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
receipt retains its reservation; missing cost is not zero. Preserve the private
evaluation ledger and checkpoint. See [AI evaluation](ai-evaluation.md) before a
separately bounded follow-up. A proposal requires review and application; it does
not publish or run a workflow.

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

The drill creates synthetic users, a private CSV, a published workflow and a
queued run in UUID-labelled containers and volumes on an isolated loopback
network. It captures a PostgreSQL dump and a stopped Silo volume, then restores
both into fresh volumes. It verifies restricted roles and cross-tenant access
controls, publication and retention pins, and the owner's ability to download an
older object version by its original ID despite a newer delete marker.

The target API and workers stay stopped, its grants stay paused and the queued
run stays unexecuted. The drill verifies a separately held journal watermark and
replays a deletion recorded after the snapshot through the restricted operator
API. It checks that repeating replay preserves the fence and the retention pin.

The drill records the image IDs, source fingerprints, verification results and
cleanup status in a mode-0600 receipt under `/private/tmp`. Cleanup covers
only the labelled test resources. The receipt always reports
`promotion_allowed=false`. Production recovery also requires key recovery,
latest journal and provider reconciliation, old-deployment fencing and measured
recovery time and data-loss limits.

## Local acceptance and release limits

Use the UUID-owned disposable integration profiles in
[the harness guide](../../infra/testing/README.md), never development data cleanup.
Record test counts, timings, failure codes and resource removal. The beta workload
measures only its synthetic fixture; observed percentiles and RSS are not customer
SLOs or a sustained-load claim.

Before hosted use, responsible owners still need to define incident response and
support contacts, real provider accounts and approvals, encryption/key recovery,
WAL/PITR and retention policy, measured RPO/RTO, patching, a human pilot and release
review. Local automated acceptance does not complete those owner-dependent gates.
