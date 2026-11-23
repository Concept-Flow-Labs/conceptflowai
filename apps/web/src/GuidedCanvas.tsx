import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type Connection,
  type Dimensions,
  type Edge,
  type OnNodesChange,
  type ReactFlowInstance,
  type XYPosition,
} from "@xyflow/react";
import "@xyflow/react/style.css";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { retainCanvasMeasurements } from "./canvasMeasurements";
import { editorProjection } from "./graph";
import { canvasNodeTypes, type WorkflowCanvasNode } from "./WorkflowCanvasStep";

export const workflowNodeDragType = "application/conceptflow-node";

export function GuidedCanvas({
  definition,
  selectedId,
  disabled,
  fullscreen,
  onSelect,
  onMove,
  onRemove,
  onConnect,
  acceptConnection,
  onDisconnect,
  onDropNode,
}: {
  definition: WorkflowDefinition;
  selectedId: string | null;
  disabled: boolean;
  fullscreen: boolean;
  onSelect: (id: string | null) => void;
  onMove: (positions: Record<string, XYPosition>) => void;
  onRemove: (id: string) => void;
  onConnect: (link: Connection) => void;
  acceptConnection: (link: Edge | Connection) => boolean;
  onDisconnect: (id: string) => void;
  onDropNode: (type: string, position: XYPosition) => void;
}) {
  const projection = useMemo(() => editorProjection(definition), [definition]);
  const [flow, setFlow] = useState<ReactFlowInstance<
    WorkflowCanvasNode,
    Edge
  > | null>(null);
  const [selectedEdge, selectEdge] = useState<string | null>(null);
  const [measurements, setMeasurements] = useState<
    ReadonlyMap<string, Dimensions>
  >(() => new Map());
  const fitSignature = useRef("");
  const signature = projection.nodes.map(({ id }) => id).join(",");
  const measured = projection.nodes.every(({ id }) => measurements.has(id));
  useEffect(() => {
    if (!flow || !measured || fitSignature.current === signature) return;
    fitSignature.current = signature;
    if (signature) void flow.fitView({ padding: 0.2, maxZoom: 1 });
  }, [flow, measured, signature]);
  const nodes: WorkflowCanvasNode[] = projection.nodes.map(
    ({ id, data, position }) => ({
      id,
      position,
      type: "workflowStep",
      data: {
        ...data,
        icon:
          data.type === "connector.operation"
            ? "API"
            : data.type === "ai.analyze"
              ? "AI"
              : "PY",
        onRemove: disabled ? undefined : () => onRemove(id),
      },
      ariaLabel: data.label,
      selected: id === selectedId,
      measured: measurements.get(id),
    }),
  );
  const edges: Edge[] = projection.edges.map((edge) => ({
    ...edge,
    selected: edge.id === selectedEdge,
    markerEnd: { type: MarkerType.ArrowClosed },
    ariaLabel: `Connection from ${nodes.find((node) => node.id === edge.source)?.data.label ?? edge.source} to ${nodes.find((node) => node.id === edge.target)?.data.label ?? edge.target}`,
  }));
  const onNodesChange: OnNodesChange<WorkflowCanvasNode> = (changes) => {
    const dimensions = changes.getByType("dimensions");
    if (dimensions.length)
      setMeasurements((previous) =>
        retainCanvasMeasurements(
          previous,
          dimensions,
          new Set(nodes.map(({ id }) => id)),
        ),
      );
    if (disabled) return;
    const positions: Record<string, XYPosition> = {};
    for (const change of changes) {
      if (change.type === "position" && change.position)
        positions[change.id] = change.position;
      if (change.type === "select" && change.selected) onSelect(change.id);
      if (change.type === "remove") onRemove(change.id);
    }
    if (Object.keys(positions).length) onMove(positions);
  };
  function drop(event: DragEvent) {
    event.preventDefault();
    if (!disabled && flow)
      onDropNode(
        event.dataTransfer.getData(workflowNodeDragType),
        flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }),
      );
  }
  return (
    <section
      className="graph-canvas guided-canvas"
      aria-label="Workflow canvas"
      onDrop={drop}
      onDragOver={(event) => {
        if (
          disabled ||
          !event.dataTransfer.types.includes(workflowNodeDragType)
        )
          return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }}
    >
      <ReactFlow<WorkflowCanvasNode, Edge>
        nodes={nodes}
        edges={edges}
        nodeTypes={canvasNodeTypes}
        onInit={setFlow}
        onNodesChange={onNodesChange}
        onEdgesChange={(changes) => {
          for (const change of changes) {
            if (change.type === "select" && change.selected)
              selectEdge(change.id);
            if (change.type === "remove" && !disabled) onDisconnect(change.id);
          }
        }}
        onNodeClick={(_, node) => onSelect(node.id)}
        onPaneClick={() => {
          selectEdge(null);
          onSelect(null);
        }}
        onConnect={onConnect}
        isValidConnection={acceptConnection}
        nodesDraggable={!disabled}
        nodesConnectable={!disabled}
        deleteKeyCode={disabled ? null : ["Backspace", "Delete"]}
        fitView
        fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
        minZoom={0.3}
        maxZoom={1.5}
        forceColorMode="light"
        ariaLabelConfig={{ "controls.ariaLabel": "Canvas controls" }}
      >
        <Background gap={20} size={1} />
        <Controls
          showInteractive={false}
          orientation={fullscreen ? "horizontal" : "vertical"}
        />
      </ReactFlow>
    </section>
  );
}
