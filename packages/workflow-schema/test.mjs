import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {Script} from 'node:vm';
import {isSchemaAssignable, validateWorkflow} from './validate.mjs';
import {fieldMappingSchema} from './compatibility.mjs';

test('field mapping is optional and its explicit output types are derived', async () => {
  const document = JSON.parse(await readFile(new URL('./fixtures/map-fields.valid.json', import.meta.url), 'utf8'));
  const config = document.nodes[0].config;
  assert.equal(validateWorkflow(document).valid, true);
  assert.deepEqual(fieldMappingSchema(config), {
    type: 'object',
    properties: {id: {type: 'string'}, count: {type: 'integer'}},
    required: ['id', 'count'],
    additionalProperties: false,
  });
  delete config.fields;
  assert.equal(validateWorkflow(document).valid, true);
  assert.deepEqual(fieldMappingSchema(config), config.input_schema);
  config.fields = [{source: 'note', target: 'other'}];
  assert.equal(validateWorkflow(document).valid, true);
  assert.deepEqual(fieldMappingSchema(config).required, []);
  config.fields = [{source: 'missing', target: 'other'}];
  assert.ok(validateWorkflow(document).issues.some(issue => issue.code === 'INVALID_FIELD_MAPPING'));
});

const fixture = JSON.parse(await readFile(new URL('./fixtures/sales-report.valid.json', import.meta.url), 'utf8'));
test('parallel joins require a versioned profile and distinct upstream steps', async () => {
  const dag = JSON.parse(await readFile(new URL('./fixtures/parallel-join.valid.json', import.meta.url), 'utf8'));
  assert.equal(validateWorkflow(dag).valid, true);
  const edge = dag.edges.pop();
  assert.ok(validateWorkflow(dag).issues.some(issue => issue.code === 'INVALID_JOIN'));
  dag.edges.push(edge, edge);
  assert.ok(validateWorkflow(dag).issues.some(issue => issue.code === 'INVALID_DOCUMENT'));
  dag.edges.pop();
  dag.policy.max_parallel_steps = 1;
  delete dag.policy.execution_profile;
  assert.ok(validateWorkflow(dag).issues.some(issue => issue.code === 'UNSUPPORTED_CONTROL_FLOW'));
});
const compatibilityCases = JSON.parse(await readFile(new URL('./fixtures/schema-compatibility.v1.cases.json', import.meta.url), 'utf8'));
for (const {name, source, target, assignable} of compatibilityCases) {
  test(`shared schema assignability: ${name}`, () => assert.equal(isSchemaAssignable(source, target), assignable));
}
test('schema compatibility runs under a CSP equivalent that forbids code generation', async () => {
  const source = (await readFile(new URL('./compatibility.mjs', import.meta.url), 'utf8')).replace(/^export /gm, '');
  const input = JSON.stringify(JSON.stringify(compatibilityCases));
  const script = new Script(source + `\nJSON.stringify(JSON.parse(${input}).map(item => isSchemaAssignable(item.source, item.target)))`);
  const actual = JSON.parse(script.runInNewContext({}, {contextCodeGeneration: {strings: false, wasm: false}, timeout: 10000}));
  assert.deepEqual(actual, compatibilityCases.map(item => item.assignable));
});
for (const malformed of [
  {type: 'string', minLength: -1}, {type: 'string', maxLength: 1.5},
  {type: 'number', maximum: '10'}, {type: 'array', items: {type: 'string'}, uniqueItems: 1},
  {type: 'object', properties: {a: {type: 'string'}}, required: ['a', 'a'], additionalProperties: false},
  {type: 'string', enum: 'value'}, {type: 'string', title: []},
]) test(`malformed compatibility schema fails closed: ${JSON.stringify(malformed)}`, () => {
  assert.equal(isSchemaAssignable(malformed, {type: 'string'}), false);
  assert.equal(isSchemaAssignable({type: 'string'}, malformed), false);
});
const functionCases = JSON.parse(await readFile(new URL('./fixtures/python-function.v1.cases.json', import.meta.url), 'utf8'));
const connectorCases = JSON.parse(await readFile(new URL('./fixtures/connector.v1.cases.json', import.meta.url), 'utf8'));
for (const {name, document, valid, codes} of connectorCases) {
  test(`shared connector contract: ${name}`, () => {
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(value => value.code));
    for (const code of codes) assert.ok(actual.has(code), `Expected ${code}; received ${[...actual]}`);
  });
}
for (const {name, document, valid, codes} of functionCases) {
  test(`shared Python function schemas: ${name}`, () => {
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(value => value.code));
    for (const code of codes) assert.ok(actual.has(code), `Expected ${code}; received ${[...actual]}`);
  });
}
const rejectionCases = JSON.parse(await readFile(new URL('./fixtures/rejection-cases.json', import.meta.url), 'utf8'));
test('shared golden report document satisfies the authoritative schema', () => {
  assert.equal(validateWorkflow(fixture).valid, true);
});
test('distinct aggregate output names remain valid', () => {
  const document = structuredClone(fixture);
  document.nodes[1].config.metrics.push({column: 'revenue', operation: 'average', output: 'revenue_average'});
  assert.equal(validateWorkflow(document).valid, true);
});
for (const {name, path, value} of rejectionCases) {
  test(`shared rejection corpus: ${name}`, () => {
    const document = structuredClone(fixture);
    const parent = path.slice(0, -1).reduce((current, key) => current[key], document);
    parent[path.at(-1)] = value;
    assert.equal(validateWorkflow(document).valid, false);
  });
}
for (const [label, mutate] of [
  ['unsupported graph schema', doc => {doc.graph_schema_version = '2.0';}],
  ['unsupported node implementation', doc => {doc.nodes[0].type = 'python.custom';}],
  ['unsupported node version', doc => {doc.nodes[0].type_version = '2.0.0';}],
  ['invalid node configuration', doc => {doc.nodes[0].config.max_rows = 10001;}],
  ['missing node input', doc => {doc.nodes[0].inputs = {};}],
  ['unknown document property', doc => {doc.credentials = 'secret';}],
  ['excessive retry limit', doc => {doc.policy.max_attempts = 4;}],
  ['custom expression in binding', doc => {doc.nodes[0].inputs.artifact_id = {source: 'expression', code: 'process.exit()'};}],
  ['malformed JSON pointer', doc => {doc.nodes[0].inputs.artifact_id.pointer = '/bad~2name';}],
  ['arbitrary system secret', doc => {doc.nodes[0].inputs.artifact_id = {source: 'system', key: 'api_key'};}],
  ['extra edges beyond limit', doc => {doc.edges = Array.from({length: 201}, () => ({from: 'parse', port: 'success', to: 'aggregate'}));}],
]) {
  test(`rejects ${label}`, () => {
    const document = structuredClone(fixture);
    mutate(document);
    assert.equal(validateWorkflow(document).valid, false);
  });
}

