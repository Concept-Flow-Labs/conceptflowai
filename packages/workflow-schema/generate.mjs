import {readFile, mkdir, writeFile} from 'node:fs/promises';

const schema = JSON.parse(await readFile(new URL('./workflow.schema.json', import.meta.url), 'utf8'));
const header = '// Generated from workflow.schema.json. Run pnpm generate:contracts.\n';

// This emitter supports exactly the small interchange schema dialect in this
// package. Unsupported keywords fail generation rather than degrading to any.
const allowed = new Set(['$schema', '$id', '$defs', '$ref', 'title', 'description', 'type', 'properties', 'required', 'additionalProperties', 'items', 'oneOf', 'enum', 'const', 'pattern', 'minLength', 'maxLength', 'minimum', 'maximum', 'minItems', 'maxItems', 'minProperties', 'maxProperties', 'propertyNames', 'uniqueItems', 'dependentRequired', 'if', 'else']);
function typeOf(node) {
  for (const key of Object.keys(node)) {
    if (!allowed.has(key)) throw new Error(`Unsupported schema keyword: ${key}`);
  }
  if (node.$ref) return `Definitions[${JSON.stringify(node.$ref.split('/').at(-1))}]`;
  if ('const' in node) return JSON.stringify(node.const);
  if (node.enum) return node.enum.map(value => JSON.stringify(value)).join(' | ');
  if (node.oneOf) return node.oneOf.map(typeOf).join(' | ');
  switch (node.type) {
    case 'string': return 'string';
    case 'integer':
    case 'number': return 'number';
    case 'boolean': return 'boolean';
    case 'null': return 'null';
    case 'array': return `Array<${typeOf(node.items)}>`;
    case 'object': {
      const fields = Object.entries(node.properties ?? {}).map(([name, value]) => `${JSON.stringify(name)}${node.required?.includes(name) ? '' : '?'}: ${typeOf(value)}`);
      if (typeof node.additionalProperties === 'object') fields.push(`[key: string]: ${typeOf(node.additionalProperties)}`);
      else if (node.additionalProperties !== false) fields.push('[key: string]: unknown');
      const base = `{ ${fields.join('; ')} }`;
      const dependencies = Object.entries(node.dependentRequired ?? {}).map(([trigger, names]) => {
        if (!Object.hasOwn(node.properties ?? {}, trigger) || names.some(name => !Object.hasOwn(node.properties ?? {}, name))) {
          throw new Error('Dependent fields must be declared object properties.');
        }
        const present = [...new Set([trigger, ...names])].map(name => `${JSON.stringify(name)}: ${typeOf(node.properties[name])}`);
        return `({ ${JSON.stringify(trigger)}?: never } | { ${present.join('; ')} })`;
      });
      return [base, ...dependencies].join(' & ');
    }
    case undefined: return 'unknown';
    default: throw new Error(`Unsupported schema type: ${node.type}`);
  }
}
const definitions = Object.entries(schema.$defs).map(([name, value]) => `${JSON.stringify(name)}: ${typeOf(value)};`).join('\n  ');
const declarations = `${header}interface Definitions {\n  ${definitions}\n}\nexport type WorkflowDefinition = ${typeOf(schema)};\nexport interface ContractValidation {valid: boolean; issues: ReadonlyArray<{code: string; path: string; message: string}>}\nexport declare function validateWorkflow(document: unknown): ContractValidation;\nexport declare function isSchemaAssignable(source: unknown, target: unknown): boolean;\n`;
const outputs = {
  'workflow.d.ts': declarations,
  'compatibility.d.ts': `${header}export declare function isSchemaAssignable(source: unknown, target: unknown): boolean;\nexport declare function fieldMappingSchema(config: unknown): unknown;\n`,
};
const check = process.argv.includes('--check');
if (!check) await mkdir(new URL('./generated/', import.meta.url), {recursive: true});
for (const [name, content] of Object.entries(outputs)) {
  const target = new URL(`./generated/${name}`, import.meta.url);
  if (check) {
    const previous = await readFile(target, 'utf8').catch(() => '');
    if (previous !== content) throw new Error(`Generated contract drift: ${name}. Run pnpm generate:contracts.`);
  } else await writeFile(target, content);
}
