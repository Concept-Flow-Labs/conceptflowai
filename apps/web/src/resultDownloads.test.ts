import { afterEach, describe, expect, it, vi } from "vitest";
import { blankWorkflow, diffGraph } from "./graph";
import { applyCanvasOperations, addNodeOperations } from "./graphCommands";
import { downloadRunResult, resultDownloadFormat } from "./resultDownloads";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("workflow result downloads", () => {
  it("uses JSON for existing workflows and persists PDF with a canvas save", () => {
    const draft = blankWorkflow("wf", "Workflow");
    const graph = applyCanvasOperations(
      draft,
      addNodeOperations(draft, "python.function", "code"),
    );
    expect(resultDownloadFormat(graph.ui)).toBe("json");
    const edited = applyCanvasOperations(graph, [
      { op: "set_layout", ui: { ...graph.ui, result_download_format: "pdf" } },
    ]);
    const saved = applyCanvasOperations(
      graph,
      diffGraph(graph, edited).operations,
    );
    expect(resultDownloadFormat(saved.ui)).toBe("pdf");
    expect(saved.outputs).toEqual(graph.outputs);
    expect(saved.nodes).toEqual(graph.nodes);
    expect(resultDownloadFormat({ result_download_format: "file" })).toBe(
      "file",
    );
    expect(resultDownloadFormat({ result_download_format: "unknown" })).toBe(
      "json",
    );
  });
  it("downloads the file with the server-supplied filename and releases its URL", async () => {
    vi.useFakeTimers();
    const response = new Response("contents", {
      headers: { "Content-Disposition": 'attachment; filename="result.txt"' },
    });
    const fetch = vi.fn().mockResolvedValue(response);
    vi.stubGlobal("fetch", fetch);
    const link = { href: "", download: "", click: vi.fn() };
    vi.stubGlobal("document", { createElement: () => link });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:test");
    const revoke = vi
      .spyOn(URL, "revokeObjectURL")
      .mockImplementation(() => {});
    await downloadRunResult("run", "file");
    expect(fetch).toHaveBeenCalledWith("/api/v1/runs/run/result/file", {
      credentials: "same-origin",
      cache: "no-store",
    });
    expect(link.download).toBe("result.txt");
    expect(link.click).toHaveBeenCalledOnce();
    vi.runAllTimers();
    expect(revoke).toHaveBeenCalledWith("blob:test");
  });
  it("reports invalid file data without downloading an error response", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          Response.json(
            { error: { code: "RESULT_FILE_INVALID" } },
            { status: 422 },
          ),
        ),
    );
    await expect(downloadRunResult("run", "file")).rejects.toMatchObject({
      code: "RESULT_FILE_INVALID",
    });
  });
});