const advancedCases = JSON.parse(await readFile(new URL('./fixtures/advanced-cases.json', import.meta.url), 'utf8'));
test('terminal conditional routes require both ports and an output available on both paths', async () => {
  const document = JSON.parse(await readFile(new URL('./fixtures/conditional.valid.json', import.meta.url), 'utf8'));
  assert.deepEqual(validateWorkflow(document), {valid: true, issues: []});
  document.outputs.result = {source: 'node', node_id: 'matched', pointer: '/value'};
  assert.ok(validateWorkflow(document).issues.some(issue => issue.code === 'BINDING_NOT_AVAILABLE'));
  document.edges[2].port = 'true';
  assert.ok(validateWorkflow(document).issues.some(issue => issue.code === 'INVALID_BRANCH'));
});
test('Multi-Conditions routes can merge and continue with a common typed output', async () => {
  const document = JSON.parse(await readFile(new URL('./fixtures/multi-merge.valid.json', import.meta.url), 'utf8'));
  assert.deepEqual(validateWorkflow(document), {valid: true, issues: []});
  const wrongArm = structuredClone(document);
  wrongArm.nodes[5].inputs.case_1_value.node_id = 'followup';
  assert.ok(validateWorkflow(wrongArm).issues.some(issue => issue.code === 'BINDING_SCOPE_MISMATCH'));
  const duplicate = structuredClone(document);
  duplicate.nodes[1].config.cases[1].value = 'match';
  assert.ok(validateWorkflow(duplicate).issues.some(issue => issue.code === 'DUPLICATE_MATCH_CASE'));
  const wrongType = structuredClone(document);
  wrongType.nodes[1].config.cases[1].value = 5;
  assert.ok(validateWorkflow(wrongType).issues.some(issue => issue.code === 'CONDITION_TYPE_MISMATCH'));
  const missing = structuredClone(document);
  delete missing.nodes[5].inputs.default_value;
  assert.ok(validateWorkflow(missing).issues.some(issue => issue.code === 'INVALID_NODE_INPUTS'));
});
for (const {name, document, valid, codes} of advancedCases) {
  test(`shared advanced contract: ${name}`, () => {
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(issue => issue.code));
    for (const code of codes) assert.ok(actual.has(code), `Expected ${code}; received ${[...actual]}`);
  });
}

