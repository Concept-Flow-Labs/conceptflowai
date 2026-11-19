# Synthetic metadata and native-object restore proof

`python -m conceptflowai.operations.metadata_restore` prints an offline plan.
After operator review and coordination with other Docker test jobs, use
`--execute` or run the opt-in test:

```sh
CFA_METADATA_RESTORE=1 uv run --locked pytest tests/integration/test_metadata_restore.py
```

This creates only fresh UUID-labelled PostgreSQL/Silo/application containers and
local volumes. It accepts no existing source volume, database URL, real backup,
provider credential or source container. No host ports are published, no project
directories are mounted, and no Docker socket reaches application helpers.
PostgreSQL has `network=none`; Silo and its helper join only that container's
private loopback namespace. Separate source/target PostgreSQL and Silo volumes
are created and checked against the ownership ledger. Cleanup removes only the
recorded UUID/role-labelled resources and reports failure if cleanup is incomplete.

The already-present pinned PostgreSQL 17.12 and Silo images are resolved to exact
image IDs. The existing local API image provides the locked installed runtime
dependencies and fonts; a clean copy of current source/contracts/migrations is
copied into each helper and selected with explicit `PYTHONPATH=/proof/src`.
No image is built or pulled. Source fingerprints and image IDs are recorded.
Fixture root credentials are random and never printed. IAM users are disposable
public local fixtures and retain the application's existing narrow policies.

The source database runs current migrations and real domain commands to create
two synthetic actors, a private validated CSV, an immutable installed-code-pinned
workflow revision, a queued run with its exact retention pin/outbox, and paused
collection/schedule/source authority. Real S3 writes create an older retained
version, its overwrite, a latest delete marker and a larger fragment-backed object.
The source app helper exits and Silo stops before `pg_dump --format=custom` and
complete offline native-volume capture. Source PostgreSQL also stops before any
restore starts. Native archive/extracted-tree comparisons use the existing GNU
tar helper and preserve internal Silo metadata, original VersionIds and markers.

A fresh PostgreSQL cluster receives only validated restricted fixture role
attributes and the custom dump via `pg_restore --exit-on-error --single-transaction`.
The proof never disables triggers, changes immutable publication contents or
rewrites retention pins. Verification compares every public table count, current
migration head, role restrictions, exact publication/code pins and retention pin;
it tests immutable-publication rejection, cross-tenant RLS and denial of an
outsider's download. The owner then obtains a bounded signed download through the
real artifact service and retrieves the exact older object version despite its
latest delete marker. Native version/marker contents, IDs and metadata must match.

The target stays **paused**: no API listener, Redis dispatcher, scheduler, runtime,
planning, source-import or delivery worker starts. Paused grants remain paused,
and the restored queued run must have no execution attempts or delivered outbox.
The queued work is preserved for later operator review rather than silently
cancelled, replayed or promoted.

An independently held synthetic erasure-journal watermark is verified outside the
database/native archive, including stale-watermark and truncated-log rejection.
After ordinary restore verification, a new erasure event is authenticated for
the restored synthetic workspace. Its deletion intent did not exist in the
snapshot. The restricted operator calls the supported journal replay API,
verifies an idempotent REPLAY fence, application RLS denial and unchanged retention
pin. No direct SQL lifecycle updates or physical purges substitute for replay.
This requires migration0014 and its separate restricted operator role; the helper
sets a fresh fixture-only password and never starts an operator purge worker.
This does **not** prove latest real erasure/revocation replay, provider credential
reconciliation, external-effect reconciliation or fencing of a real old deployment.
Production backup capture, encryption/key recovery, multi-drive recovery and
RPO/RTO also remain separate gates. Evidence always says `promotion_allowed=false`.
Never use a passing synthetic proof as permission to resume a restored deployment.

Safe evidence is mode 0600 under `/private/tmp`; archives, random credentials and
raw private metadata stay inside fixture volumes/private temporary staging and are
removed. Setup/test failures report fixed codes and their phase, not provider/SQL
messages, DSNs, signed URLs or secrets. The normal socket-free integration harness
must exclude this opt-in Docker test, just as it excludes native-Silo/OIDC tests.
