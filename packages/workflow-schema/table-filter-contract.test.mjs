import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Ajv2020 from "ajv/dist/2020.js";

// This design contract is intentionally independent of the installed catalog.
const schema = JSON.parse(
  await readFile(
    new URL(
      "../../docs/contracts/table-filter-v1.schema.json",
      import.meta.url,
    ),
    "utf8",
  ),
);
const corpus = JSON.parse(
  await readFile(
    new URL("../../docs/contracts/table-filter-v1.cases.json", import.meta.url),
    "utf8",
  ),
);
const ajv = new Ajv2020({ allErrors: true, strict: true, ownProperties: true });
const validate = ajv.compile(schema);
const portValidators = {
  input: ajv.compile(schema.$defs.input),
  output: ajv.compile(schema.$defs.output),
};

test("the standalone table.filter configuration schema is valid JSON Schema 2020-12", () => {
  assert.equal(schema.$schema, "https://json-schema.org/draft/2020-12/schema");
  assert.equal(ajv.validateSchema(schema), true, JSON.stringify(ajv.errors));
});

test("the shared table.filter corpus has unique cases and explicit expected verdicts", () => {
  assert.deepEqual(Object.keys(corpus).sort(), ["cases", "format", "ports"]);
  assert.equal(corpus.format, "conceptflowai-table-filter-config-cases-v1");
  assert.ok(Array.isArray(corpus.cases) && corpus.cases.length > 0);
  const ids = new Set();
  for (const item of corpus.cases) {
    assert.deepEqual(Object.keys(item).sort(), ["config", "id", "valid"]);
    assert.equal(typeof item.id, "string");
    assert.ok(item.id.length > 0);
    assert.equal(typeof item.valid, "boolean", item.id);
    assert.equal(ids.has(item.id), false, `Duplicate case: ${item.id}`);
    ids.add(item.id);
  }
  assert.ok(corpus.cases.some((item) => item.valid));
  assert.ok(corpus.cases.some((item) => !item.valid));
});

test("shared table.filter port cases identify closed input and output objects", () => {
  assert.ok(Array.isArray(corpus.ports) && corpus.ports.length > 0);
  const ids = new Set();
  for (const item of corpus.ports) {
    assert.deepEqual(Object.keys(item).sort(), [
      "id",
      "port",
      "valid",
      "value",
    ]);
    assert.equal(typeof item.id, "string");
    assert.ok(item.id.length > 0);
    assert.equal(typeof item.valid, "boolean", item.id);
    assert.ok(Object.hasOwn(portValidators, item.port), item.id);
    assert.equal(ids.has(item.id), false, `Duplicate port case: ${item.id}`);
    ids.add(item.id);
  }
  for (const port of ["input", "output"]) {
    assert.ok(corpus.ports.some((item) => item.port === port && item.valid));
    assert.ok(corpus.ports.some((item) => item.port === port && !item.valid));
  }
});

for (const { id, valid, config } of corpus.cases) {
  test(`shared table.filter configuration contract: ${id}`, () => {
    assert.equal(validate(config), valid, JSON.stringify(validate.errors));
  });
}

for (const { id, port, valid, value } of corpus.ports) {
  test(`shared table.filter ${port} port contract: ${id}`, () => {
    assert.ok(Object.hasOwn(portValidators, port));
    const validatePort = portValidators[port];
    assert.equal(
      validatePort(value),
      valid,
      JSON.stringify(validatePort.errors),
    );
  });
}

test("shared cases cover Unicode code-point limits rather than UTF-16 units", () => {
  const leaves = corpus.cases.flatMap((item) =>
    Array.isArray(item.config?.predicates)
      ? item.config.predicates.map((predicate) => ({
          valid: item.valid,
          predicate,
        }))
      : [],
  );
  function covered(field, length, valid) {
    return leaves.some((item) => {
      const value = item.predicate?.[field];
      return (
        item.valid === valid &&
        typeof value === "string" &&
        Array.from(value).length === length &&
        value.length > length
      );
    });
  }
  assert.ok(
    covered("column", 200, true),
    "Missing accepted 200-code-point astral column",
  );
  assert.ok(
    covered("column", 201, false),
    "Missing rejected 201-code-point astral column",
  );
  assert.ok(
    covered("value", 10000, true),
    "Missing accepted 10,000-code-point astral text",
  );
  assert.ok(
    covered("value", 10001, false),
    "Missing rejected 10,001-code-point astral text",
  );
});

test("shared cases retain prototype-like column names as ordinary string values", () => {
  for (const name of ["__proto__", "constructor"]) {
    assert.ok(
      corpus.cases.some(
        (item) =>
          item.valid &&
          item.config.predicates.some((predicate) => predicate.column === name),
      ),
      `Missing accepted column name: ${name}`,
    );
  }
});
