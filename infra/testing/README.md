# Isolated integration harness

This harness prepares a fresh Linux PostgreSQL/Redis/Silo integration environment.
It never connects to the development PostgreSQL port `55432`, reads local `.env`
files, mounts project volumes, provisions the development scheduler role, or
enables development access. **Approval for development scheduler setup remains
pending and separate.** Running this harness requires operator review and approval.

Preview the resource plan without accessing Docker:

```sh
make plan-integration-isolated
make test-integration-harness  # offline safety checks; no Docker
```

After review and approval, execute explicitly:

```sh
make test-integration-isolated
```

The default `normal` profile explicitly excludes the opt-in beta workload. After
separate review, `isolated_integration.py --run --profile beta` runs only
`tests/integration/test_beta_workload.py` and enables its private workload flag.
Both host and runner evidence record the selected profile; arbitrary test paths
and a beta flag without that explicit profile are rejected.
Beta initializes only the API, artifact-scanner and runtime S3 identities: five
shared bucket setup steps and three fixed IAM steps per identity, 14 steps total.
It does not create source-import or physical-purge IAM identities, because the
fixed beta workload starts neither worker and exercises neither capability. The
default normal profile still initializes all five identities in 20 steps and
runs the full storage/source/purge integration suite. Beta does not replace that
gate or change any identity's permissions.

The beta reference workload uses three isolated actors, ten interleaved accepted
CSV→PDF runs per actor, 200 data rows per input, two concurrent RuntimeWorker
instances (trusted nodes still run in spawned children), 100 authenticated CRUD
operations and 60 cross-actor denials. Its evidence records nearest-rank p50/p95/max
CRUD/run/queue age and sampled pytest process-tree RSS. The runner has 2 CPU/2 GiB
limits; PostgreSQL and Silo are separate fixed containers. This is not an
availability, SLO, capacity or 24-hour soak claim. Actual results require a separate
explicit beta execution.
Only the beta profile exports `beta-workload.json`: it first copies the private
runner output outside the evidence directory, rejects unknown/duplicate fields,
identifiers, arbitrary strings, non-finite/boolean numerics and invalid bounds,
then writes the validated numeric schema. A passing claim requires all target
counts, zero metric errors and all cross-actor denials; bounded partial failed
measurements remain marked failed. Missing/malformed beta evidence fails the
profile rather than exporting the original file.

`--profile database` is a separate fixed PostgreSQL/Redis-only file allowlist for
metadata, RLS, repository/API, lifecycle/purge and source-polling checks. It creates
no Silo container/volume, performs no IAM commands and does not require a local
Silo image. Its runner evidence records selected files and the explicit excluded
storage/provider gates. Passing this subset does not satisfy the normal full
storage/report gate or resolve a failed IAM bootstrap. It keeps the same private
namespace, restricted fixture roles, no host ports and owned cleanup.

The four prerequisite images must already be present locally: `conceptflowai-api:dev`,
`postgres:17.12-bookworm`, `redis:7.4.12-bookworm`, and
`pgsty/silo:RELEASE.2026-11-12T00-00-00Z`. The harness records their immutable IDs,
uses those IDs for service containers, and does not pull images. It builds a
temporary runner from the current local API image with `uv sync --locked --group
dev --no-editable` and Debian's `procps` tool (`ps` is required by Linux worker
process-death checks). This build may download locked Python dependencies and
the system process utility; runtime networking remains isolated. The source
context is staged from explicit files and permitted source/test/package extensions;
`.env*`, `.git`, user keys, caches, dependency directories and symlinks are excluded
or rejected. The resolved API image ID is assigned a fresh UUID alias and verified
before/after building; the build uses this private alias, never the shared mutable
API tag. The alias does not own the underlying shared image. Cleanup removes only
the exact UUID tag after checking its recorded image ID and another retained tag;
if it has become the final tag, cleanup refuses removal and reports it for review.
Docker tags cannot carry independent ownership labels, so this alias is fenced by
its fresh recorded UUID name and exact image ID instead.

Each execution creates fresh UUID names and two ownership labels for four
containers, three local volumes and the temporary runner image, plus the base
image's UUID tag described above. PostgreSQL uses
`network=none`; Redis, Silo and the runner join only that exact PostgreSQL network
namespace. PostgreSQL/Redis/Silo bind loopback, no host ports are published, no
bridge network is created, no host directories are mounted, and the runner has no
Docker socket. Only this namespace's `127.0.0.1:5432`, `:56379`, and `:9000` are used.
The private Redis port matches existing integration callers' explicit
`localhost:56379` URLs; it is never published on the host.
The runner verifies all explicit URLs and the empty fresh cluster before creating
the public fixture roles and restricted `NOLOGIN` operations authorizer. Fresh
random migration and scheduler passwords exist in a private mode-0600 environment
file in a mode-0700 temporary directory, removed after execution. They are never
printed or copied into the image or evidence. Public S3 IAM fixtures are copied
into the new Silo container and initialized against `127.0.0.1`, not a development
service alias.

