import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ConditionalNodeEditor } from "./ConditionalNodeEditor";
import { MergeNodeEditor } from "./MergeNodeEditor";
import { MultiConditionsEditor } from "./MultiConditionsEditor";
import {
  blankWorkflow,
  commonResultStep,
  connectionOperations,
  diffGraph,
  editorProjection,
} from "./graph";
import {
  addNodeOperations,
  applyCanvasOperations,
  disconnectEdgeOperations,
  mergeConfigurationOperations,
} from "./graphCommands";

describe("Conditional Node", () => {
  it("adds a condition to a chain and connects two distinct routes", () => {
    const empty = blankWorkflow("wf_test", "Conditional workflow");
    const chain = applyCanvasOperations(
      empty,
      addNodeOperations(empty, "python.function", "first"),
    );
    let draft = applyCanvasOperations(
      chain,
      addNodeOperations(chain, "logic.if", "gate"),
    );
    for (const id of ["matched", "unmatched"])
      draft = applyCanvasOperations(
        draft,
        addNodeOperations(draft, "python.function", id),
      );
    expect(draft.edges).toEqual([
      { from: "first", port: "success", to: "gate" },
    ]);
    for (const [port, id] of [
      ["true", "matched"],
      ["false", "unmatched"],
    ])
      draft = applyCanvasOperations(
        draft,
        connectionOperations(draft, "gate", id, port),
      );
    expect(
      editorProjection(draft).edges.map((edge) => edge.sourceHandle),
    ).toEqual(["value", "true", "false"]);
    expect(
      draft.nodes.find((step) => step.id === "matched")?.inputs.value,
    ).toEqual({
      source: "node",
      node_id: "first",
      pointer: "/value",
    });
    expect(commonResultStep(draft, "gate")).toBe(true);
    expect(commonResultStep(draft, "matched")).toBe(false);
    expect(() =>
      connectionOperations(draft, "gate", "first", "true"),
    ).toThrow();
    expect(
      applyCanvasOperations(chain, diffGraph(chain, draft).operations),
    ).toEqual(draft);
  });

  it("shows fields from workflow input and a previously connected JSON step", () => {
    const blank = blankWorkflow("wf_test", "Conditional workflow");
    let draft = applyCanvasOperations(
      blank,
      addNodeOperations(blank, "ai.analyze", "producer"),
    );
    draft = applyCanvasOperations(
      draft,
      addNodeOperations(draft, "logic.if", "gate"),
    );
    const gate = draft.nodes.find((step) => step.id === "gate")!;
    const html = renderToStaticMarkup(
      <ConditionalNodeEditor
        node={gate}
        definition={draft}
        disabled={false}
        onSave={() => {}}
        onDirty={() => {}}
      />,
    );
    expect(html).toContain("Workflow input");
    expect(html).toContain('value="/text"');
    expect(html).toContain('value="producer"');
    expect(html).not.toContain("Save condition");
  });

  it("leaves the branch choice open when more than one can use the merge", () => {
    let draft = blankWorkflow("wf_merge", "Merge");
    for (const [type, id] of [
      ["logic.if", "condition"],
      ["logic.match", "cases"],
      ["logic.merge", "merge"],
    ] as const)
      draft = applyCanvasOperations(draft, addNodeOperations(draft, type, id));
    expect(
      draft.nodes.find((step) => step.id === "merge")?.config.branch_node_id,
    ).toBeUndefined();
  });

  it("pairs a merge with each case and the default route, then binds a continuation", () => {
    let draft = blankWorkflow("wf_merge", "Merge");
    for (const [type, id] of [
      ["python.function", "first"],
      ["logic.match", "cases"],
      ["python.function", "matched"],
      ["python.function", "other"],
      ["logic.merge", "merge"],
      ["python.function", "finish"],
    ] as const)
      draft = applyCanvasOperations(draft, addNodeOperations(draft, type, id));
    draft = applyCanvasOperations(draft, [
      {
        op: "update_node_config",
        node_id: "cases",
        changes: {
          selector: { source: "input", pointer: "/text" },
          cases: [
            { port: "case_high", value: "high_priority" },
            { port: "case_low", value: "low" },
          ],
        },
      },
    ]);
    expect(
      draft.nodes.find((step) => step.id === "merge")?.config.branch_node_id,
    ).toBe("cases");
    expect(
      draft.nodes.find((step) => step.id === "cases")?.config.merge_node_id,
    ).toBe("merge");
    draft = applyCanvasOperations(
      draft,
      mergeConfigurationOperations(draft, "merge", "cases", draft.input_schema),
    );
    const base = draft;
    for (const [from, to, port] of [
      ["cases", "matched", "case_high"],
      ["cases", "other", "case_low"],
      ["matched", "merge"],
      ["other", "merge"],
      ["cases", "merge", "default"],
      ["merge", "finish"],
    ])
      draft = applyCanvasOperations(
        draft,
        connectionOperations(draft, from, to, port),
      );
    const merge = draft.nodes.find((step) => step.id === "merge")!;
    expect(merge.inputs).toEqual({
      case_high_value: {
        source: "node",
        node_id: "matched",
        pointer: "/value",
      },
      case_low_value: { source: "node", node_id: "other", pointer: "/value" },
      default_value: { source: "node", node_id: "first", pointer: "/value" },
    });
    expect(
      draft.nodes.find((step) => step.id === "finish")?.inputs.value,
    ).toMatchObject({ source: "node", node_id: "merge" });
    expect(
      editorProjection(draft).edges.find((edge) => edge.port === "case_high")
        ?.label,
    ).toBe('"high_priority"');
    expect(commonResultStep(draft, "finish")).toBe(true);
    expect(commonResultStep(draft, "other")).toBe(false);
    expect(
      applyCanvasOperations(base, diffGraph(base, draft).operations),
    ).toEqual(draft);

    const removed = applyCanvasOperations(
      draft,
      disconnectEdgeOperations(draft, {
        from: "other",
        to: "merge",
        port: "success",
      }),
    );
    expect(
      removed.nodes.find((step) => step.id === "merge")?.inputs.case_low_value,
    ).toBeUndefined();
    expect(diffGraph(draft, removed).operations).toContainEqual({
      op: "remove_binding",
      node_id: "merge",
      input_name: "case_low_value",
    });

    const cases = draft.nodes.find((step) => step.id === "cases")!;
    expect(
      renderToStaticMarkup(
        <MultiConditionsEditor
          node={cases}
          definition={draft}
          disabled={false}
          onSave={() => {}}
          onDirty={() => {}}
        />,
      ),
    ).not.toContain("Save cases");
    expect(
      renderToStaticMarkup(
        <MergeNodeEditor
          node={merge}
          definition={draft}
          disabled={false}
          onSave={() => {}}
          onDirty={() => {}}
        />,
      ),
    ).toContain("Branch to merge");
  });
});
