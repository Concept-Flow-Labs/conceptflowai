/** The common bounded JSON forms dialect; no coercion or remote references. */
export type JsonSchema = Record<string, unknown>;
export interface FunctionIssue {
  code: string;
  path: string;
  message: string;
  line?: number;
  column?: number;
}
export interface FunctionCheck {
  valid: boolean;
  issues: FunctionIssue[];
  issue_count: number;
  output?: unknown;
  execution_hash?: string | null;
}
export const emptyObjectSchema: JsonSchema = {
  type: "object",
  properties: {},
  required: [],
  additionalProperties: false,
};
export const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const types = [
  "object",
  "array",
  "string",
  "number",
  "integer",
  "boolean",
  "null",
];
const keys = new Set([
  "type",
  "properties",
  "required",
  "additionalProperties",
  "items",
  "enum",
  "const",
  "minItems",
  "maxItems",
  "uniqueItems",
  "minLength",
  "maxLength",
  "minimum",
  "maximum",
  "title",
  "description",
]);
const escape = (value: string) =>
  value.replaceAll("~", "~0").replaceAll("/", "~1");
function boundedJson(
  value: unknown,
  depth = 0,
  parents = new Set<object>(),
): boolean {
  if (depth > 32) return false;
  if (value === null || typeof value === "boolean") return true;
  if (typeof value === "string")
    return Array.from(value).every(
      (character) =>
        character.codePointAt(0) !== 0 &&
        !(
          character.length === 1 &&
          character.charCodeAt(0) >= 0xd800 &&
          character.charCodeAt(0) <= 0xdfff
        ),
    );
  if (typeof value === "number")
    return (
      Number.isFinite(value) &&
      (!Number.isInteger(value) || Number.isSafeInteger(value))
    );
  if (
    typeof value !== "object" ||
    parents.has(value) ||
    (!Array.isArray(value) &&
      Object.getPrototypeOf(value) !== Object.prototype &&
      Object.getPrototypeOf(value) !== null)
  )
    return false;
  parents.add(value);
  const valid = Object.values(value).every((child) =>
    boundedJson(child, depth + 1, parents),
  );
  parents.delete(value);
  return valid;
}
export function schemaValid(value: unknown, depth = 0): value is JsonSchema {
  if (
    depth === 0 &&
    (!boundedJson(value) ||
      new TextEncoder().encode(JSON.stringify(value)).length > 1_048_576)
  )
    return false;
  if (
    depth > 32 ||
    !isObject(value) ||
    !types.includes(String(value.type)) ||
    Object.keys(value).some((key) => !keys.has(key))
  )
    return false;
  const specific: Record<string, string[]> = {
    object: ["properties", "required", "additionalProperties"],
    array: ["items", "minItems", "maxItems", "uniqueItems"],
    string: ["minLength", "maxLength"],
    number: ["minimum", "maximum"],
    integer: ["minimum", "maximum"],
    boolean: [],
    null: [],
  };
  const allowed = new Set([
    "type",
    "enum",
    "const",
    "title",
    "description",
    ...specific[String(value.type)],
  ]);
  if (Object.keys(value).some((key) => !allowed.has(key))) return false;
  if (
    ["title", "description"].some(
      (key) => key in value && typeof value[key] !== "string",
    )
  )
    return false;
  for (const key of ["minItems", "maxItems", "minLength", "maxLength"])
    if (
      key in value &&
      (typeof value[key] !== "number" ||
        !Number.isSafeInteger(value[key]) ||
        value[key] < 0)
    )
      return false;
  for (const key of ["minimum", "maximum"])
    if (
      key in value &&
      (typeof value[key] !== "number" || !Number.isFinite(value[key]))
    )
      return false;
  if ("uniqueItems" in value && typeof value.uniqueItems !== "boolean")
    return false;
  if ("enum" in value && (!Array.isArray(value.enum) || !value.enum.length))
    return false;
  if (value.type === "object") {
    if (
      value.additionalProperties !== false ||
      ("properties" in value && !isObject(value.properties))
    )
      return false;
    const properties = (value.properties ?? {}) as Record<string, unknown>;
    if (
      "required" in value &&
      (!Array.isArray(value.required) ||
        value.required.some(
          (key) => typeof key !== "string" || !Object.hasOwn(properties, key),
        ) ||
        new Set(value.required).size !== value.required.length)
    )
      return false;
    return Object.values(properties).every((child) =>
      schemaValid(child, depth + 1),
    );
  }
  return value.type !== "array" || schemaValid(value.items, depth + 1);
}
function same(a: unknown, b: unknown): boolean {
  if (isObject(a) && isObject(b))
    return (
      Object.keys(a).length === Object.keys(b).length &&
      Object.keys(a).every(
        (key) => Object.hasOwn(b, key) && same(a[key], b[key]),
      )
    );
  if (Array.isArray(a) && Array.isArray(b))
    return a.length === b.length && a.every((item, i) => same(item, b[i]));
  return a === b;
}
function jsonFingerprint(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(jsonFingerprint).join(",")}]`;
  if (isObject(value))
    return `{${Object.keys(value)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${jsonFingerprint(value[key])}`)
      .join(",")}}`;
  return JSON.stringify(value);
}
export function valueIssues(
  schema: JsonSchema,
  value: unknown,
  path = "/inputs",
  depth = 0,
): FunctionIssue[] {
  const issue = (message: string): FunctionIssue[] => [
    { code: "INPUT_SCHEMA_INVALID", path, message },
  ];
  if (
    depth > 32 ||
    (depth === 0 && (!schemaValid(schema) || !boundedJson(value)))
  )
    return issue(
      "Use the declared type and bounded JSON values. Integers must be safely representable; use strings for larger exact values.",
    );
  const type = schema.type;
  const valid =
    type === "object"
      ? isObject(value)
      : type === "array"
        ? Array.isArray(value)
        : type === "null"
          ? value === null
          : type === "integer"
            ? typeof value === "number" && Number.isSafeInteger(value)
            : type === "number"
              ? typeof value === "number" && Number.isFinite(value)
              : typeof value === type;
  if (!valid)
    return issue(`Enter a ${String(type)} value without automatic conversion.`);
  if ("const" in schema && !same(value, schema.const))
    return issue("Use the declared constant value.");
  if (
    Array.isArray(schema.enum) &&
    !schema.enum.some((item) => same(value, item))
  )
    return issue("Choose one of the declared values.");
  if (
    typeof value === "number" &&
    ((typeof schema.minimum === "number" && value < schema.minimum) ||
      (typeof schema.maximum === "number" && value > schema.maximum))
  )
    return issue("The number is outside its declared bounds.");
  if (
    typeof value === "string" &&
    ((typeof schema.minLength === "number" &&
      Array.from(value).length < schema.minLength) ||
      (typeof schema.maxLength === "number" &&
        Array.from(value).length > schema.maxLength))
  )
    return issue("The text length is outside its declared bounds.");
  if (isObject(value)) {
    const properties = (schema.properties ?? {}) as Record<string, JsonSchema>;
    return [
      ...(Array.isArray(schema.required) ? schema.required : [])
        .filter((key) => !Object.hasOwn(value, String(key)))
        .map((key) => ({
          code: "INPUT_SCHEMA_INVALID",
          path: `${path}/${escape(String(key))}`,
          message: "This field is required.",
        })),
      ...Object.entries(value).flatMap(([key, child]) =>
        Object.hasOwn(properties, key)
          ? valueIssues(
              properties[key],
              child,
              `${path}/${escape(key)}`,
              depth + 1,
            )
          : [
              {
                code: "INPUT_SCHEMA_INVALID",
                path: `${path}/${escape(key)}`,
                message: "This field is not declared.",
              },
            ],
      ),
    ];
  }
  if (Array.isArray(value)) {
    if (
      (typeof schema.minItems === "number" && value.length < schema.minItems) ||
      (typeof schema.maxItems === "number" && value.length > schema.maxItems)
    )
      return issue("The array length is outside its declared bounds.");
    if (
      schema.uniqueItems === true &&
      new Set(value.map(jsonFingerprint)).size !== value.length
    )
      return issue("Use distinct array items.");
    return value.flatMap((child, index) =>
      valueIssues(
        schema.items as JsonSchema,
        child,
        `${path}/${index}`,
        depth + 1,
      ),
    );
  }
  return [];
}
/** A conservative proof matching the server's closed, explicit forms dialect. */
function numericBounds(
  schema: JsonSchema,
): [number | undefined, number | undefined] {
  const low = typeof schema.minimum === "number" ? schema.minimum : undefined,
    high = typeof schema.maximum === "number" ? schema.maximum : undefined;
  return schema.type === "integer"
    ? [
        low === undefined ? undefined : Math.ceil(low),
        high === undefined ? undefined : Math.floor(high),
      ]
    : [low, high];
}
function lengthBounds(
  schema: JsonSchema,
  suffix: string,
): [number, number | undefined] {
  return [
    typeof schema[`min${suffix}`] === "number"
      ? (schema[`min${suffix}`] as number)
      : 0,
    typeof schema[`max${suffix}`] === "number"
      ? (schema[`max${suffix}`] as number)
      : undefined,
  ];
}
function boundsContained(
  a: [number | undefined, number | undefined],
  b: [number | undefined, number | undefined],
): boolean {
  return (
    (b[0] === undefined || (a[0] !== undefined && a[0] >= b[0])) &&
    (b[1] === undefined || (a[1] !== undefined && a[1] <= b[1]))
  );
}
function finiteValues(schema: JsonSchema): unknown[] | null {
  if ("const" in schema) return [schema.const];
  if (Array.isArray(schema.enum)) return schema.enum;
  if (schema.type === "boolean") return [false, true];
  if (schema.type === "null") return [null];
  if (schema.type === "number" || schema.type === "integer") {
    const [low, high] = numericBounds(schema);
    if (low !== undefined && low === high) return [low];
  }
  if (schema.type === "string" && schema.maxLength === 0) return [""];
  if (schema.type === "array" && schema.maxItems === 0) return [[]];
  if (
    schema.type === "object" &&
    schema.additionalProperties === false &&
    (!isObject(schema.properties) || !Object.keys(schema.properties).length)
  )
    return [{}];
  return null;
}
export function schemasCompatible(source: unknown, target: unknown): boolean {
  if (!schemaValid(source) || !schemaValid(target)) return false;
  const samples = finiteValues(source);
  if (samples) {
    // Values selected from source.enum need no repeated membership scan. The
    // target enum is indexed once; large bounded enums remain linear work.
    const sourceConstraints = { ...source },
      targetConstraints = { ...target };
    if (!("const" in source)) delete sourceConstraints.enum;
    const admittedTargets = Array.isArray(target.enum)
      ? new Set(target.enum.map(jsonFingerprint))
      : null;
    delete targetConstraints.enum;
    return samples
      .filter(
        (value) =>
          valueIssues(sourceConstraints, value, "/value", 1).length === 0,
      )
      .every(
        (value) =>
          (!admittedTargets || admittedTargets.has(jsonFingerprint(value))) &&
          valueIssues(targetConstraints, value, "/value", 1).length === 0,
      );
  }
  const bounds =
    source.type === "number" || source.type === "integer"
      ? numericBounds(source)
      : source.type === "string"
        ? lengthBounds(source, "Length")
        : source.type === "array"
          ? lengthBounds(source, "Items")
          : null;
  if (
    bounds &&
    bounds[0] !== undefined &&
    bounds[1] !== undefined &&
    bounds[0] > bounds[1]
  )
    return true;
  if ("const" in target || "enum" in target) return false;
  if (
    source.type !== target.type &&
    !(source.type === "integer" && target.type === "number")
  )
    return false;
  if (source.type === "number" || source.type === "integer")
    return boundsContained(numericBounds(source), numericBounds(target));
  if (source.type === "string")
    return boundsContained(
      lengthBounds(source, "Length"),
      lengthBounds(target, "Length"),
    );
  if (source.type === "array")
    return (
      boundsContained(
        lengthBounds(source, "Items"),
        lengthBounds(target, "Items"),
      ) &&
      (target.uniqueItems !== true ||
        source.uniqueItems === true ||
        (typeof source.maxItems === "number" && source.maxItems <= 1)) &&
      schemasCompatible(source.items, target.items)
    );
  if (source.type === "object") {
    const a = (source.properties ?? {}) as Record<string, JsonSchema>,
      b = (target.properties ?? {}) as Record<string, JsonSchema>;
    return (
      (Array.isArray(target.required) ? target.required : []).every(
        (key) =>
          Array.isArray(source.required) && source.required.includes(key),
      ) &&
      Object.keys(a).every(
        (key) => Object.hasOwn(b, key) && schemasCompatible(a[key], b[key]),
      )
    );
  }
  return false;
}
export function schemaAtPointer(
  schema: unknown,
  pointer: string,
): JsonSchema | null {
  if (!schemaValid(schema) || !/^(?:\/(?:[^~/]|~[01])*)*$/.test(pointer))
    return null;
  let current = schema;
  for (const part of pointer.split("/").slice(1)) {
    const key = part.replaceAll("~1", "/").replaceAll("~0", "~");
    if (
      current.type !== "object" ||
      !isObject(current.properties) ||
      !Array.isArray(current.required) ||
      !current.required.includes(key) ||
      !schemaValid(current.properties[key])
    )
      return null;
    current = current.properties[key];
  }
  return current;
}
export function parseJson(text: string): unknown {
  if (new TextEncoder().encode(text).length > 262144)
    throw new Error("Keep JSON inputs within 256 KiB.");
  let value: unknown;
  try {
    value = JSON.parse(text) as unknown;
  } catch {
    throw new Error("Enter valid JSON without comments or trailing commas.");
  }
  if (!boundedJson(value))
    throw new Error(
      "Use finite, bounded JSON without unsafe integers, NUL text or more than 32 nested levels. Exact large numbers can use a declared string field.",
    );
  return value;
}
const jsonNodeTypes = [
  "python.function",
  "connector.operation",
  "ai.analyze",
  "data.map_fields",
] as const;
export const jsonNode = (type: string): boolean =>
  jsonNodeTypes.some((kind) => kind === type);
export const conditionalNodeType = "logic.if";
export const matchNodeType = "logic.match";
export const mergeNodeType = "logic.merge";
export const joinNodeType = "logic.join";
export const fieldMappingNodeType = "data.map_fields";
export const branchNode = (type: string) =>
  type === conditionalNodeType || type === matchNodeType;
export const controlNode = (type: string) =>
  branchNode(type) || type === mergeNodeType || type === joinNodeType;
export const jsonWorkflowNode = (type: string) =>
  jsonNode(type) || controlNode(type);
export const valueNode = (type: string) =>
  jsonNode(type) || type === mergeNodeType || type === joinNodeType;

export function functionWorkflow(
  definition: { nodes: { type: string }[] } | undefined,
): boolean {
  return (
    !!definition?.nodes.length &&
    definition.nodes.every((node) => jsonWorkflowNode(node.type))
  );
}
