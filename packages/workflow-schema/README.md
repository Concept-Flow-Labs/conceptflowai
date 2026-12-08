# Workflow contract 1.0

`workflow.schema.json` is the authoritative Draft 2020-12 interchange schema.
Python consumes it directly; JavaScript uses Ajv 2020. TypeScript declarations
are generated mechanically. Both validators exercise the same linear, exclusive
branch, nested branch and rejection fixtures. Contract validity does not grant
artifact access, install an implementation, publish a revision or authorize a run.

The JSON execution profile supports exclusive routes with `logic.if` and
`logic.match`. Either node can pair with `logic.merge` and continue along
a shared path. Publication and run admission check the server's installed
registry and execution profile. Retired report definitions remain available
for historical records.

The JSON profile supports typed `python.function`, `ai.analyze`,
`connector.operation`, and `data.map_fields` steps alongside control nodes.
Map Fields takes a typed `value` input. With omitted or empty `fields`, the
output retains the complete input and its schema. Explicit projections select
declared object properties with distinct target names. The output schema
preserves each selected property's type and whether it is required.

Connector configuration pins a versioned catalog
operation, an account-binding alias and closed argument/result schemas. Arguments
must prove compatibility with the operation contract; account ownership, active
grants, deployment readiness and exact write approvals are server checks.

Browser consumers can import `isSchemaAssignable` from
`@conceptflowai/workflow-schema/compatibility`. This bounded interpreter uses no
runtime code generation and works under a Content Security Policy that forbids
`unsafe-eval`. The main package entry point includes Ajv for complete interchange
validation and is intended for Node tooling. Both entry points use the same
conservative schema proof and shared fixtures.

## Versioned table.filter contract

The filter accepts one to twenty text or exact-decimal predicates. Choose
`all` or `any` to combine them. An invalid numeric cell produces a row and
column error. Python and JavaScript exercise the same cases for Unicode and
exact-decimal boundaries.
[Filter configuration and ports](../../docs/contracts/table-filter-v1.schema.json) ·
[Shared test cases](../../docs/contracts/table-filter-v1.cases.json)

`table.filter@1.0.0` has a pure Python interpreter, a scoped artifact handler and
an installed implementation. The reporting profile admits one filter directly
after its sole entry reader, followed by one or more exact aggregates, PDF and
private output; data bindings must follow that chain. The reader declares all
filter and first-calculation source columns within its 100-column cap.

Parent-side checks derive selection counts and exact producer/source lineage;
the PDF states retained/input rows even when every row matched. Schema validity
alone does not grant artifact access or verify row conversion or counts. Filtered
exports, duplication/import sanitization and provider processing of an existing
filtered workflow fail closed until a private portable-parameter contract exists.
New AI filter proposals use separately versioned request-literal checks and
require explicit review; no model output activates a publication or schedule.
The workflow guide describes how to configure filter conditions on the canvas
and inspect the result.

## Typed bindings and defaults

Bindings select a literal, declared workflow input, producer output, or an
allowlisted system value. JSON Pointers resolve declared object properties only,
including escaped `/` and `~` characters. Names such as `constructor` and
`__proto__` are ordinary declared names; inherited JavaScript properties cannot
satisfy a pointer or required field. Array-index pointers, schema references,
recursive schemas and arbitrary expressions remain unsupported.

A required producer must dominate its consumer. A declared optional input path or
an inactive branch value can use an explicit fallback:

```json
{
  "source": "node",
  "node_id": "true_parser",
  "pointer": "/table_artifact",
  "optional": true,
  "default": "explicit-fallback"
}
```

`optional` and `default` must appear together, with `optional: true`. They are
supported only for input/node bindings. A default applies to an absent value;
explicit null is a value and is not replaced. It does not repair an undeclared
pointer, unknown producer, forward reference or sibling-arm dependency. The
producer must still reach the consumer. When a target schema exists, that schema
validates the default; condition/export defaults retain the source's structural
JSON type. Source enum/minimum constraints do not constrain a different explicit
fallback, and no value is silently coerced.

## Exclusive conditions and merges

