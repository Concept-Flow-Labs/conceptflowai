# Local workspace erasure

The owner request fences new work. Physical erasure is a separate, explicit
operator action. The local implementation requires migration0014 or later and
the restricted `conceptflowai_purge_operator` role. Verify the installed schema and
principals against the [local release gates](local-operations.md#feature-and-principal-gates)
and retain acceptance results in local operator records; source code alone does not
mean these roles or migrations have been applied.

Use `infra/env/operations.env.example` for the separate operator process. It accepts only
the local restricted database principal and a storage identity that can list and
delete exact object versions. It receives no mailbox, model, session or general
application credentials. `OPERATIONS_PURGE_ENABLED` defaults to false. Provisioning
roles or enabling erasure is an explicit operator action, never worker startup.

The journal directory must be mode0700. Its independent operator key is exactly
32 random bytes in a regular, single-link, mode0600 file. Keep the key, journal,
and a trusted latest sequence/head watermark outside application backup sets.
Never replace an existing key to make verification pass. This local adapter uses
standard HMAC-SHA256 for authenticity; it does not provide cloud immutable logging
or a key-management service. A trusted latest watermark is essential to detect
a valid but truncated old journal. The local chain is bounded to10000 events;
key rollover or archival requires a separately reviewed adapter.

Run commands from the repository with its Python environment. Replace the
uppercase UUID/hash/sequence placeholders with values from the owner request and
independently retained journal state.

```sh
python -m conceptflowai.operations.operator plan --job-id JOB_UUID --generation GENERATION_UUID
```

The plan is read-only and reports counts, exact storage inventory hashes, drain
deadline, active leases and uncertain effects. It omits content, object keys and
credential values. Review its `review_hash`. A workspace can remain fenced while
the operator resolves blockers.

Record the erasure event before any deletion:

```sh
python -m conceptflowai.operations.operator record-erasure --job-id JOB_UUID --generation GENERATION_UUID --expected-sequence SEQUENCE --expected-head HEAD_HASH
```

This command authenticates and fsyncs the journal event without starting physical
deletion. Retain the returned latest watermark independently before proceeding.
For a genuinely new empty journal the expected sequence is0 and the head is64
zeroes. Existing journals require their trusted latest values. A lost append
response can be recovered only for that exact final event; corruption is never
repaired by silently truncating history.

Recheck the plan, then purge its exact reviewed scope:

```sh
python -m conceptflowai.operations.operator purge --job-id JOB_UUID --generation GENERATION_UUID --expected-sequence LATEST_SEQUENCE --expected-head LATEST_HEAD_HASH --confirm-plan REVIEW_HASH --storage-writers-drained --provider-calls-drained
```

The two drain flags are operator attestations. Expiry of a signed PUT can govern
request admission rather than transfer completion, so a clock check alone does
not prove that every writer has finished. Confirm storage writers and external
provider calls have drained. An earlier email or connector write cannot be
undone by deleting local content; reconcile uncertain effects separately. Connector ciphertext and OAuth
state are deleted with workspace metadata even when the broker is offline.
Local erasure does not revoke an upstream provider app or remove data already
written to that provider.

The operator verifies the journal against the independent watermark, claims a
short lease, rechecks the reviewed database/storage inventories, and deletes
explicit versions and delete markers only under `artifacts/WORKSPACE_UUID/`.
Listing finishes before deleting pagination anchors. Metadata deletion uses one
scoped transaction; content is checked again before retaining a minimal owner
completion record. Every operation rechecks the durable lease. Changed plans,
uncertain storage responses, late objects or lost authority leave attention
status instead of claiming completion. Rerun a read-only plan before recovery.
The original content and all private keys are absent from retained receipts.

## Restore a backup predating erasure

Keep every dispatcher stopped and fence the old deployment first. Verify the
latest external journal with its independent watermark. A restored database's own
tombstones or a co-restored journal cannot establish freshness.

```sh
python -m conceptflowai.operations.operator replay-fence --job-id JOB_UUID --generation GENERATION_UUID --expected-sequence LATEST_SEQUENCE --expected-head LATEST_HEAD_HASH --old-deployment-fenced
```

Replay creates a minimal exact-scope permit even if the backup predates the
owner request or user row. It fences resurrected content without fabricating
identity rows or rewriting immutable artifact pins. It does not delete storage,
restart workers or authorize external effects. Review and execute the scoped
purge afterward, including resurrected old versions and markers. Reconcile
provider revocations and unknown effects before any promotion.

Backup retention, encryption-key recovery, external provider deletion and hosted
recovery objectives remain separate responsibilities. The runbook explains which
replay and access checks the local fixture verifies. [Synthetic restore drill](local-operations.md#synthetic-restore-drill)