for (const [label, mutate] of [
  ['non-finite numbers', doc => {doc.ui = {value: Number.POSITIVE_INFINITY};}],
  ['non-JSON undefined values', doc => {doc.ui = {value: undefined};}],
  ['circular object values', doc => {doc.ui = {}; doc.ui.parent = doc.ui;}],
  ['unpaired Unicode surrogate', doc => {doc.name = '\ud800';}],
  ['oversized documents', doc => {doc.description = 'x'.repeat(1_048_577);}],
  ['sparse non-JSON array values', doc => {doc.ui = {values: new Array(3)};}],
  ['remote input schema references', doc => {doc.input_schema.properties.sales_file = {$ref: 'https://example.com/private'};}],
  ['nonlinear ordinary fork', doc => {doc.edges.push({from: 'parse', port: 'success', to: 'pdf'});}],
  ['unknown edge producer', doc => {doc.edges[0].from = 'missing';}],
  ['duplicate node IDs', doc => {doc.nodes[1].id = doc.nodes[0].id;}],
  ['non-dominating self input', doc => {doc.nodes[0].inputs.artifact_id = {source: 'node', node_id: 'parse', pointer: '/table_artifact'};}],
  ['missing required input pointer', doc => {doc.nodes[0].inputs.artifact_id.pointer = '/missing';}],
]) {
  test(`bounded semantic admission rejects ${label}`, () => {
    const document = structuredClone(fixture);
    mutate(document);
    assert.equal(validateWorkflow(document).valid, false);
  });
}

test('non-JSON getter properties are rejected without invoking them', () => {
  const document = structuredClone(fixture);
  let calls = 0;
  document.ui = {};
  Object.defineProperty(document.ui, 'value', {enumerable: true, get() {calls += 1; return 'unsafe';}});
  assert.equal(validateWorkflow(document).valid, false);
  assert.equal(calls, 0);
});

test('non-JSON hidden serializer hooks are rejected without invocation', () => {
  const document = structuredClone(fixture);
  let calls = 0;
  document.ui = {};
  Object.defineProperty(document.ui, 'toJSON', {value() {calls += 1; return {};}});
  assert.equal(validateWorkflow(document).valid, false);
  assert.equal(calls, 0);
});


const xlsxCases = JSON.parse(await readFile(new URL('./fixtures/xlsx-cases.json', import.meta.url), 'utf8'));
for (const {name, document, valid, codes} of xlsxCases) {
  test(`shared XLSX source contract: ${name}`, () => {
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(issue => issue.code));
    for (const code of codes) assert.ok(actual.has(code));
  });
}

const aggregationCases = JSON.parse(await readFile(new URL('./fixtures/aggregation-cases.json', import.meta.url), 'utf8'));
for (const {name, updates, valid, codes} of aggregationCases) {
  test(`shared versioned aggregation contract: ${name}`, () => {
    const document = structuredClone(fixture);
    for (const {path, value} of updates) {
      const parent = path.slice(0, -1).reduce((current, key) => current[key], document);
      parent[path.at(-1)] = structuredClone(value);
    }
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(issue => issue.code));
    for (const code of codes) assert.ok(actual.has(code), `Expected ${code}; received ${[...actual]}`);
  });
}

const filteredFixture = JSON.parse(await readFile(new URL('./fixtures/filtered-sales-report.valid.json', import.meta.url), 'utf8'));
const filterCases = JSON.parse(await readFile(new URL('./fixtures/filter-cases.json', import.meta.url), 'utf8'));
for (const {name, document, valid, codes} of filterCases) {
  test(`shared table.filter workflow contract: ${name}`, () => {
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
    const actual = new Set(result.issues.map(issue => issue.code));
    for (const code of codes) assert.ok(actual.has(code), `Expected ${code}; received ${[...actual]}`);
  });
}

const filterConfigCases = JSON.parse(await readFile(new URL('../../docs/contracts/table-filter-v1.cases.json', import.meta.url), 'utf8'));
for (const {id, config, valid} of filterConfigCases.cases) {
  test(`active table.filter configuration contract: ${id}`, () => {
    const document = structuredClone(filteredFixture);
    document.nodes[1].config = structuredClone(config);
    if (valid) {
      document.nodes[0].config.required_columns = [...new Set([
        'region', 'product', 'revenue', ...config.predicates.map(predicate => predicate.column),
      ])];
    }
    const result = validateWorkflow(document);
    assert.equal(result.valid, valid, JSON.stringify(result.issues));
  });
}

test('AI Nodes accept bound JSON and supply text to a following node', async () => {
  const document = JSON.parse(await readFile(new URL('./fixtures/ai-node.valid.json', import.meta.url), 'utf8'));
  assert.deepEqual(validateWorkflow(document), {valid: true, issues: []});
  document.nodes[1].config.instructions = '   ';
  assert.ok(validateWorkflow(document).issues.some(issue => issue.code === 'INVALID_NODE_CONFIG'));
  document.nodes[1].config.instructions = 'Analyze the text.';
  document.nodes[1].config.input_schema = {type: 'integer'};
  assert.equal(validateWorkflow(document).valid, false);
});
