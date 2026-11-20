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
and queued work reviewed. Follow the [isolated restore proof](restore-proof.md).
`make restore-drill` previews that disposable proof; explicit
`RESTORE_ARGS=--execute` runs it. `make backup-check BACKUP_MANIFEST=/absolute/path`
validates local manifest/archive integrity and freshness while retaining unproved
recovery gates. A hash match is not proof of key recovery, PITR or production RPO.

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
