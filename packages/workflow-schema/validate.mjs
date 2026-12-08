import {fieldMappingSchema, isSchemaAssignable} from './compatibility.mjs';
export {isSchemaAssignable} from './compatibility.mjs';
import Ajv2020 from 'ajv/dist/2020.js';
import schema from './workflow.schema.json' with {type: 'json'};
import registry from '../node-manifests/manifests.json' with {type: 'json'};
import connectorCatalog from '../../src/conceptflowai/connectors/assets/catalog.v1.json' with {type: 'json'};

const ajv = new Ajv2020({allErrors: true, strict: false, ownProperties: true});
const validateStructure = ajv.compile(schema);
const manifests = new Map([...registry.nodes, ...registry.retired_nodes].map(manifest => [`${manifest.type}@${manifest.type_version}`, {
  ...manifest,
  validateConfig: ajv.compile(manifest.config_schema),
}]));
const schemaKeywords = new Set([
  'type', 'properties', 'required', 'additionalProperties', 'items', 'enum', 'const',
  'minItems', 'maxItems', 'uniqueItems', 'minLength', 'maxLength', 'minimum', 'maximum',
  'title', 'description',
]);
const jsonTypes = new Set(['object', 'array', 'string', 'number', 'integer', 'boolean', 'null']);
const issue = (code, path, message) => ({code, path, message});
const object = value => typeof value === 'object' && value !== null && !Array.isArray(value);
const escaped = value => String(value).replaceAll('~', '~0').replaceAll('/', '~1');

function finiteDocument(value, depth = 0, parents = new Set(), wellFormedStrings = true) {
  if (depth > 32) return false;
  if (value === null || typeof value === 'boolean') return true;
  if (typeof value === 'number') return Number.isFinite(value);
  if (typeof value === 'string') return !wellFormedStrings || value.isWellFormed();
  if (typeof value !== 'object' || parents.has(value) || Object.getOwnPropertySymbols(value).length) return false;
  if (Array.isArray(value) && (value.length > 1_048_576 || Object.keys(value).length !== value.length || Object.keys(value).some((key, index) => key !== String(index)))) return false;
  if (Object.entries(Object.getOwnPropertyDescriptors(value)).some(([key, descriptor]) => !Object.hasOwn(descriptor, 'value') || !descriptor.enumerable && !(Array.isArray(value) && key === 'length'))) return false;
  if (!Array.isArray(value) && Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null) return false;
  parents.add(value);
  const valid = Object.values(value).every(child => finiteDocument(child, depth + 1, parents, wellFormedStrings));
  parents.delete(value);
  return valid;
}

function inputSchemaIssues(value, path = '/input_schema') {
  if (!object(value) || Object.keys(value).some(key => !schemaKeywords.has(key)) || !jsonTypes.has(value.type)) {
    return [issue('UNSUPPORTED_INPUT_SCHEMA', path, 'Use supported explicit JSON Schema types and keywords.')];
  }
  if (!ajv.validateSchema(value)) return [issue('INVALID_INPUT_SCHEMA', path, 'The input schema is malformed.')];
  const issues = [];
  if (value.type === 'object') {
    if (value.additionalProperties !== false) issues.push(issue('UNSUPPORTED_INPUT_SCHEMA', path, 'Objects must reject additional properties.'));
    const properties = value.properties ?? {};
    if ((value.required ?? []).some(name => !Object.hasOwn(properties, name))) issues.push(issue('INVALID_INPUT_SCHEMA', path, 'Required fields must have declared properties.'));
    for (const [name, child] of Object.entries(properties)) issues.push(...inputSchemaIssues(child, `${path}/properties/${escaped(name)}`));
  }
  if (value.type === 'array') {
    if (!object(value.items)) issues.push(issue('UNSUPPORTED_INPUT_SCHEMA', path, 'Arrays require an explicit item schema.'));
    else issues.push(...inputSchemaIssues(value.items, `${path}/items`));
  }
  return issues;
}

