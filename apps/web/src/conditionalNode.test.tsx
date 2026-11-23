import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ConditionalNodeEditor } from "./ConditionalNodeEditor";
import {
  blankWorkflow,
  commonResultStep,
  connectionOperations,
  diffGraph,
  editorProjection,
} from "./graph";
import { addNodeOperations, applyCanvasOperations } from "./graphCommands";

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
      />,
    );
    expect(html).toContain("Workflow input");
    expect(html).toContain('value="/text"');
    expect(html).toContain('value="producer"');
    expect(html).toContain("Save condition");
  });
});