The runner executes the complete serial `tests/integration` suite with
`integration and not oidc`, including Linux worker subprocess/fault tests. Native
Docker restore and real OIDC files are explicitly excluded: these require separate
authority/services. There is no browser or live model/mail provider in this harness.
The pytest subprocess has a 30-minute deadline and its process group is killed on
timeout; the host wait, image build, readiness probes, Docker commands and cleanup
commands also have finite deadlines. All cleanup commands share one 90-second
deadline, including inventories, ownership checks and removal verification.
Provider errors are discarded after a bounded fixed-code classifier. In
particular, `HARNESS_SILO_UNSUPPORTED_GET_BUCKET_ACL_ACTION` identifies the pinned
Silo IAM parser's unsupported policy action. The transport still performs its
actual private-ACL readiness check; this diagnostic does not change permissions.
IAM bootstrap runs fixed loopback-only commands with a45-second limit per step
and a180-second overall limit. A fresh local probe measured one successful IAM
attachment at17.871 seconds, exceeding the former15-second setup limit. Product
worker/IO deadlines are unchanged. Progress records fixed step/state codes and
numeric elapsed seconds;
failures identify the specific alias, bucket, policy, user or attachment step.
`silo_bootstrap_probe.py --run --source-root <approved-checkpoint>` reproduces
those steps in a fresh PostgreSQL/Silo-only namespace without a runner build.

Evidence is retained under `.cache/isolated-integration/<uuid>/` (or an explicit
`--evidence-root`), with private directory/file permissions:

- `harness-summary.json`: resource ledger, immutable image IDs, test outcome and
  any resources left after cleanup.
- `summary.json`, `pytest.log`, `junit.xml`: runner summary and sanitized test
  evidence. Credential values and database/Redis URLs are redacted before export.

No raw environment, Docker inspect output, private pytest log or provider response
is exported. Failed setup can yield only the harness summary. Cleanup checks exact
names and both UUID/role ownership labels before removing each recorded resource,
removes containers before their volumes/image, and never prunes or restarts Docker.
An unavailable daemon or mismatched label produces an incomplete-cleanup failure;
inspect the recorded names before any manual action. Abrupt host termination can
also leave these labelled fixtures. No production/development data or access is
changed by successful or failed harness execution.

This file and the offline checks document intended isolation. Real integration
results are established only after an approved execution, not by preparing it.
The first approved M11 execution reached all 345 integration tests and cleaned all
owned resources, but failed: its minimal runner lacked `ps`, and it exposed
independent source/test regressions. Adding the process utility repairs the runner
prerequisite; it does not establish a passing rerun or hide those regressions.

## Separate browser acceptance fixture

`browser_fixture.py` is a distinct, plan-only-by-default profile. It does not
relax the integration harness's no-port/no-socket rules. After the SQL/restore
gates and explicit execution review, it can start fresh UUID-labelled
PostgreSQL/Redis/Silo volumes and a fourth no-volume relay container. The default
`--transport relay` uses **no Docker-published ports and no bridge**: PostgreSQL
has `network=none`, and Redis/Silo/relay join only that exact owned namespace.
Existing development services, data, volumes and role-setup approvals remain
untouched. No images are built or pulled.

Data path: host API/worker/browser → parent-held 127.0.0.1 ephemeral socket →
bounded host relay → Docker exec stdio into the exact-owned relay container →
only namespace 127.0.0.1:5432/56379/9000. Each connection checks container UUID/name,
both labels, immutable ID/image, exact namespace, no mounts/ports, read-only root
and dropped capabilities before exec. The relay carries opaque protocol bytes;
it never logs payloads, DSNs or exception bodies. The pinned public stdlib helper
is supplied as a Python argument, so no credentials, application source, Docker
socket or host volume enters the relay container. Connections have 64 MiB total,
30-second idle and 120-second lifetime bounds, with at most 16 concurrent streams
and a two-hour relay lifetime. CLI children stay in the recorded host relay's
process group and have explicit Popen cleanup; container removal ends any bounded
helper left after an interrupted host process.