function pointerSchema(value, pointer) {
  let current = value;
  let guaranteed = true;
  for (const token of pointer.split('/').slice(1)) {
    const name = token.replaceAll('~1', '/').replaceAll('~0', '~');
    if (current.type !== 'object' || !Object.hasOwn(current.properties ?? {}, name)) return null;
    guaranteed &&= (current.required ?? []).includes(name);
    current = current.properties[name];
  }
  return {schema: current, guaranteed};
}


const compatible = isSchemaAssignable;
const jsonNode = node => ['python.function', 'connector.operation', 'ai.analyze', 'data.map_fields'].includes(node.type);
const isBranch = node => ['logic.if', 'logic.match'].includes(node?.type);
const branchPorts = node => node.type === 'logic.if' ? ['true', 'false']
  : [...(Array.isArray(node.config.cases) ? node.config.cases.flatMap(item => typeof item?.port === 'string' ? [item.port] : []) : []), 'default'];

function effectiveManifest(node, branch) {
  const manifest = manifests.get(`${node.type}@${node.type_version}`);
  if (manifest && jsonNode(node)) {
    const output = node.type === 'data.map_fields' ? fieldMappingSchema(node.config) : node.config.output_schema;
    if (inputSchemaIssues(node.config.input_schema).length || inputSchemaIssues(output).length) return manifest;
    return {...manifest,
      input_schema: {type: 'object', properties: {value: node.config.input_schema}, required: ['value'], additionalProperties: false},
      output_schema: {type: 'object', properties: {value: output}, required: ['value'], additionalProperties: false},
    };
  }
  if (!manifest || node.type !== 'logic.merge' || inputSchemaIssues(node.config.value_schema, '/config/value_schema').length) return manifest;
  const required = (branch ? branchPorts(branch) : ['true', 'false']).map(port => port + '_value');
  return {...manifest,
    input_schema: {type: 'object', required, additionalProperties: false,
      properties: Object.fromEntries(required.map(port => [port, node.config.value_schema]))},
    output_schema: {type: 'object', required: ['value'], additionalProperties: false,
      properties: {value: node.config.value_schema}},
  };
}

