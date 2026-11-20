import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import fixture from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { ApiError, reportEditorReady, reportInputReadiness } from "./api";
import { createCompletionScope } from "./queryPolicy";
import {
  copyWorkflowName,
  importIdentity,
  importNameValid,
  importWorkflowDraft,
  inspectWorkflowPackage,
  MAX_WORKFLOW_PACKAGE_BYTES,
  previewWorkflowImport,
  readWorkflowPackage,
  workflowExportText,
  type ImportPreview,
} from "./portability";
import { ImportReview } from "./WorkflowPortability";

const preview: ImportPreview = {
  document_hash: "a".repeat(64),
  name: "Sales report",
  description: "Exact totals",
  node_count: 4,
  required_inputs: ["sales_file"],
  warnings: ["Layout will be rebuilt."],
  issues: [],
  ready_for_report_editor: true,
};
const raw = '{"definition":{"large":9007199254740993,"same":1,"same":2}}';
const file = (text: string) => ({
  name: "workflow.json",
  size: new TextEncoder().encode(text).length,
  arrayBuffer: () => new Blob([text]).arrayBuffer(),
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("raw package input and export", () => {
  it("preserves raw numbers, duplicate keys, whitespace and BOM for server verification", async () => {
    const exact = `\ufeff  ${raw}\n`;
    expect(await readWorkflowPackage(file(exact))).toBe(exact);
  });
  it.each([
    ["workflow.txt", 10],
    ["workflow.json", 0],
    ["workflow.JSON", MAX_WORKFLOW_PACKAGE_BYTES + 1],
  ])("rejects %s/%s before reading file bytes", async (name, size) => {
    const arrayBuffer = vi.fn();
    await expect(
      readWorkflowPackage({ name, size, arrayBuffer }),
    ).rejects.toThrow();
    expect(arrayBuffer).not.toHaveBeenCalled();
  });
  it("rejects invalid UTF-8 and a body larger than its advertised file metadata", async () => {
    await expect(
      readWorkflowPackage({
        name: "file.json",
        size: 1,
        arrayBuffer: async () => new Uint8Array([0xff]).buffer,
      }),
    ).rejects.toThrow("UTF-8");
    await expect(
      readWorkflowPackage({
        name: "file.json",
        size: 1,
        arrayBuffer: async () =>
          new ArrayBuffer(MAX_WORKFLOW_PACKAGE_BYTES + 1),
      }),
    ).rejects.toThrow("1 MiB");
  });
  it("captures an export as bounded raw text using only same-origin cookie authentication", async () => {
    const response = new Response(raw);
    const parse = vi.spyOn(response, "json");
    const fetcher = vi.fn().mockResolvedValue(response);
    vi.stubGlobal("fetch", fetcher);
    expect(await workflowExportText("saved/id")).toBe(raw);
    expect(parse).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/workflows/saved%2Fid/export",
      {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      },
    );
  });
  it("cancels oversized duplicate captures while retaining larger general export downloads", async () => {
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({ cancel });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(body, {
          headers: {
            "Content-Length": String(MAX_WORKFLOW_PACKAGE_BYTES + 1),
          },
        }),
      ),
    );
    await expect(workflowExportText("source")).rejects.toThrow("1 MiB");
    expect(cancel).toHaveBeenCalled();
    const larger = " ".repeat(MAX_WORKFLOW_PACKAGE_BYTES + 1);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(larger)));
    expect(await workflowExportText("source", "download")).toBe(larger);
  });
  it("bounds an unannounced response and decodes split UTF-8 without rewriting JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response(new Uint8Array(MAX_WORKFLOW_PACKAGE_BYTES + 1)),
        ),
    );
    await expect(workflowExportText("source")).rejects.toThrow("1 MiB");
    const bytes = new TextEncoder().encode(' {"name":"💡"} ');
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
        controller.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(stream)));
    expect(await workflowExportText("source")).toBe(' {"name":"💡"} ');
  });
  it("does not surface network or backend private diagnostic messages", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("private connection credential")),
    );
    await expect(workflowExportText("source")).rejects.toMatchObject({
      code: "DEPENDENCY_UNAVAILABLE",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            error: {
              code: "WORKFLOW_NOT_FOUND",
              message: "private credential",
            },
          }),
          { status: 404 },
        ),
      ),
    );
    await expect(workflowExportText("source")).rejects.toMatchObject({
      code: "WORKFLOW_NOT_FOUND",
    });
    expect(new ApiError(422, "IMPORT_HASH_INVALID").message).not.toContain(
      "trusted",
    );
  });
});

