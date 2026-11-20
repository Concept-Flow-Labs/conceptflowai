import Ajv2020 from 'ajv/dist/2020.js';
import schema from './workflow.schema.json' with {type: 'json'};
import registry from '../node-manifests/manifests.json' with {type: 'json'};

const ajv = new Ajv2020({allErrors: true, strict: false, ownProperties: true});
const validateStructure = ajv.compile(schema);
const manifests = new Map(registry.nodes.map(manifest => [`${manifest.type}@${manifest.type_version}`, {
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

const compatibilityAnnotations = new Set(['title', 'description']);
const compatibilityCommon = ['type', 'enum', 'const', ...compatibilityAnnotations];
const compatibilityKeywords = new Map([
  ['object', ['properties', 'required', 'additionalProperties']],
  ['array', ['items', 'minItems', 'maxItems', 'uniqueItems']],
  ['string', ['minLength', 'maxLength']],
  ['number', ['minimum', 'maximum']], ['integer', ['minimum', 'maximum']],
  ['boolean', []], ['null', []],
]);
const own = (value, key, fallback) => Object.hasOwn(value, key) ? value[key] : fallback;

function supportedCompatibilitySchema(value) {
  if (!object(value)) return false;
  const type = own(value, 'type');
  if (type === undefined) return Object.keys(value).every(key => compatibilityAnnotations.has(key));
  const keywords = compatibilityKeywords.get(type);
  if (!keywords || Object.keys(value).some(key => !compatibilityCommon.includes(key) && !keywords.includes(key))) return false;
  if (type === 'array') return Object.hasOwn(value, 'items') && supportedCompatibilitySchema(value.items);
  if (type === 'object') {
    const properties = own(value, 'properties', {}), required = own(value, 'required', []);
    return object(properties) && Array.isArray(required) && required.every(name => typeof name === 'string' && Object.hasOwn(properties, name))
      && typeof own(value, 'additionalProperties', true) === 'boolean'
      && Object.values(properties).every(supportedCompatibilitySchema);
  }
  return true;
}

function safeCompatibilityNumbers(value) {
  if (typeof value === 'number') return Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
  return value === null || typeof value !== 'object' || Object.values(value).every(safeCompatibilityNumbers);
}

function validCompatibilitySchema(value) {
  if (!finiteDocument(value, 0, new Set(), false) || !safeCompatibilityNumbers(value) || !supportedCompatibilitySchema(value)) return false;
  try { return ajv.validateSchema(value); } catch { return false; }
}

function numericBounds(value) {
  const lower = own(value, 'minimum', null), upper = own(value, 'maximum', null);
  return value.type === 'integer' ? [lower === null ? null : Math.ceil(lower), upper === null ? null : Math.floor(upper)] : [lower, upper];
}
const lengthBounds = (value, suffix) => [own(value, `min${suffix}`, 0), own(value, `max${suffix}`, null)];
function emptyBounds(value) {
  const bounds = ['integer', 'number'].includes(value.type) ? numericBounds(value)
    : value.type === 'string' ? lengthBounds(value, 'Length') : value.type === 'array' ? lengthBounds(value, 'Items') : null;
  return bounds !== null && bounds[0] !== null && bounds[1] !== null && bounds[0] > bounds[1];
}
function finiteValues(value) {
  if (Object.hasOwn(value, 'const')) return [value.const];
  if (Object.hasOwn(value, 'enum')) return value.enum;
  if (value.type === 'boolean') return [false, true];
  if (value.type === 'null') return [null];
  if (['integer', 'number'].includes(value.type)) {
    const [lower, upper] = numericBounds(value);
    if (lower !== null && upper !== null && lower === upper) return [lower];
  }
  if (value.type === 'string' && value.maxLength === 0) return [''];
  if (value.type === 'array' && value.maxItems === 0) return [[]];
  if (value.type === 'object' && value.additionalProperties === false && !Object.keys(value.properties ?? {}).length) return [{}];
  return null;
}
const boundsContained = ([lower, upper], [targetLower, targetUpper]) =>
  (targetLower === null || lower !== null && lower >= targetLower)
  && (targetUpper === null || upper !== null && upper <= targetUpper);

function assignable(source, target) {
  const finite = finiteValues(source);
  if (finite !== null) return finite.every(value => !ajv.validate(source, value) || ajv.validate(target, value));
  if (emptyBounds(source) || !Object.hasOwn(target, 'type')) return true;
  if (Object.hasOwn(target, 'const') || Object.hasOwn(target, 'enum')) return false;
  if (source.type !== target.type && !(source.type === 'integer' && target.type === 'number')) return false;
  if (['integer', 'number'].includes(source.type)) return boundsContained(numericBounds(source), numericBounds(target));
  if (source.type === 'string') return boundsContained(lengthBounds(source, 'Length'), lengthBounds(target, 'Length'));
  if (source.type === 'array') {
    if (!boundsContained(lengthBounds(source, 'Items'), lengthBounds(target, 'Items'))) return false;
    if (target.uniqueItems === true && source.uniqueItems !== true && (source.maxItems === undefined || source.maxItems > 1)) return false;
    return assignable(source.items, target.items);
  }
  if (source.type === 'object') {
    const from = own(source, 'properties', {}), to = own(target, 'properties', {});
    if ((target.required ?? []).some(name => !(source.required ?? []).includes(name))) return false;
    const sourceOpen = own(source, 'additionalProperties', true), targetOpen = own(target, 'additionalProperties', true);
    if (!targetOpen && sourceOpen) return false;
    for (const [name, selected] of Object.entries(from)) {
      if (Object.hasOwn(to, name)) { if (!assignable(selected, to[name])) return false; }
      else if (!targetOpen) return false;
    }
    if (sourceOpen && Object.entries(to).some(([name, selected]) => !Object.hasOwn(from, name) && !assignable({}, selected))) return false;
    return true;
  }
  return false;
}

/** Conservative proof for the bounded dialect; unsupported schemas fail closed. */
export function isSchemaAssignable(source, target) {
  return validCompatibilitySchema(source) && validCompatibilitySchema(target) && assignable(source, target);
}

const compatible = isSchemaAssignable;

function effectiveManifest(node) {
  const manifest = manifests.get(`${node.type}@${node.type_version}`);
  if (manifest && node.type === 'python.function') {
    if (inputSchemaIssues(node.config.input_schema).length || inputSchemaIssues(node.config.output_schema).length) return manifest;
    return {...manifest,
      input_schema: {type: 'object', properties: {value: node.config.input_schema}, required: ['value'], additionalProperties: false},
      output_schema: {type: 'object', properties: {value: node.config.output_schema}, required: ['value'], additionalProperties: false},
    };
  }
  if (!manifest || node.type !== 'logic.merge' || inputSchemaIssues(node.config.value_schema, '/config/value_schema').length) return manifest;
  return {...manifest,
    input_schema: {type: 'object', required: ['true_value', 'false_value'], additionalProperties: false,
      properties: {true_value: node.config.value_schema, false_value: node.config.value_schema}},
    output_schema: {type: 'object', required: ['value'], additionalProperties: false,
      properties: {value: node.config.value_schema}},
  };
}

function graphPlan(document, nodes, issues) {
  const outgoing = new Map([...nodes.keys()].map(id => [id, []]));
  const incoming = new Map([...nodes.keys()].map(id => [id, []]));
  document.edges.forEach((edge, index) => {
    if (!nodes.has(edge.from) || !nodes.has(edge.to)) {
      issues.push(issue('UNKNOWN_EDGE_NODE', `/edges/${index}`, 'Both edge endpoints must exist.'));
      return;
    }
    outgoing.get(edge.from).push(edge);
    incoming.get(edge.to).push(edge);
    const allowed = nodes.get(edge.from).type === 'logic.if' ? ['true', 'false'] : ['success'];
    if (!allowed.includes(edge.port)) issues.push(issue('UNKNOWN_PORT', `/edges/${index}/port`, 'Use a declared control port.'));
  });
  if (!nodes.has(document.entry_node_id)) issues.push(issue('UNKNOWN_ENTRY', '/entry_node_id', 'The entry node must exist.'));
  for (const node of nodes.values()) {
    const next = outgoing.get(node.id), previous = incoming.get(node.id);
    if (node.type === 'logic.if') {
      if (next.length !== 2 || new Set(next.map(edge => edge.port)).size !== 2 || !next.some(edge => edge.port === 'true') || !next.some(edge => edge.port === 'false')) {
        issues.push(issue('INVALID_BRANCH', '/edges', 'Exclusive branches require exactly one true and one false edge.'));
      }
    } else if (next.length > 1 && node.type !== 'logic.merge') issues.push(issue('UNSUPPORTED_CONTROL_FLOW', '/edges', 'Only exclusive condition nodes may fork.'));
    if (node.type === 'logic.merge') {
      if (previous.length !== 2 || next.length > 1) issues.push(issue('INVALID_MERGE', '/edges', 'An exclusive merge requires both branch arms and one continuation.'));
    } else if (previous.length > 1) issues.push(issue('UNSUPPORTED_CONTROL_FLOW', '/edges', 'Only a paired exclusive merge may join branches.'));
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
    if (node.type !== 'logic.if') continue;
    const mergeId = node.config.merge_node_id, merge = nodes.get(mergeId);
    if (!merge || merge.type !== 'logic.merge' || merge.config.branch_node_id !== node.id) {
      issues.push(issue('INVALID_MERGE', '/nodes', 'Each exclusive condition requires its own paired merge.'));
      continue;
    }
    const arms = {};
    for (const port of ['true', 'false']) {
      const start = outgoing.get(node.id).find(edge => edge.port === port)?.to;
      const pending = start ? [start] : [], members = new Set();
      while (pending.length) {
        const id = pending.pop();
        if (id === mergeId || members.has(id) || !nodes.has(id)) continue;
        members.add(id);
        for (const edge of outgoing.get(id)) pending.push(edge.to);
      }
      arms[port] = members;
      if (!start || !reaches(start, mergeId) || [...members].some(id => !outgoing.get(id).length)) {
        issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Every exclusive arm must reach its paired merge.'));
      }
      for (const id of members) {
        if (incoming.get(id).some(edge => edge.from !== node.id && !members.has(edge.from))
          || outgoing.get(id).some(edge => edge.to !== mergeId && !members.has(edge.to))) {
          issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Branch arms cannot be entered or exited through unrelated paths.'));
        }
      }
    }
    if ([...arms.true].some(id => arms.false.has(id))) issues.push(issue('INVALID_BRANCH_SCOPE', '/edges', 'Exclusive arms must stay disjoint until the paired merge.'));
    branches.set(mergeId, {branch: node.id, ...arms});
  }
  for (const node of nodes.values()) {
    if (node.type === 'logic.merge') {
      const branch = nodes.get(node.config.branch_node_id);
      if (!branch || branch.type !== 'logic.if' || branch.config.merge_node_id !== node.id) issues.push(issue('INVALID_MERGE', '/nodes', 'Each merge must be paired to exactly one exclusive condition.'));
    }
    if (node.type === 'logic.if') {
      for (const pair of branches.values()) {
        for (const arm of ['true', 'false']) {
          if (pair[arm].has(node.id) && !pair[arm].has(node.config.merge_node_id)) issues.push(issue('INVALID_BRANCH_SCOPE', '/nodes', 'Nested branches must merge within their parent arm.'));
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
    const consumerNode = nodes.get(consumer), pair = plan.branches.get(consumer);
    const arm = inputName === 'true_value' ? 'true' : inputName === 'false_value' ? 'false' : null;
    const ownedArm = consumerNode?.type === 'logic.merge' && arm && pair?.[arm].has(binding.node_id);
    if (consumerNode?.type === 'logic.merge' && arm && pair?.[arm === 'true' ? 'false' : 'true'].has(binding.node_id)) return {issue: issue('BINDING_SCOPE_MISMATCH', path, 'Merge inputs may only reference their matching branch arm or a common producer.')};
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
  if (Object.keys(document.connection_bindings).length) issues.push(issue('UNSUPPORTED_CONNECTIONS', '/connection_bindings', 'This contract has no authorized external connection nodes.'));
  const nodes = new Map(document.nodes.map(node => [node.id, node]));
  if (nodes.size !== document.nodes.length) issues.push(issue('DUPLICATE_NODE', '/nodes', 'Node IDs must be unique.'));
  const plan = graphPlan(document, nodes, issues);
  const graphInvalid = issues.some(item => ['DUPLICATE_NODE', 'UNKNOWN_ENTRY', 'UNKNOWN_EDGE_NODE', 'UNSUPPORTED_CONTROL_FLOW', 'CYCLIC_GRAPH', 'UNREACHABLE_NODE', 'INVALID_BRANCH', 'INVALID_MERGE', 'INVALID_BRANCH_SCOPE', 'UNKNOWN_PORT'].includes(item.code));
  document.nodes.forEach((node, index) => {
    const path = `/nodes/${index}`, manifest = effectiveManifest(node);
    if (!manifest) { issues.push(issue('UNSUPPORTED_NODE', path, 'The pinned node is absent from the contract registry.')); return; }
    const validConfig = manifest.validateConfig(node.config);
    if (!validConfig) issues.push(issue('INVALID_NODE_CONFIG', `${path}/config`, 'The configuration does not satisfy the node contract.'));
    if (validConfig && node.type === 'table.aggregate') {
      const outputNames = node.config.metrics.map(metric => metric.output);
      if (new Set(outputNames).size !== outputNames.length || outputNames.some(name => node.config.group_by.includes(name))) issues.push(issue('INVALID_NODE_CONFIG', `${path}/config/metrics`, 'Metric output names must be unique and distinct from grouping columns.'));
    }
    if (node.type === 'logic.merge') issues.push(...inputSchemaIssues(node.config.value_schema, `${path}/config/value_schema`));
    if (validConfig && node.type === 'python.function') {
      for (const field of ['input_schema', 'output_schema']) issues.push(...inputSchemaIssues(node.config[field], `${path}/config/${field}`));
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
  });
  if (!graphInvalid) {
    for (const [name, binding] of Object.entries(document.outputs)) {
      const result = bindingInfo(binding, null, document, nodes, plan, null, `/outputs/${escaped(name)}`);
      if (result.issue) issues.push(result.issue);
    }
  }
  return {valid: issues.length === 0, issues};
}