function graphPlan(document, nodes, issues) {
  const dag = document.policy.execution_profile === 'dag.v1';
  const outgoing = new Map([...nodes.keys()].map(id => [id, []]));
  const incoming = new Map([...nodes.keys()].map(id => [id, []]));
  document.edges.forEach((edge, index) => {
    if (!nodes.has(edge.from) || !nodes.has(edge.to)) {
      issues.push(issue('UNKNOWN_EDGE_NODE', `/edges/${index}`, 'Both edge endpoints must exist.'));
      return;
    }
    outgoing.get(edge.from).push(edge);
    incoming.get(edge.to).push(edge);
    const source = nodes.get(edge.from);
    const allowed = isBranch(source) ? branchPorts(source) : ['success'];
    if (!allowed.includes(edge.port)) issues.push(issue('UNKNOWN_PORT', `/edges/${index}/port`, 'Use a declared control port.'));
  });
  if (!nodes.has(document.entry_node_id)) issues.push(issue('UNKNOWN_ENTRY', '/entry_node_id', 'The entry node must exist.'));
  for (const node of nodes.values()) {
    const next = outgoing.get(node.id), previous = incoming.get(node.id);
    if (isBranch(node)) {
      const ports = branchPorts(node);
      const connected = new Set(next.map(edge => edge.port));
      if (next.length !== ports.length || connected.size !== ports.length || ports.some(port => !connected.has(port))) {
        issues.push(issue('INVALID_BRANCH', '/edges', 'Connect exactly one path per branch route.'));
      }
    } else if (!dag && next.length > 1 && node.type !== 'logic.merge' && node.type !== 'logic.join') issues.push(issue('UNSUPPORTED_CONTROL_FLOW', '/edges', 'Enable parallel execution to connect multiple paths.'));
    if (node.type === 'logic.merge') {
      if (previous.length < 2 || (!dag && next.length > 1)) issues.push(issue('INVALID_MERGE', '/edges', 'A merge requires one incoming path per branch route.'));
    } else if (node.type === 'logic.join') {
      if (!dag || previous.length < 2 || new Set(previous.map(edge => edge.from)).size !== previous.length) issues.push(issue('INVALID_JOIN', `/nodes/${document.nodes.indexOf(node)}`, 'Enable parallel execution and connect at least two distinct upstream steps.'));
    } else if (previous.length > 1) issues.push(issue('UNSUPPORTED_CONTROL_FLOW', '/edges', 'Use a Join for parallel paths and a matching Merge for exclusive routes.'));
  }
  if (incoming.get(document.entry_node_id)?.length) issues.push(issue('CYCLIC_GRAPH', '/edges', 'The invocation entry cannot have incoming edges.'));
  const pending = [document.entry_node_id], reachable = new Set();
  while (pending.length) {
    const id = pending.pop();
    if (!nodes.has(id) || reachable.has(id)) continue;
    reachable.add(id);
    for (const edge of outgoing.get(id)) pending.push(edge.to);
  }
  if (reachable.size !== nodes.size) issues.push(issue('UNREACHABLE_NODE', '/nodes', 'Every node must be reachable from the invocation entry.'));
  const degrees = new Map([...incoming].map(([id, edges]) => [id, edges.length]));
  const queue = [...degrees].filter(([, count]) => count === 0).map(([id]) => id), order = [];
  while (queue.length) {
    const id = queue.shift();
    order.push(id);
    for (const edge of outgoing.get(id)) {
      degrees.set(edge.to, degrees.get(edge.to) - 1);
      if (degrees.get(edge.to) === 0) queue.push(edge.to);
    }
  }
  if (order.length !== nodes.size) issues.push(issue('CYCLIC_GRAPH', '/edges', 'Workflow control flow must be acyclic.'));
  const reaches = (source, target) => {
    const pending = [source], visited = new Set();
    while (pending.length) {
      const id = pending.pop();
      if (id === target) return true;
      if (visited.has(id)) continue;
      visited.add(id);
      for (const edge of outgoing.get(id) ?? []) pending.push(edge.to);
    }
    return false;
  };
  const dominators = new Map();
  for (const id of order) {
    const predecessors = incoming.get(id).map(edge => dominators.get(edge.from) ?? new Set());
    const common = predecessors.length ? new Set([...predecessors[0]].filter(value => predecessors.every(set => set.has(value)))) : new Set();
    common.add(id);
    dominators.set(id, common);
  }
  const branches = new Map();
  for (const node of nodes.values()) {
    if (!isBranch(node) || node.config.merge_node_id == null) continue;
    const mergeId = node.config.merge_node_id, merge = nodes.get(mergeId);
    if (!merge || merge.type !== 'logic.merge' || merge.config.branch_node_id !== node.id) {
      issues.push(issue('INVALID_MERGE', '/nodes', 'Each exclusive condition requires its own paired merge.'));
      continue;
    }
    if (incoming.get(mergeId).length !== outgoing.get(node.id).length) issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Connect one end per route to the paired merge.'));
    const arms = new Map();
    const assigned = new Set();
    for (const port of branchPorts(node)) {
      const start = outgoing.get(node.id).find(edge => edge.port === port)?.to;
      const pending = start ? [start] : [], members = new Set();
      while (pending.length) {
        const id = pending.pop();
        if (id === mergeId || members.has(id) || !nodes.has(id)) continue;
        members.add(id);
        for (const edge of outgoing.get(id)) pending.push(edge.to);
      }
      arms.set(port, members);
      const touches = start === mergeId ? 1 : [...members].flatMap(id => outgoing.get(id)).filter(edge => edge.to === mergeId).length;
      if (!start || touches !== 1 || [...members].some(id => !outgoing.get(id).length)) {
        issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Every exclusive arm must reach its paired merge.'));
      }
      for (const id of members) {
        if (assigned.has(id)) issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Exclusive arms must stay disjoint until the paired merge.'));
        assigned.add(id);
        if (incoming.get(id).some(edge => edge.from !== node.id && !members.has(edge.from))
          || outgoing.get(id).some(edge => edge.to !== mergeId && !members.has(edge.to))) {
          issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Branch arms cannot be entered or exited through unrelated paths.'));
        }
      }
    }
    branches.set(mergeId, arms);
  }
  for (const node of nodes.values()) {
    if (node.type === 'logic.merge') {
      const branch = nodes.get(node.config.branch_node_id);
      if (!isBranch(branch) || branch.config.merge_node_id !== node.id) issues.push(issue('INVALID_MERGE', '/nodes', 'Each merge must be paired to exactly one exclusive condition.'));
    }
    if (isBranch(node)) {
      for (const pair of branches.values()) {
        for (const members of pair.values()) {
          if (members.has(node.id) && !members.has(node.config.merge_node_id)) issues.push(issue('INVALID_BRANCH_SCOPE', '/nodes', 'Nested branches must merge within their parent arm.'));
        }
      }
    }
  }
  const terminals = [...nodes.keys()].filter(id => !outgoing.get(id).length);
  return {outgoing, incoming, order, dominators, branches, reaches, terminals};
}