describe("captured review, tenant scope and retry identity", () => {
  it("discards a late file read before sending its private text after a scope change", async () => {
    const scope = createCompletionScope();
    let finish: (value: string) => void = () => undefined;
    const reading = new Promise<string>((resolve) => {
      finish = resolve;
    });
    const previewer = vi.fn().mockResolvedValue(preview);
    const captured = vi.fn();
    const pending = inspectWorkflowPackage(
      () => reading,
      previewer,
      scope.capture(),
      captured,
    );
    scope.invalidate();
    finish(raw);
    expect(await pending).toBeNull();
    expect(captured).not.toHaveBeenCalled();
    expect(previewer).not.toHaveBeenCalled();
  });
  it("discards a late preview and preserves the original captured export across creation retries", async () => {
    const scope = createCompletionScope();
    let finish: (value: ImportPreview) => void = () => undefined;
    const reviewing = new Promise<ImportPreview>((resolve) => {
      finish = resolve;
    });
    const pending = inspectWorkflowPackage(
      async () => raw,
      () => reviewing,
      scope.capture(),
    );
    await Promise.resolve();
    scope.invalidate();
    finish(preview);
    expect(await pending).toBeNull();
    const source = vi
      .fn()
      .mockResolvedValueOnce(raw)
      .mockResolvedValueOnce("changed saved draft");
    const captured = await inspectWorkflowPackage(
      source,
      async () => preview,
      () => true,
    );
    expect(captured?.raw).toBe(raw);
    expect(source).toHaveBeenCalledTimes(1);
    const payload = {
      package_json: captured!.raw,
      reviewed_hash: preview.document_hash,
      name: "Copy",
    };
    const intent = importIdentity(null, "workspace", "actor", payload);
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ error: { code: "DEPENDENCY_UNAVAILABLE" } }),
          { status: 503 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ workflow: { id: "copy" } }), {
          status: 201,
        }),
      );
    vi.stubGlobal("fetch", fetcher);
    await expect(
      importWorkflowDraft("workspace", "csrf", payload, intent.key),
    ).rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
    const retry = importIdentity(intent, "workspace", "actor", payload);
    await importWorkflowDraft("workspace", "csrf", payload, retry.key);
    expect(retry).toBe(intent);
    expect(source).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][1].body).toBe(fetcher.mock.calls[1][1].body);
    expect(
      new Headers(fetcher.mock.calls[0][1].headers).get("Idempotency-Key"),
    ).toBe(
      new Headers(fetcher.mock.calls[1][1].headers).get("Idempotency-Key"),
    );
  });
  it("does not reuse an import identity for another workspace, actor or reviewed package", () => {
    const payload = {
      package_json: raw,
      reviewed_hash: preview.document_hash,
      name: "Copy",
    };
    const intent = importIdentity(null, "one", "actor", payload);
    expect(importIdentity(intent, "two", "actor", payload).key).not.toBe(
      intent.key,
    );
    expect(importIdentity(intent, "one", "other", payload).key).not.toBe(
      intent.key,
    );
    expect(
      importIdentity(intent, "one", "actor", { ...payload, name: "Different" })
        .key,
    ).not.toBe(intent.key);
  });
  it("sends raw preview text and uses CSRF for the bounded same-origin endpoint", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify(preview)));
    vi.stubGlobal("fetch", fetcher);
    expect(await previewWorkflowImport("workspace", "csrf", raw)).toEqual(
      preview,
    );
    expect(fetcher.mock.calls[0][0]).toBe(
      "/api/v1/workspaces/workspace/workflow-import-preview",
    );
    expect(fetcher.mock.calls[0][1].body).toBe(
      JSON.stringify({ package_json: raw }),
    );
    expect(
      new Headers(fetcher.mock.calls[0][1].headers).get("X-CSRF-Token"),
    ).toBe("csrf");
  });
});

