# Targeted local verification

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
[broker setup](../README.md#enable-isolated-python-functions). Retain a real-engine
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
