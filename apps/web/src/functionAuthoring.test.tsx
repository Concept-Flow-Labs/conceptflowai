import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { createHash } from "node:crypto";
import compatibilityCases from "../../../packages/workflow-schema/fixtures/schema-compatibility.v1.cases.json";
import {
  blankWorkflow,
  connectionOperations,
  graphIssues,
  nodePorts,
} from "./graph";
import {
  addNodeOperations,
  applyCanvasOperations,
  removeNodeOperations,
} from "./graphCommands";
import {
  emptyObjectSchema,
  parseJson,
  schemaAtPointer,
  schemaValid,
  schemasCompatible,
  valueIssues,
  type JsonSchema,
} from "./functionSchemas";
import {
  functionPreflightCurrent,
  functionPreflightKey,
  functionGenerationCommand,
  functionHistoryPollingInterval,
  reviewedSourceHash,
} from "./functionRuns";
import {
  JsonInputForm,
  SchemaEditor,
  ValidationIssues,
} from "./FunctionFields";

const object = (
  properties: Record<string, JsonSchema>,
  required = Object.keys(properties),
) => ({ type: "object", properties, required, additionalProperties: false });
describe("Python function contracts and typed values", () => {
  it.each(
    compatibilityCases.filter(
      (item) => schemaValid(item.source) && schemaValid(item.target),
    ),
  )("matches shared server/package compatibility: $name", (item) =>
    expect(schemasCompatible(item.source, item.target)).toBe(item.assignable),
  );
  it.each([
    [{ type: "integer", minimum: 0.1 }, { type: "number", minimum: 1 }, true],
    [{ type: "string" }, { type: "string", minLength: 0 }, true],
    [{ type: "boolean" }, { type: "boolean", enum: [false, true] }, true],
    [
      { type: "array", items: { type: "integer" }, maxItems: 1 },
      { type: "array", items: { type: "number" }, uniqueItems: true },
      true,
    ],
    [{ type: "string", maxLength: 0 }, { type: "string", enum: [""] }, true],
    [
      { type: "integer", enum: ["ignored", 1] },
      { type: "integer", minimum: 0 },
      true,
    ],
    [{ type: "integer", minimum: 0.1, maximum: 0.9 }, { type: "string" }, true],
    [{ type: "string", minimum: 0 }, { type: "string" }, false],
  ])(
    "matches server finite-value and effective-bound proofs %j -> %j",
    (a, b, valid) => expect(schemasCompatible(a, b)).toBe(valid),
  );
  it.each(["string", "integer", "number", "boolean", "null"])(
    "accepts explicit %s root schemas",
    (type) => expect(schemaValid({ type })).toBe(true),
  );
  it.each([
    {},
    { type: ["string", "null"] },
    { type: "object" },
    { type: "array" },
    { type: "string", $ref: "https://example.invalid/schema" },
    { type: "string", default: "hidden" },
    {
      type: "object",
      properties: { a: { type: "string" } },
      required: ["absent"],
      additionalProperties: false,
    },
    { type: "string", maxLength: -1 },
  ])("rejects unsupported schema %j", (schema) =>
    expect(schemaValid(schema)).toBe(false),
  );
  it("bounds depth, cycles and non-JSON numbers", () => {
    const cycle: Record<string, unknown> = {
      type: "object",
      additionalProperties: false,
    };
    cycle.properties = { self: cycle };
    expect(schemaValid(cycle)).toBe(false);
    expect(() => parseJson('{"n":9007199254740993}')).toThrow();
    expect(() => parseJson('{"n":1e999}')).toThrow();
    expect(() => parseJson('"\\u0000"')).toThrow();
    expect(parseJson('"🧪"')).toBe("🧪");
  });
  it("keeps missing, null, false, zero and empty text distinct", () => {
    const schema = object({
      text: { type: "string" },
      zero: { type: "integer" },
      flag: { type: "boolean" },
      nil: { type: "null" },
    });
    expect(
      valueIssues(schema, { text: "", zero: 0, flag: false, nil: null }),
    ).toEqual([]);
    expect(valueIssues(schema, {})).toHaveLength(4);
    expect(
      valueIssues(schema, {
        text: null,
        zero: "0",
        flag: "false",
        nil: "null",
      }),
    ).toHaveLength(4);
  });
  it("validates nested bounds, exact enums and array uniqueness", () => {
    const schema = {
      type: "array",
      items: { type: "string", minLength: 2 },
      maxItems: 2,
      uniqueItems: true,
    };
    expect(valueIssues(schema, ["aa", "bb"])).toEqual([]);
    expect(valueIssues(schema, ["aa", "aa"])).not.toEqual([]);
    expect(valueIssues({ type: "integer", enum: [0, 1] }, "0")).not.toEqual([]);
    expect(
      valueIssues(object({ "a/b~c": { type: "integer" } }), {
        "a/b~c": "private",
      })[0].path,
    ).toBe("/inputs/a~1b~0c");
  });
  it("never echoes private invalid values", () =>
    expect(
      JSON.stringify(
        valueIssues(object({ secret: { type: "integer" } }), {
          secret: "private-marker",
        }),
      ),
    ).not.toContain("private-marker"));
  it("handles large bounded enums and unique arrays without pairwise scans", () => {
    const values = Array.from({ length: 10000 }, (_, index) => index);
    expect(
      schemasCompatible(
        { type: "integer", enum: values },
        { type: "number", enum: values },
      ),
    ).toBe(true);
    expect(
      valueIssues(
        { type: "array", items: { type: "integer" }, uniqueItems: true },
        values,
      ),
    ).toEqual([]);
    expect(
      valueIssues(
        {
          type: "array",
          items: object({ a: { type: "integer" }, b: { type: "integer" } }),
          uniqueItems: true,
        },
        [
          { a: 1, b: 2 },
          { b: 2, a: 1 },
        ],
      ),
    ).toHaveLength(1);
  });
  it("treats prototype-like keys as owned JSON fields", () => {
    const schema = JSON.parse(
      '{"type":"object","properties":{"__proto__":{"type":"string"}},"required":["__proto__"],"additionalProperties":false}',
    );
    expect(valueIssues(schema, JSON.parse('{"__proto__":"safe"}'))).toEqual([]);
    expect(
      valueIssues(emptyObjectSchema, JSON.parse('{"constructor":"private"}')),
    ).toHaveLength(1);
  });
  it("requires guaranteed selected fields and strict JSON pointers", () => {
    expect(
      schemaAtPointer(object({ "a/b": { type: "number" } }), "/a~1b"),
    ).toEqual({ type: "number" });
    expect(
      schemaAtPointer(
        object({ optional: { type: "string" } }, []),
        "/optional",
      ),
    ).toBeNull();
    expect(schemaAtPointer(emptyObjectSchema, "/bad~2escape")).toBeNull();
  });
  it.each([
    [{ type: "integer" }, { type: "number" }, true],
    [{ type: "number" }, { type: "integer" }, false],
    [{ type: "string" }, { type: "string", minLength: 1 }, false],
    [{ type: "string", minLength: 2 }, { type: "string", minLength: 1 }, true],
    [
      { type: "number", minimum: 0, maximum: 10 },
      { type: "number", minimum: 0, maximum: 20 },
      true,
    ],
    [{ type: "integer", enum: [1, 2] }, { type: "number", minimum: 0 }, true],
    [
      { type: "array", items: { type: "string" } },
      { type: "array", items: { type: "number" } },
      false,
    ],
    [
      object({ a: { type: "integer" } }),
      object({ a: { type: "number" } }),
      true,
    ],
    [
      object({ a: { type: "integer" }, extra: { type: "string" } }),
      object({ a: { type: "number" } }),
      false,
    ],
  ])("proves bounded schema compatibility %j -> %j", (a, b, valid) =>
    expect(schemasCompatible(a, b)).toBe(valid),
  );
});
describe("function canvas commands", () => {
  it("preserves explicitly authored manual input schemas when adding the first function", () => {
    const before = blankWorkflow("functions", "Function");
    before.input_schema = object({ amount: { type: "number" } });
    const after = applyCanvasOperations(
      before,
      addNodeOperations(before, "python.function", "first"),
    );
    expect(after.input_schema).toEqual(before.input_schema);
    expect(after.nodes[0].config.input_schema).toEqual(before.input_schema);
  });
  it.each(["first", "middle", "last"])(
    "repairs a compatible chain after removing its %s function",
    (id) => {
      let value = blankWorkflow("functions", "Function");
      for (const name of ["first", "middle", "last"])
        value = applyCanvasOperations(
          value,
          addNodeOperations(value, "python.function", name),
        );
      const after = applyCanvasOperations(
        value,
        removeNodeOperations(value, id),
      );
      expect(after.nodes).toHaveLength(2);
      expect(after.edges).toHaveLength(1);
      if (id === "first") {
        expect(after.entry_node_id).toBe("middle");
        expect(after.nodes[0].inputs.value).toEqual({
          source: "input",
          pointer: "",
        });
      }
      if (id === "middle")
        expect(after.nodes[1].inputs.value).toEqual({
          source: "node",
          node_id: "first",
          pointer: "/value",
        });
      if (id === "last")
        expect(after.outputs.result).toMatchObject({ node_id: "middle" });
      expect(value.nodes).toHaveLength(3);
    },
  );
  it("creates a separate typed entry and result without mutating the empty draft", () => {
    const before = blankWorkflow("functions", "Function");
    const after = applyCanvasOperations(
      before,
      addNodeOperations(before, "python.function", "first"),
    );
    expect(before.nodes).toEqual([]);
    expect(after.input_schema).toEqual(emptyObjectSchema);
    expect(after.entry_node_id).toBe("first");
    expect(after.nodes[0].inputs.value).toEqual({
      source: "input",
      pointer: "",
    });
    expect(after.outputs.result).toEqual({
      source: "node",
      node_id: "first",
      pointer: "/value",
    });
    expect(after.policy.max_attempts).toBe(1);
    expect(nodePorts(after.nodes[0]).outputs[0]).toMatchObject({
      id: "value",
      kind: "json",
      schema: emptyObjectSchema,
    });
    expect(graphIssues(after).map((issue) => issue.code)).toContain(
      "PYTHON_SOURCE_UNAPPROVED",
    );
  });
  it("appends a function with bound schema and result while preserving IDs", () => {
    const before = blankWorkflow("functions", "Function");
    const first = applyCanvasOperations(
      before,
      addNodeOperations(before, "python.function", "first"),
    );
    first.nodes[0].config.output_schema = { type: "string" };
    const after = applyCanvasOperations(
      first,
      addNodeOperations(first, "python.function", "second"),
    );
    expect(after.nodes.map((node) => node.id)).toEqual(["first", "second"]);
    expect(after.nodes[1].config.input_schema).toEqual({ type: "string" });
    expect(after.nodes[1].inputs.value).toEqual({
      source: "node",
      node_id: "first",
      pointer: "/value",
    });
    expect(after.edges).toEqual([
      { from: "first", to: "second", port: "success" },
    ]);
    expect(after.outputs.result).toMatchObject({ node_id: "second" });
  });
  it("rejects mixing report nodes or incompatible function ports", () => {
    const before = blankWorkflow("functions", "Function");
    const first = applyCanvasOperations(
      before,
      addNodeOperations(before, "python.function", "first"),
    );
    expect(() => addNodeOperations(first, "file.read_csv", "csv")).toThrow();
    const second = applyCanvasOperations(
      first,
      addNodeOperations(first, "python.function", "second"),
    );
    second.edges = [];
    second.nodes[1].config.input_schema = { type: "number" };
    expect(() => connectionOperations(second, "first", "second")).toThrow();
  });
});
describe("exact source approval and preflight", () => {
  it.each(["QUEUED", "RUNNING", "CANCEL_REQUESTED", "WAITING"])(
    "polls recent history while a %s run remains active",
    (state) => expect(functionHistoryPollingInterval([{ state }])).toBe(2000),
  );
  it.each([
    undefined,
    [],
    [
      { state: "SUCCEEDED" },
      { state: "FAILED" },
      { state: "CANCELLED" },
      { state: "EXPIRED" },
    ],
  ])("does not poll empty or settled history %j", (runs) =>
    expect(functionHistoryPollingInterval(runs)).toBe(false),
  );
  it("refreshes a cached queued run through success, then stops history polling", () => {
    const cached = [{ state: "QUEUED" }, { state: "SUCCEEDED" }];
    expect(functionHistoryPollingInterval(cached)).toBe(2000);
    const refreshed = cached.map((run) => ({ ...run, state: "SUCCEEDED" }));
    expect(functionHistoryPollingInterval(refreshed)).toBe(false);
    expect(cached[0].state).toBe("QUEUED");
  });
  it("sends only a saved-node generation command, without source, samples or surrounding graph", () => {
    const context = {
      workflowId: "workflow",
      nodeId: "function",
      draftToken: "exact-token",
      provider: "configured",
      model: "configured-model",
      prompt: "Add the two declared numbers",
      allowExternalProcessing: true,
      source: "private-source",
      sample: { private: "sample" },
      definition: { private: "graph" },
    };
    expect(functionGenerationCommand(context)).toEqual({
      purpose: "python_function",
      node_id: "function",
      workflow_id: "workflow",
      draft_edit_token: "exact-token",
      provider: "configured",
      model: "configured-model",
      prompt: "Add the two declared numbers",
      allow_external_processing: true,
    });
    expect(JSON.stringify(functionGenerationCommand(context))).not.toContain(
      "private",
    );
  });
  it("hashes the exact UTF-8 source without normalization", async () => {
    const source = 'def main(inputs):\n    return "🧪&<"\n';
    expect(
      await reviewedSourceHash(
        source,
        () => source,
        async (text) => createHash("sha256").update(text, "utf8").digest("hex"),
      ),
    ).toBe(createHash("sha256").update(source).digest("hex"));
  });
  it("rejects a source approval completing after an edit", async () => {
    let source = "old";
    const hash = reviewedSourceHash(
      source,
      () => source,
      async () => {
        source = "new";
        return "a".repeat(64);
      },
    );
    expect(await hash).toBeNull();
  });
  it("blocks every changed input, revision, hash or saved draft token", () => {
    const key = functionPreflightKey("workflow", 1, "hash", "token", { n: 0 });
    const check = {
      key,
      result: {
        valid: true,
        issues: [],
        issue_count: 0,
        execution_hash: "hash",
      },
    };
    expect(functionPreflightCurrent(check, key, "hash")).toBe(true);
    for (const changed of [
      functionPreflightKey("workflow", 1, "hash", "token", { n: 1 }),
      functionPreflightKey("workflow", 2, "hash", "token", { n: 0 }),
      functionPreflightKey("workflow", 1, "new", "token", { n: 0 }),
      functionPreflightKey("workflow", 1, "hash", "new", { n: 0 }),
    ])
      expect(functionPreflightCurrent(check, changed, "hash")).toBe(false);
    expect(
      functionPreflightCurrent(
        { ...check, result: { ...check.result, execution_hash: "other" } },
        key,
        "hash",
      ),
    ).toBe(false);
    expect(
      functionPreflightCurrent(
        { ...check, result: { ...check.result, issue_count: 1 } },
        key,
        "hash",
      ),
    ).toBe(false);
  });
});
describe("accessible function forms", () => {
  it("shows every validation issue, locations and explicit server truncation", () => {
    const issues = Array.from({ length: 30 }, (_, i) => ({
      code: "PYTHON_SOURCE_INVALID",
      path: `/nodes/${i}/config/source`,
      line: i + 1,
      column: 2,
      message: `Issue ${i}`,
    }));
    const html = renderToStaticMarkup(
      <ValidationIssues issues={issues} count={35} />,
    );
    expect(html).toContain("Issue 29");
    expect(html).toContain("line 30, column 2");
    expect(html).toContain("30 of 35 issues");
  });
  it("renders schema-bound controls and escapes untrusted labels", () => {
    const html = renderToStaticMarkup(
      <JsonInputForm
        schema={object({
          name: { type: "string", title: "<script>alert(1)</script>" },
          enabled: { type: "boolean" },
          count: { type: "integer" },
          values: { type: "array", items: { type: "string" } },
        })}
        value={{}}
        onChange={() => {}}
      />,
    );
    expect(html).toContain('type="number"');
    expect(html).toContain("Choose true or false");
    expect(html).toContain("JSON array");
    expect(html).not.toContain("<script>");
  });
  it("groups a schema field's required checkbox and remove action", () => {
    const html = renderToStaticMarkup(
      <SchemaEditor
        id="schema"
        label="Input schema"
        text={JSON.stringify(object({ name: { type: "string" } }))}
        onChange={() => {}}
      />,
    );
    expect(html).toMatch(
      /<div class="button-row"><label class="checkbox-label"><input[^>]*type="checkbox"[^>]*\/>Required name<\/label><button[^>]*>Remove name<\/button><\/div>/,
    );
  });
  it("explains unsupported schemas without installing executable expressions", () => {
    const html = renderToStaticMarkup(
      <SchemaEditor
        id="schema"
        label="Input schema"
        text='{"$ref":"https://example.invalid"}'
        onChange={() => {}}
      />,
    );
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain("Remote references");
  });
});
