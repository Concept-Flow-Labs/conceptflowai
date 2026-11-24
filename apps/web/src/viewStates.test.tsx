import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ApiError, type StepDetail } from "./api";
import { AttemptHistoryContent, MetricResults } from "./RunPage";

import { GraphStepList } from "./GraphBuilderPage";
import { retainCanvasMeasurements } from "./canvasMeasurements";
import { GraphFullscreenTools } from "./GraphFullscreenTools";
import { createNode } from "./graph";

describe("graph inspection", () => {
  it("retains measured nodes across renders and refreshes their sizes as content changes", () => {
    const nodes = new Set(["action", "connection"]);
    const initial = retainCanvasMeasurements(
      new Map(),
      [
        {
          id: "action",
          type: "dimensions",
          dimensions: { width: 340, height: 240 },
        },
        {
          id: "connection",
          type: "dimensions",
          dimensions: { width: 340, height: 180 },
        },
      ],
      nodes,
    );
    expect(retainCanvasMeasurements(initial, [], nodes)).toBe(initial);

    const updated = retainCanvasMeasurements(
      initial,
      [
        {
          id: "action",
          type: "dimensions",
          dimensions: { width: 340, height: 390 },
        },
        {
          id: "connection",
          type: "dimensions",
          dimensions: { width: 0, height: 0 },
        },
      ],
      nodes,
    );
    expect(updated.get("action")).toEqual({ width: 340, height: 390 });
    expect(updated.get("connection")).toBe(initial.get("connection"));
    expect(initial.get("action")?.height).toBe(240);

    const remaining = new Set(["action"]);
    expect(
      retainCanvasMeasurements(
        updated,
        [
          {
            id: "connection",
            type: "dimensions",
            dimensions: { width: 340, height: 200 },
          },
        ],
        remaining,
      ),
    ).toEqual(new Map([["action", updated.get("action")]]));
  });

  it.each([null, "palette", "steps", "settings", "draft"] as const)(
    "exposes the floating canvas controls and their expanded state for %s",
    (active) => {
      const html = renderToStaticMarkup(
        <GraphFullscreenTools active={active} onToggle={vi.fn()} />,
      );
      expect(html).toContain('role="group" aria-label="Canvas tools"');
      for (const tool of ["palette", "steps", "settings", "draft"]) {
        expect(html).toContain(
          `aria-controls="graph-panel-${tool}" aria-expanded="${active === tool}"`,
        );
      }
    },
  );

  it.each([true, false])(
    "shows actionable step controls when editing is %s",
    (canEdit) => {
      const props = {
        canEdit,
        entryId: "",
        selectedId: null,
        onSelect: vi.fn(),
      };
      const empty = renderToStaticMarkup(
        <GraphStepList {...props} nodes={[]} />,
      );
      expect(empty).toContain("No steps yet");
      expect(empty.includes("Add a step")).toBe(canEdit);
      const list = renderToStaticMarkup(
        <GraphStepList
          {...props}
          nodes={[createNode("python.function", "source")]}
        />,
      );
      expect(list).toContain(canEdit ? "Configure" : "Inspect");
    },
  );
});

describe("safe attempt details", () => {
  it("shows outcome, times and human-readable safe locations without private inputs or digests", () => {
    const detail: StepDetail = {
      id: "step",
      node_id: "custom_step",
      state: "FAILED",
      attempts: 1,
      output: null,
      error_code: "DECIMAL_VALUE_INVALID",
      error_details: { row: 4, column: 3 },
      history: [
        {
          attempt_number: 1,
          outcome: "FAILED",
          started_at: "2026-11-19T10:00:00Z",
          finished_at: "2026-11-19T10:00:01Z",
          input_digest: "private-input-digest",
          error_code: "DECIMAL_VALUE_INVALID",
          error_details: { row: 4, column: 3 },
        },
      ],
    };
    const html = renderToStaticMarkup(<AttemptHistoryContent value={detail} />);
    expect(html).toContain("Attempt 1 · failed");
    expect(html).toContain("invalid decimal");
    expect(html).toContain("Table row 4, column 3");
    expect(html).toContain("Finished");
    expect(html).not.toContain("private-input-digest");
  });
});

describe("computed metrics request states", () => {
  it("renders a whole-file row with a zero nonempty count without inventing grouping columns", () => {
    const html = renderToStaticMarkup(
      <MetricResults
        metrics={[{ records: 0, revenue_total: "9007199254740993.10" }]}
        error={null}
        pending={false}
        onRetry={vi.fn()}
      />,
    );
    expect(html).toContain("<td>0</td>");
    expect(html).toContain("9007199254740993.10");
    expect(html).toContain("1 result row");
    expect(html).not.toContain("grouped");
    expect(html).not.toContain("region");
  });
  it("shows a failed fetch as an accessible error with an explicit retry", () => {
    const html = renderToStaticMarkup(
      <MetricResults
        metrics={[]}
        error={new ApiError(503, "DEPENDENCY_UNAVAILABLE")}
        pending={false}
        onRetry={vi.fn()}
      />,
    );
    expect(html).toContain('role="alert"');
    expect(html).toContain("temporarily unavailable");
    expect(html).toContain("Try again");
    expect(html).not.toContain("no result rows");
  });

  it("distinguishes loading from empty data and preserves exact decimal strings", () => {
    const loading = renderToStaticMarkup(
      <MetricResults metrics={[]} error={null} pending onRetry={vi.fn()} />,
    );
    expect(loading).toContain('role="status"');
    expect(loading).toContain("Loading calculated totals");
    const complete = renderToStaticMarkup(
      <MetricResults
        metrics={[{ region: "West", revenue_total: "9007199254740993.10" }]}
        error={null}
        pending={false}
        onRetry={vi.fn()}
      />,
    );
    expect(complete).toContain("9007199254740993.10");
    expect(complete).not.toContain("Loading calculated totals");
  });
});
