# Workflow contract 1.0

`workflow.schema.json` is the authoritative Draft 2020-12 interchange schema.
Python consumes it directly; JavaScript uses Ajv 2020. TypeScript declarations
are generated mechanically. Both validators exercise the same linear, exclusive
branch, nested branch and rejection fixtures. Contract validity does not grant
artifact access, install an implementation, publish a revision or authorize a run.

The installed application executes the manual linear CSV/selected XLSX → optional
typed row filter → exact aggregation → trusted PDF → private download profile. The additive branch
contracts below describe supported interchange semantics. `logic.if` and
`logic.merge` remain contract-only, with execution disabled in their manifests.
The server's installed registry and execution profile remain authoritative; a
contract-valid advanced graph must not be advertised as executable by itself.

The separate linear JSON profile supports typed `python.function` and
`connector.operation` steps. Connector configuration pins a versioned catalog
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

[ADR-011](../../docs/adr/0011-bounded-table-filter.md) defines the bounded
filter: exact text/decimal predicates, explicit all/any matching and safe failure
on malformed numeric cells. Date/time predicates remain deferred. Its standalone
configuration and port schema plus 184 shared vectors live in `docs/contracts`.
Python contract tests and the JavaScript contract command exercise the same
vectors, including Unicode and exact-decimal boundaries.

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
See the [local release profile](../../docs/operations/local-release.md) for verification
requirements. Executed acceptance evidence belongs in local operator-held release records;
schema validation alone does not establish release acceptance.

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

`logic.if` has `config.condition` and a paired `config.merge_node_id`. Its two
control ports are `true` and `false`, each with exactly one edge. `logic.merge`
names that condition in `config.branch_node_id`. Both arms must reach their
paired merge, remain disjoint until it, and may not enter/escape unrelated arms.
Nested conditions must merge inside their parent arm. General forks, joins,
cycles and parallel execution are unavailable.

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
workflow inputs. It types required inputs `true_value`/`false_value` and output
`value`. Each input may reference a common dominating producer or its matching
arm; the opposite arm is invalid even with a fallback. A matching arm value may
be required because the merge selects only its active input. Ordinary consumers
after the merge must reference the merge's typed `value`, or explicitly mark a
reachable arm producer optional with a default. See
`fixtures/branch-report.valid.json` and `fixtures/nested-branches.valid.json`.

## Bounds, generation and verification

Embedded schemas require an explicit JSON type, closed objects, declared required
properties, explicit array items, and the keyword allowlist in `validation.py`.
Common bounds, enum/const and title/description are accepted. Documents have a
1 MiB and 32-level ceiling; graphs have 100 nodes and 200 edges. The current policy
caps active execution at 1,800 seconds and three attempts, with one parallel step
and zero AI tokens/external actions. Connection/resource authorization belongs to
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
