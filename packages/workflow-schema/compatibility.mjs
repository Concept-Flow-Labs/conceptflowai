/** Conservative bounded JSON Schema assignability without code generation.
 * This module is safe under script-src self; it never evaluates source strings.
 */
const object = value => typeof value === 'object' && value !== null && !Array.isArray(value);
function finiteDocument(value, depth = 0, parents = new Set()) {
  if (depth > 32) return false;
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return true;
  if (typeof value === 'number') return Number.isFinite(value);
  if (typeof value !== 'object' || parents.has(value) || Object.getOwnPropertySymbols(value).length) return false;
  if (Array.isArray(value) && (value.length > 1_048_576 || Object.keys(value).length !== value.length || Object.keys(value).some((key, index) => key !== String(index)))) return false;
  if (Object.entries(Object.getOwnPropertyDescriptors(value)).some(([key, descriptor]) => !Object.hasOwn(descriptor, 'value') || !descriptor.enumerable && !(Array.isArray(value) && key === 'length'))) return false;
  if (!Array.isArray(value) && Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null) return false;
  parents.add(value);
  const valid = Object.values(value).every(child => finiteDocument(child, depth + 1, parents));
  parents.delete(value);
  return valid;
}
function fingerprint(value) {
  if (Array.isArray(value)) return '[' + value.map(fingerprint).join(',') + ']';
  if (object(value)) return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + fingerprint(value[key])).join(',') + '}';
  return JSON.stringify(value);
}
function schemaShapeValid(schema) {
  if (Object.hasOwn(schema, 'title') && typeof schema.title !== 'string' || Object.hasOwn(schema, 'description') && typeof schema.description !== 'string') return false;
  for (const name of ['minimum', 'maximum']) if (Object.hasOwn(schema, name) && (typeof schema[name] !== 'number' || !Number.isFinite(schema[name]))) return false;
  for (const name of ['minLength', 'maxLength', 'minItems', 'maxItems']) if (Object.hasOwn(schema, name) && (!Number.isSafeInteger(schema[name]) || schema[name] < 0)) return false;
  if (Object.hasOwn(schema, 'uniqueItems') && typeof schema.uniqueItems !== 'boolean') return false;
  if (Object.hasOwn(schema, 'enum') && !Array.isArray(schema.enum)) return false;
  if (schema.type === 'array') return schemaShapeValid(schema.items);
  if (schema.type === 'object') {
    const required = schema.required ?? [];
    return required.every(name => typeof name === 'string') && new Set(required).size === required.length && Object.values(schema.properties ?? {}).every(schemaShapeValid);
  }
  return true;
}
function valueSatisfiesSchema(schema, value) {
  if (Object.hasOwn(schema, 'const') && fingerprint(value) !== fingerprint(schema.const)) return false;
  if (Object.hasOwn(schema, 'enum') && !schema.enum.some(item => fingerprint(item) === fingerprint(value))) return false;
  const type = schema.type;
  if (type === undefined) return true;
  if (type === 'null') return value === null;
  if (type === 'boolean') return typeof value === 'boolean';
  if (type === 'integer' || type === 'number') return typeof value === 'number' && Number.isFinite(value) && (type !== 'integer' || Number.isInteger(value)) && (!Object.hasOwn(schema, 'minimum') || value >= schema.minimum) && (!Object.hasOwn(schema, 'maximum') || value <= schema.maximum);
  if (type === 'string') return typeof value === 'string' && Array.from(value).length >= (schema.minLength ?? 0) && (!Object.hasOwn(schema, 'maxLength') || Array.from(value).length <= schema.maxLength);
  if (type === 'array') return Array.isArray(value) && value.length >= (schema.minItems ?? 0) && (!Object.hasOwn(schema, 'maxItems') || value.length <= schema.maxItems) && (!schema.uniqueItems || new Set(value.map(fingerprint)).size === value.length) && value.every(item => valueSatisfiesSchema(schema.items, item));
  if (type === 'object') return object(value) && (schema.required ?? []).every(name => Object.hasOwn(value, name)) && Object.entries(value).every(([name, item]) => Object.hasOwn(schema.properties ?? {}, name) ? valueSatisfiesSchema(schema.properties[name], item) : schema.additionalProperties !== false);
  return false;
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
  return finiteDocument(value) && safeCompatibilityNumbers(value) && supportedCompatibilitySchema(value) && schemaShapeValid(value);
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
  if (finite !== null) return finite.every(value => !valueSatisfiesSchema(source, value) || valueSatisfiesSchema(target, value));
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
/** Derive a record's output schema from explicit field selections. */
export function fieldMappingSchema(config) {
  const source = config?.input_schema;
  const fields = config?.fields === undefined ? [] : config.fields;
  if (!source || typeof source !== 'object' || Array.isArray(source) || !Array.isArray(fields)) return null;
  if (!fields.length) return source;
  const required = source.required ?? [];
  if (source.type !== 'object' || !source.properties || !Array.isArray(required)) return null;
  const properties = new Map();
  const requiredTargets = [];
  for (const field of fields) {
    if (!field || typeof field.source !== 'string'
      || !Object.hasOwn(source.properties, field.source) || typeof field.target !== 'string'
      || Array.from(field.target).length < 1 || Array.from(field.target).length > 128
      || properties.has(field.target)) return null;
    properties.set(field.target, source.properties[field.source]);
    if (required.includes(field.source)) requiredTargets.push(field.target);
  }
  return {type: 'object', properties: Object.fromEntries(properties), required: requiredTargets, additionalProperties: false};
}
