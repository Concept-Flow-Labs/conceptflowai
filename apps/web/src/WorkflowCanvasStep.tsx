import type { ReactNode } from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type { GraphNodeData } from "./graph";

export type WorkflowCanvasNode = Node<
  GraphNodeData & { icon: string; controls?: ReactNode; onRemove?: () => void },
  "workflowStep"
>;

function WorkflowCanvasStep({
  data,
  isConnectable,
}: NodeProps<WorkflowCanvasNode>) {
  return (
    <div className="graph-step">
      <button
        type="button"
        className="graph-step-remove nodrag nopan"
        aria-label={`Remove ${data.label}`}
        title={`Remove ${data.label}`}
        disabled={!data.onRemove}
        onKeyDown={(event) => event.stopPropagation()}
        onClick={(event) => {
          event.stopPropagation();
          data.onRemove?.();
        }}
      >
        ×
      </button>
      <span className="graph-step-type">{data.icon}</span>
      <strong>{data.label}</strong>
      {data.issues.length > 0 && (
        <span className="graph-step-warning">
          {data.issues.length} to review
        </span>
      )}
      <div className="graph-step-ports">
        <div>
          {data.inputs.map((port) => (
            <div className="graph-port" key={port.id}>
              <Handle
                type="target"
                id={port.id}
                position={Position.Left}
                isConnectable={isConnectable}
                style={{ top: "50%" }}
              />
              <span>
                {port.name.replaceAll("_", " ")}
                {port.schema ? ` · ${String(port.schema.type)}` : ""}
              </span>
            </div>
          ))}
        </div>
        <div>
          {data.outputs.map((port) => (
            <div className="graph-port" key={port.id}>
              <span>
                {port.name.replaceAll("_", " ")}
                {port.schema ? ` · ${String(port.schema.type)}` : ""}
              </span>
              <Handle
                type="source"
                id={port.id}
                position={Position.Right}
                isConnectable={isConnectable}
                style={{ top: "50%" }}
              />
            </div>
          ))}
        </div>
      </div>
      {data.controls}
    </div>
  );
}
export const canvasNodeTypes = { workflowStep: WorkflowCanvasStep };