`logic.if` requires `config.condition` and one edge on each of its `true` and
`false` ports. Omit `config.merge_node_id` for routes that end independently.
Required workflow outputs must be available at all endings. See
`fixtures/conditional.valid.json`.

`logic.match` takes a typed binding in `config.selector` and one to ten
`config.cases`, each with a distinct scalar `value` and a stable `case_…`
`port`. Each port has one edge, including the separate `default` port.
Strings compare exactly, including case. Case values use the selector field’s
type and integers compare in the same numeric range as other numbers.
`fixtures/multi-merge.valid.json` shows a case split with a common continuation.

To join routes, set `config.merge_node_id` on the branching node and
`config.branch_node_id` on the matching `logic.merge`. Every route must stay
disjoint until its paired merge and reach it through one incoming edge.
Nested branches must merge within their parent route. Each merge input uses
the route's port as a prefix, such as `true_value`, `case_1_value`, or
`default_value`. The merge emits the selected input as `value`.

The condition AST supports:

- Comparisons: `{ "op": "gt", "left": binding, "right": binding }`;
  operators are `eq`, `ne`, `lt`, `lte`, `gt`, `gte` and `contains`.
- Boolean groups: `{ "op": "and", "args": [condition, condition] }`, also `or`.
- Negation: `{ "op": "not", "arg": condition }`.
- Presence: `{ "op": "exists", "value": binding }`.

Ordered comparisons require numeric operands. Equality and containment require
compatible explicit types; booleans are not numbers. Presence may inspect a
declared optional path without supplying a default. Conditions have at most eight
levels, 100 AST nodes and 2–20 arguments per boolean group. Numeric constants,
including nested literal values, stay within the shared safe numeric range
`[-9007199254740991, 9007199254740991]`. No Python/JavaScript evaluation, template
execution, unrestricted operators or remote references are allowed.

A merge's `config.value_schema` uses the same bounded explicit schema dialect as
workflow inputs. It types each route input and the output. Each input may
reference a common dominating producer or a producer available at the end of
its route. A producer from another route is invalid even with a fallback. A matching route value may
be required because the merge selects only its active input. Ordinary consumers
after the merge must reference the merge's typed `value`, or explicitly mark a
reachable arm producer optional with a default. See
`fixtures/branch-report.valid.json` and `fixtures/nested-branches.valid.json`.

### Parallel paths and explicit joins

Set `policy.execution_profile` to `dag.v1` and set `policy.max_parallel_steps`
from one to eight. Each success edge from a JSON step activates independently.
`logic.join` takes at least two distinct direct dependencies and has empty
`inputs`. Its `config.trigger_rule` is `all_success` or `all_terminal`.
The latter waits for every dependency to settle, including skipped or failed
dependencies, and runs when at least one dependency participated. Results are
returned at `/value/results` in incoming edge order. Each result contains
`node_id` and `state`, plus `output_json` for success and `error_code` when
a failure code is available. See `fixtures/parallel-join.valid.json`.

## Bounds, generation and verification

Embedded schemas require an explicit JSON type, closed objects, declared required
properties, explicit array items, and the keyword allowlist in `validation.py`.
Common bounds, enum/const and title/description are accepted. Documents have a
1 MiB and 32-level ceiling; graphs have 100 nodes and 200 edges. The current policy
caps active execution at 1,800 seconds and three attempts. Definitions without
an execution profile allow one active step per run. Connection/resource authorization belongs to
the corresponding provider packages; contract-valid IDs do not imply ownership.

`workflow_definition_hash` is a draft fingerprint, not an execution hash. It uses
finite JSON, sorted keys, compact separators and UTF-8; excludes `ui`, `name`,
`description`, `workflow_id`, `revision` and node `label`; and applies SHA-256.
Node/edge array order remains significant. Publication additionally pins trusted
implementation and asset dependencies.

Run `pnpm generate:contracts` after schema changes. `pnpm
generate:contracts:check` verifies declaration drift, including paired
optional/default presence constraints. `pnpm test:contracts` runs JavaScript
contract checks. Python tests under `tests/contracts` consume the shared full
advanced corpus in `fixtures/advanced-cases.json`. Frontend production code does
not import the Ajv validator: server validation remains authoritative and the
application keeps its CSP without `unsafe-eval`.