describe("setup and import review", () => {
  it("recognizes only standard single-file report inputs and exact immediate-predecessor bindings", () => {
    const standard = structuredClone(fixture) as unknown as WorkflowDefinition;
    expect(reportEditorReady(standard)).toBe(true);
    const missing = structuredClone(standard);
    missing.input_schema.properties = {};
    missing.input_schema.required = [];
    expect(reportEditorReady(missing)).toBe(false);
    const exactUuid = structuredClone(standard);
    exactUuid.input_schema.properties = {
      sales_file: { type: "string", minLength: 36, maxLength: 36 },
    };
    expect(reportEditorReady(exactUuid)).toBe(true);
    const extra = structuredClone(standard);
    extra.input_schema.properties = {
      ...(extra.input_schema.properties as object),
      unresolved_private: { type: "string" },
    };
    extra.input_schema.required = ["sales_file", "unresolved_private"];
    expect(reportEditorReady(extra)).toBe(false);
    expect(
      reportInputReadiness(
        {
          columns: ["region", "product", "revenue"],
          rows: [],
          row_count: 1,
          truncated: false,
        },
        extra,
      ).ready,
    ).toBe(false);
    const boundLiteral = structuredClone(standard);
    boundLiteral.nodes[0].inputs.artifact_id = {
      source: "literal",
      value: "private-file",
    };
    expect(reportEditorReady(boundLiteral)).toBe(false);
    const wrongVersion = structuredClone(standard);
    wrongVersion.nodes[1].type_version = "9.0.0";
    expect(reportEditorReady(wrongVersion)).toBe(false);
    const wrongOutput = structuredClone(standard);
    wrongOutput.outputs.report = {
      source: "node",
      node_id: "pdf",
      pointer: "/artifact_id",
    };
    expect(reportEditorReady(wrongOutput)).toBe(false);
    const failureEdge = structuredClone(standard);
    failureEdge.edges[0].port = "failure";
    expect(reportEditorReady(failureEdge)).toBe(false);
    const duplicateId = structuredClone(standard);
    duplicateId.nodes[1].id = duplicateId.nodes[0].id;
    expect(reportEditorReady(duplicateId)).toBe(false);
  });
  it.each([
    { minLength: 1000 },
    { minLength: -1 },
    { minLength: 0.5 },
    { minLength: "1" },
    { maxLength: 35 },
    { maxLength: 36.5 },
    { maxLength: null },
    { pattern: "^private-value$" },
    { format: "uuid" },
    { $ref: "https://example.invalid/schema" },
    { anyOf: [{ type: "string" }] },
    { enum: ["00000000-0000-0000-0000-000000000000"] },
    { const: "00000000-0000-0000-0000-000000000000" },
  ])(
    "blocks a source schema the current upload flow cannot satisfy: %j",
    (constraint) => {
      const value = structuredClone(fixture) as unknown as WorkflowDefinition;
      value.input_schema.properties = {
        sales_file: { type: "string", ...constraint },
      };
      expect(reportEditorReady(value)).toBe(false);
    },
  );
  it("blocks unsupported root constraints before offering the single-file runner", () => {
    const value = structuredClone(fixture) as unknown as WorkflowDefinition;
    value.input_schema.const = { sales_file: "private-value" };
    expect(reportEditorReady(value)).toBe(false);
    delete value.input_schema.const;
    value.input_schema.description = 42;
    expect(reportEditorReady(value)).toBe(false);
  });
  it("shows escaped package review, setup issues and explicit draft-only intent", () => {
    const html = renderToStaticMarkup(
      <ImportReview
        preview={{
          ...preview,
          name: "<script>private()</script>",
          ready_for_report_editor: false,
          required_inputs: ["unresolved_value"],
          issues: [
            {
              code: "NODE_CONFIG_INVALID",
              path: "/nodes/1",
              message: "Review the step settings.",
            },
          ],
        }}
        sourceLabel="Saved server draft"
        name="Copy"
        disabled={false}
        pending={false}
        retry={false}
        onName={vi.fn()}
        onImport={vi.fn()}
      />,
    );
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("Review this draft in the canvas");
    expect(html).toContain("unresolved_value");
    expect(html).toContain("not imported");
    expect(html).toContain("Import as draft");
    expect(html).not.toContain("publish automatically");
  });
  it("requires a bounded nonblank name after preview; copy names stay within the server limit", () => {
    expect(importNameValid(" ")).toBe(false);
    expect(importNameValid("x".repeat(201))).toBe(false);
    expect(Array.from(copyWorkflowName("💡".repeat(200))).length).toBe(200);
    const html = renderToStaticMarkup(
      <ImportReview
        preview={preview}
        sourceLabel="file.json"
        name=" "
        disabled={false}
        pending={false}
        retry={false}
        onName={vi.fn()}
        onImport={vi.fn()}
      />,
    );
    expect(html).toContain('type="button" disabled=""');
    expect(html).toContain("unpublished draft");
    expect(html).not.toContain('type="checkbox"');
  });
});