The optional `--transport published` profile creates an internal bridge and
ephemeral 127.0.0.1 publications. It additionally requires a local Linux Docker Desktop
engine at version 28.0.0 or newer. Older engines have a documented same-L2
localhost-publication exposure; see [Docker's port publishing documentation](https://docs.docker.com/engine/network/port-publishing/).
Other engine/deployment profiles fail closed and need separate networking review.

```sh
.venv/bin/python infra/testing/browser_fixture.py
.venv/bin/python infra/testing/test_browser_fixture.py # offline, no services
.venv/bin/python infra/testing/test_browser_relay.py   # socketpairs/mocks only
# After separate execution approval:
.venv/bin/python infra/testing/browser_fixture.py start \
  --source-root /private/tmp/conceptflowai-library-checkpoint
.venv/bin/python infra/testing/browser_fixture.py status --state-dir <returned-private-path>
.venv/bin/python infra/testing/browser_fixture.py stop --state-dir <returned-private-path>
```

Start requires the existing locked local development virtualenv and an
independently hashed frozen source checkpoint with exactly
`0017_workflow_lifecycle` as its migration head. It verifies
all recorded hashes, rejects unrecorded source files/symlinks and checks the lock
against this checkout. Built `apps/web/dist` assets are copied into a read-only
fixture snapshot. Rebuild and create a fresh fixture for a later visual pass.
No `.env`, provider key or project volume is copied. Fresh DB login passwords,
Redis password and object-store credentials stay in mode0600 files inside its
mode0700 temporary directory; raw child/Docker logs are not exported.

The parent reserves both 127.0.0.1:8000 and [::1]:8000 throughout startup, then
hands the listening FDs only to its own API process. This prevents another local
API/IPv6 listener from receiving registered localhost traffic during setup.
Inherited sockets are validated as bound TCP sockets and re-listened at their
existing backlogs; macOS does not support the Linux `SO_ACCEPTCONN` query.
The API serves both explicit loopbacks with proxy/access logging disabled. Its public
browser origin stays **http://localhost:8000** because that exact callback and
origin already exist in the local Keycloak realm and object-store CORS. No
identity configuration changes occur. Port8000 must be free; an existing API is
never stopped. Use the previously authorized local demo sign-in; it creates a new
personal workspace in this fixture database. Browser acceptance uses CUA rather
than an embedded browser automation dependency.

API, validation-only scanner, runtime and scheduler processes have separate
minimal role environments and recorded PID/start/argv identities. Start enables
private artifacts, report nodes, inputs/schedules, deletion-request review and
connections with an empty operator-policy list. Planning/mail remain disabled;
no connection, model, delivery or physical-purge worker starts. There is no
mailbox call. A later synthetic connection policy requires separate explicit
actor/workspace-scoped fixture configuration; operator credentials are never
entered through the browser.
The host process fence canonicalizes only the current virtualenv/base interpreter
and that same installation's macOS framework launcher. Start time, every remaining
argument, UUID, script path and process group remain exact. Deferred process cleanup
keeps the resource inventory visible until ownership-checked removal completes.
Worker entrypoints import their stable module and call `main()`. Running a worker
through a temporary `__main__` namespace would break spawned trusted-node target
pickling on the host; an actual spawned-child regression covers this boundary.
Browser IAM has its own fixed `browser` identity scope: 14 bucket/API/scanner/
runtime steps, with each private credential expanded from the fixture environment
when its user is first created. Source/purge policies, identities and credentials
are omitted. This scope is separate from integration test profiles. The normal
suite retains coverage of every IAM identity; beta keeps its own profile.

Exercise graph/report authoring, upload→scan→explicit enrollment,
schedule preview/review/activation, run and authenticated PDF download, plus
Notifications, Usage and owner deletion-plan review. One-time samples are never
auto-enrolled. Any deletion action must target only this disposable fixture;
the profile provides no physical erasure/backup-completion claim. Stop verifies
every host process identity and each resource's exact UUID name plus both labels
before cleanup, with bounded deadlines. A mismatch or unavailable daemon leaves
an explicit incomplete-cleanup state for review. Private credential files are
removed only after complete cleanup; safe state/event metadata remains.

The default zero-publication relay, dual-loopback listener handoff, host-worker
startup and readiness have been exercised on the local Docker Desktop Engine23
fixture. Full CUA journey results are tracked separately in `PROGRESS.md`.
The optional published-port profile has not been exercised. Offline safety checks
do not establish application journey or networking acceptance by themselves.

An internal, separately authorized API-only refresh can retain a synthetic
fixture's session, database, object versions and other worker processes. It
revalidates exact process ownership and both checkpoints, permits only the fixed
`api/app.py` and `api/workflows.py` runtime-source changes, checks the existing asset digest and
hands held dual-loopback FDs to the replacement API. All credentials and service
ports remain unchanged. Previous assets/configuration are retained and restored
with one bounded API rollback if readiness fails. It performs no Docker action,
migration or workflow retry and is not exposed as a general-purpose CLI command.