function structuralSchema(value) {
  const result = {type: value.type};
  if (value.type === 'array') result.items = structuralSchema(value.items ?? {});
  if (value.type === 'object') {
    result.properties = Object.fromEntries(Object.entries(value.properties ?? {}).map(([name, child]) => [name, structuralSchema(child)]));
    if (value.required) result.required = value.required;
    if (value.additionalProperties !== undefined) result.additionalProperties = value.additionalProperties;
  }
  return result;
}

function bindingInfo(binding, expected, document, nodes, plan, consumer, path, {exists = false, inputName} = {}) {
  if (binding.source === 'iteration') return {issue: issue('UNSUPPORTED_BINDING', path, 'Iteration bindings require a loop profile.')};
  let selected;
  if (binding.source === 'literal') {
    if (expected && !ajv.validate(expected, binding.value)) return {issue: issue('BINDING_TYPE_MISMATCH', path, 'The literal does not satisfy the declared input schema.')};
    const infer = value => {
      if (value === null) return {type: 'null'};
      if (Array.isArray(value)) {
        const schemas = value.map(infer);
        const first = schemas[0];
        const numeric = first && ['integer', 'number'].includes(first.type) && schemas.every(item => ['integer', 'number'].includes(item.type));
        return {type: 'array', items: numeric ? {type: 'number'} : first && schemas.every(item => JSON.stringify(item) === JSON.stringify(first)) ? first : {}};
      }
      if (object(value)) return {type: 'object'};
      return {type: typeof value === 'number' ? Number.isInteger(value) ? 'integer' : 'number' : typeof value};
    };
    return {schema: infer(binding.value), guaranteed: true};
  }
  if (binding.source === 'system') {
    if (binding.key === 'scheduled_occurrence_time') return {issue: issue('UNSUPPORTED_BINDING', path, 'Scheduled values are unavailable in the manual profile.')};
    selected = {schema: {type: 'string', minLength: 36, maxLength: 36}, guaranteed: true};
  } else if (binding.source === 'input') {
    selected = pointerSchema(document.input_schema, binding.pointer);
  } else if (binding.source === 'node') {
    const producer = nodes.get(binding.node_id);
    if (!producer) return {issue: issue('UNKNOWN_BINDING_NODE', path, 'The referenced producer does not exist.')};
    const pair = plan.branches.get(consumer);
    const port = inputName?.endsWith('_value') ? inputName.slice(0, -6) : null;
    const arm = pair?.get(port);
    const ownedArm = arm?.has(binding.node_id) && plan.incoming.get(consumer).some(edge =>
      arm.has(edge.from) && plan.dominators.get(edge.from)?.has(binding.node_id));
    if (arm && [...pair].some(([other, members]) => other !== port && members.has(binding.node_id))) return {issue: issue('BINDING_SCOPE_MISMATCH', path, 'Merge inputs may only reference their matching branch arm or a common producer.')};
    const dominates = consumer ? binding.node_id !== consumer && plan.dominators.get(consumer)?.has(binding.node_id)
      : plan.terminals.every(id => plan.dominators.get(id)?.has(binding.node_id));
    const precedes = consumer ? binding.node_id !== consumer && plan.reaches(binding.node_id, consumer) : plan.terminals.some(id => plan.reaches(binding.node_id, id));
    if (!precedes || (!dominates && !ownedArm && !binding.optional && !exists)) return {issue: issue('BINDING_NOT_AVAILABLE', path, 'A required producer must dominate its consumer; branch values need explicit defaults.')};
    const manifest = effectiveManifest(producer);
    if (!manifest) return {};
    selected = pointerSchema(manifest.output_schema, binding.pointer);
    if (selected && !dominates && !ownedArm) selected.guaranteed = false;
  }
  if (!selected) return {issue: issue('UNRESOLVED_BINDING', path, 'The pointer must select a declared value.')};
  if (!selected.guaranteed && !binding.optional && !exists) return {issue: issue('UNRESOLVED_BINDING', path, 'An optional value needs an explicit optional binding and default.')};
  if (binding.optional && !ajv.validate(expected ?? structuralSchema(selected.schema), binding.default)) return {issue: issue('INVALID_BINDING_DEFAULT', path, 'The explicit default must satisfy the destination type.')};
  if (expected && !compatible(selected.schema, expected)) return {issue: issue('BINDING_TYPE_MISMATCH', path, 'Source and destination types must match without coercion.')};
  return selected;
}

function conditionIssues(condition, document, nodes, plan, consumer, path) {
  const issues = [];
  let count = 0;
  const safeNumbers = value => {
    if (typeof value === 'number') return Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
    return value === null || typeof value !== 'object' || Object.values(value).every(safeNumbers);
  };
  const walk = (value, depth, location) => {
    count += 1;
    if (depth > 8 || count > 100) {
      issues.push(issue('CONDITION_LIMIT_EXCEEDED', location, 'Use at most eight condition levels and 100 condition nodes.'));
      return;
    }
    if (value.op === 'and' || value.op === 'or') {
      value.args.forEach((child, index) => walk(child, depth + 1, `${location}/args/${index}`));
      return;
    }
    if (value.op === 'not') { walk(value.arg, depth + 1, `${location}/arg`); return; }
    for (const key of value.op === 'exists' ? ['value'] : ['left', 'right']) {
      const operand = value[key];
      if (operand?.source === 'literal' && !safeNumbers(operand.value)) issues.push(issue('CONDITION_NUMBER_INVALID', `${location}/${key}`, 'Condition numbers must stay within the portable safe numeric range.'));
      if (operand?.optional && !safeNumbers(operand.default)) issues.push(issue('CONDITION_NUMBER_INVALID', `${location}/${key}/default`, 'Condition numbers must stay within the portable safe numeric range.'));
    }
    if (value.op === 'exists') {
      const result = bindingInfo(value.value, null, document, nodes, plan, consumer, `${location}/value`, {exists: true});
      if (result.issue) issues.push(result.issue);
      return;
    }
    const left = bindingInfo(value.left, null, document, nodes, plan, consumer, `${location}/left`);
    const right = bindingInfo(value.right, null, document, nodes, plan, consumer, `${location}/right`);
    if (left.issue || right.issue) {
      if (left.issue) issues.push(left.issue);
      if (right.issue) issues.push(right.issue);
      return;
    }
    if (!left.schema || !right.schema) return;
    const l = left.schema.type, r = right.schema.type;
    const numeric = type => type === 'integer' || type === 'number';
    const conditionCompatible = (a, b) => {
      if (numeric(a.type) && numeric(b.type)) return true;
      if (!a.type || a.type !== b.type) return false;
      return a.type !== 'array' || conditionCompatible(a.items ?? {}, b.items ?? {});
    };
    let valid;
    if (['lt', 'lte', 'gt', 'gte'].includes(value.op)) valid = numeric(l) && numeric(r);
    else if (value.op === 'contains') valid = l === 'string' && r === 'string'
      || l === 'array' && conditionCompatible(left.schema.items ?? {}, right.schema);
    else valid = conditionCompatible(left.schema, right.schema) || l === 'array' && r === 'array' && (!Object.keys(left.schema.items ?? {}).length || !Object.keys(right.schema.items ?? {}).length);
    if (!valid) issues.push(issue('CONDITION_TYPE_MISMATCH', location, 'Condition operands require compatible explicit types.'));
  };
  walk(condition, 1, path);
  return issues;
}

/** Shared interchange validation only. Server publication and runtime capabilities remain authoritative. */
export function validateWorkflow(document) {
  if (!finiteDocument(document) || new TextEncoder().encode(JSON.stringify(document)).length > 1_048_576) {
    return {valid: false, issues: [issue('DOCUMENT_LIMIT_EXCEEDED', '/', 'Use finite JSON within the 1 MiB and 32-level bounds.')]};
  }
  if (!validateStructure(document)) {
    return {valid: false, issues: validateStructure.errors.map(error => issue('INVALID_DOCUMENT', error.instancePath || '/', 'The value does not satisfy the workflow schema.'))};
  }
  const issues = inputSchemaIssues(document.input_schema);
  if (document.input_schema.type !== 'object') issues.push(issue('INVALID_INPUT_SCHEMA', '/input_schema', 'Workflow inputs must be an object.'));
  if (issues.length) return {valid: false, issues};
  const aliases = new Set(document.nodes.filter(node => node.type === 'connector.operation' && typeof node.config.connection_alias === 'string').map(node => node.config.connection_alias));
  if (Object.keys(document.connection_bindings).length && !aliases.size) issues.push(issue('UNSUPPORTED_CONNECTIONS', '/connection_bindings', 'The report contract has no external connection nodes.'));
  for (const alias of aliases) {
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(document.connection_bindings[alias] ?? '')) issues.push(issue('CONNECTOR_CONNECTION_REQUIRED', `/connection_bindings/${escaped(alias)}`, 'Bind this alias to an owned active connector account before publication.'));
  }
  for (const alias of Object.keys(document.connection_bindings)) if (aliases.size && !aliases.has(alias)) issues.push(issue('UNUSED_CONNECTION_BINDING', `/connection_bindings/${escaped(alias)}`, 'Remove the unused connector account binding.'));
  const nodes = new Map(document.nodes.map(node => [node.id, node]));
  if (nodes.size !== document.nodes.length) issues.push(issue('DUPLICATE_NODE', '/nodes', 'Node IDs must be unique.'));
  const plan = graphPlan(document, nodes, issues);
  const graphInvalid = issues.some(item => ['DUPLICATE_NODE', 'UNKNOWN_ENTRY', 'UNKNOWN_EDGE_NODE', 'UNSUPPORTED_CONTROL_FLOW', 'CYCLIC_GRAPH', 'UNREACHABLE_NODE', 'INVALID_BRANCH', 'INVALID_MERGE', 'INVALID_JOIN', 'INVALID_BRANCH_SCOPE', 'UNKNOWN_PORT'].includes(item.code));
  document.nodes.forEach((node, index) => {
    const path = `/nodes/${index}`, manifest = effectiveManifest(node, nodes.get(node.config.branch_node_id));
    if (!manifest) { issues.push(issue('UNSUPPORTED_NODE', path, 'The pinned node is absent from the contract registry.')); return; }
    const validConfig = manifest.validateConfig(node.config);
    if (!validConfig) issues.push(issue('INVALID_NODE_CONFIG', `${path}/config`, 'The configuration does not satisfy the node contract.'));
    if (validConfig && node.type === 'table.aggregate') {
      const outputNames = node.config.metrics.map(metric => metric.output);
      if (new Set(outputNames).size !== outputNames.length || outputNames.some(name => node.config.group_by.includes(name))) issues.push(issue('INVALID_NODE_CONFIG', `${path}/config/metrics`, 'Metric output names must be unique and distinct from grouping columns.'));
    }
    if (node.type === 'logic.merge') issues.push(...inputSchemaIssues(node.config.value_schema, `${path}/config/value_schema`));
    if (validConfig && jsonNode(node)) {
      const fields = node.type === 'data.map_fields' ? ['input_schema'] : ['input_schema', 'output_schema'];
      for (const field of fields) issues.push(...inputSchemaIssues(node.config[field], `${path}/config/${field}`));
      if (node.type === 'data.map_fields' && !fieldMappingSchema(node.config)) {
        issues.push(issue('INVALID_FIELD_MAPPING', `${path}/config/fields`, 'Choose declared input fields and use distinct output names.'));
      }
      if (node.type === 'connector.operation') {
        const operation = connectorCatalog.operations.find(value => value.operation_id === node.config.operation_id && value.version === 1);
        if (!operation) issues.push(issue('CONNECTOR_OPERATION_UNKNOWN', `${path}/config/operation_id`, 'Select a versioned operation from the installed connector catalog.'));
        else if (!isSchemaAssignable(node.config.input_schema, operation.input_schema)) issues.push(issue('CONNECTOR_INPUT_SCHEMA_MISMATCH', `${path}/config/input_schema`, 'The declared arguments must fit the selected operation contract.'));
      }
    }
    const required = manifest.input_schema.required ?? [], supplied = Object.keys(node.inputs), allowed = Object.keys(manifest.input_schema.properties ?? {});
    if (required.some(name => !Object.hasOwn(node.inputs, name)) || supplied.some(name => !allowed.includes(name))) issues.push(issue('INVALID_NODE_INPUTS', `${path}/inputs`, 'Provide declared required inputs without unknown inputs.'));
    if (!graphInvalid) {
      for (const [name, binding] of Object.entries(node.inputs)) {
        const result = bindingInfo(binding, manifest.input_schema.properties?.[name], document, nodes, plan, node.id, `${path}/inputs/${escaped(name)}`, {inputName: name});
        if (result.issue) issues.push(result.issue);
      }
      if (node.type === 'logic.if' && validConfig) issues.push(...conditionIssues(node.config.condition, document, nodes, plan, node.id, `${path}/config/condition`));
    }
    if (node.type === 'logic.match' && validConfig) {
      const ports = new Set(), values = new Set();
      const selected = graphInvalid ? {} : bindingInfo(node.config.selector, null, document, nodes, plan, node.id, `${path}/config/selector`);
      if (selected.issue) issues.push(selected.issue);
      const kind = selected.schema?.type === 'integer' ? 'number' : selected.schema?.type;
      node.config.cases.forEach(({port, value}, index) => {
        const at = `${path}/config/cases/${index}`;
        if (ports.has(port) || values.has(value)) issues.push(issue('DUPLICATE_MATCH_CASE', at, 'Case values and route identifiers must be unique.'));
        ports.add(port); values.add(value);
        if (typeof value === 'number' && Math.abs(value) > Number.MAX_SAFE_INTEGER) issues.push(issue('CONDITION_NUMBER_INVALID', at, 'Case numbers must be within the safe numeric range.'));
        if (selected.schema && kind !== (value === null ? 'null' : typeof value)) issues.push(issue('CONDITION_TYPE_MISMATCH', at, "Each case must match the selected field's type."));
      });
    }
  });
  if (!graphInvalid) {
    for (const [name, binding] of Object.entries(document.outputs)) {
      const result = bindingInfo(binding, null, document, nodes, plan, null, `/outputs/${escaped(name)}`);
      if (result.issue) issues.push(result.issue);
    }
  }
  return {valid: issues.length === 0, issues};
}
