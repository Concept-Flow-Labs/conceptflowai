import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type ReactNode,
} from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
  type OnEdgesChange,
  type OnNodesChange,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/style.css";
import {
  commandIdentity,
  mutate,
  parseValidation,
  request,
  type CommandIdentity,
  type Draft,
  type Revision,
  type Versioned,
} from "./api";
import { useWorkspace } from "./App";
import {
  workflowArchived,
  workflowPermissions,
  workflowLifecycleChanged,
  type WorkflowState,
} from "./workflowLifecycle";
import { ArchivedWorkflowNotice } from "./WorkflowLifecycleViews";
import {
  AUTHORABLE_NODE_TYPES,
  hasFileSteps,
  connectionOperations,
  diffGraph,
  editorProjection,
  orderedNodes,
  jsonNode,
  upgradeAggregate,
  type GraphNodeData,
  type GraphOperation,
  type InstalledNodeType,
  type WorkflowNode,
} from "./graph";
import { NodeConfigEditor } from "./NodeConfigEditor";
import { FunctionGeneration } from "./FunctionGeneration";
import type { PlanningApplied, PlanningJob } from "./planning";
import { PythonFunctionEditor } from "./PythonFunctionEditor";
import { resultDownloadFormat, resultDownloadLabels } from "./resultDownloads";
import { ConnectorNodeEditor } from "./ConnectorNodeEditor";
import { WorkflowInputEditor } from "./WorkflowInputEditor";
import { functionWorkflow, isObject } from "./functionSchemas";
import {
  addNodeOperations,
  applyCanvasOperations,
  filterInsertionAvailable,
  filterConfigOperations,
  removeNodeOperations,
} from "./graphCommands";
import { draftNeedsReload } from "./queryPolicy";
import { ErrorNotice, Loading, PageHeading, Status } from "./ui";
import { GraphFullscreenTools, type GraphTool } from "./GraphFullscreenTools";

type CanvasNode = Node<
  GraphNodeData & { generation?: ReactNode; onRemove?: () => void },
  "workflowStep"
>;
interface EditableDraft {
  base: WorkflowDefinition;
  value: WorkflowDefinition;
  token: string;
}
const palette: Record<
  InstalledNodeType,
  { name: string; detail: string; icon: string }
> = {
  "connector.operation": {
    name: "Connector operation",
    detail: "Typed provider reads and approved external actions",
    icon: "API",
  },
  "python.function": {
    name: "Python function",
    detail: "Describe, review and test typed JSON transformations",
    icon: "PY",
  },
  "file.read_xlsx": {
    name: "Read XLSX",
    detail: "Selected worksheet → typed table",
    icon: "XLSX",
  },
  "file.read_csv": {
    name: "Read CSV",
    detail: "CSV file → typed table",
    icon: "CSV",
  },
  "table.aggregate": {
    name: "Calculate metrics",
    detail: "Table → exact figures",
    icon: "Σ",
  },
  "table.filter": {
    name: "Filter rows",
    detail: "Text or exact decimal conditions",
    icon: "FILTER",
  },
  "report.render_pdf": {
    name: "Create PDF",
    detail: "Metrics → private report",
    icon: "PDF",
  },
  "artifact.output": {
    name: "Report result",
    detail: "Return a private artifact",
    icon: "↓",
  },
};
function editable(result: Versioned<Draft>): EditableDraft {
  const value = result.value.definition as WorkflowDefinition;
  return {
    base: value,
    value: structuredClone(value),
    token: result.etag ?? `"${result.value.draft_edit_token}"`,
  };
}
function StepNode({ data, isConnectable }: NodeProps<CanvasNode>) {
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
      <span className="graph-step-type">
        {palette[data.type as InstalledNodeType]?.icon ?? "STEP"}
      </span>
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
      {data.generation}
    </div>
  );
}
const nodeTypes = { workflowStep: StepNode };

export function GraphBuilderPage() {
  const { workflowId = "" } = useParams();
  return <GraphBuilder key={workflowId} workflowId={workflowId} />;
}

function GraphBuilder({ workflowId }: { workflowId: string }) {
  const { session, workspace, setWorkspace, capabilities } = useWorkspace();
  const client = useQueryClient();
  const [editing, setEditing] = useState<EditableDraft | null>(null);
  const editingRef = useRef<EditableDraft | null>(null);
  const replaceEditing = useCallback((value: EditableDraft) => {
    editingRef.current = value;
    setEditing(value);
  }, []);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [resetVersion, setResetVersion] = useState(0);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [localError, setLocalError] = useState<unknown>(null);
  const [sourceId, setSourceId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [panel, setPanel] = useState<"canvas" | "steps" | "settings">("canvas");
  const [fullscreen, setFullscreen] = useState(false);
  const [floatingTool, setFloatingTool] = useState<GraphTool | null>(null);
  const builderRef = useRef<HTMLDivElement>(null);
  const fullscreenButton = useRef<HTMLButtonElement>(null);
  const stepsVisible = fullscreen
    ? floatingTool === "steps"
    : panel === "steps";
  const [flow, setFlow] = useState<ReactFlowInstance<CanvasNode, Edge> | null>(
    null,
  );
  const leaveFullscreen = useCallback(() => {
    setFullscreen(false);
    fullscreenButton.current?.focus();
  }, []);
  useEffect(() => {
    if (!fullscreen) return;
    function syncFullscreen(event: Event) {
      if (
        event.target === builderRef.current &&
        document.fullscreenElement !== builderRef.current
      )
        leaveFullscreen();
    }
    function escapeFullscreen(event: KeyboardEvent) {
      if (event.key === "Escape" && !document.fullscreenElement) {
        event.preventDefault();
        leaveFullscreen();
      }
    }
    document.addEventListener("fullscreenchange", syncFullscreen);
    document.addEventListener("keydown", escapeFullscreen, true);
    return () => {
      document.removeEventListener("fullscreenchange", syncFullscreen);
      document.removeEventListener("keydown", escapeFullscreen, true);
    };
  }, [fullscreen, leaveFullscreen]);

  async function toggleFullscreen() {
    const builder = builderRef.current;
    if (!builder) return;
    if (fullscreen) {
      if (document.fullscreenElement === builder) {
        try {
          await document.exitFullscreen();
        } catch {
          if (document.fullscreenElement === builder) return;
        }
      }
      leaveFullscreen();
      return;
    }
    if (document.fullscreenEnabled && !document.fullscreenElement) {
      try {
        await builder.requestFullscreen();
      } catch {
        // Expand within the browser viewport when native fullscreen is denied.
      }
    }
    if (builder.isConnected) {
      setFloatingTool(null);
      setFullscreen(true);
      fullscreenButton.current?.focus({ preventScroll: true });
    }
  }

  function showPanel(view: "canvas" | "settings") {
    const nextTool = view === "canvas" ? null : view;
    if (
      fullscreen &&
      floatingTool &&
      floatingTool !== nextTool &&
      document
        .getElementById(`graph-panel-${floatingTool}`)
        ?.contains(document.activeElement)
    )
      document
        .getElementById(`graph-tool-${nextTool ?? floatingTool}`)
        ?.focus();
    setPanel(view);
    setFloatingTool(nextTool);
  }

  function toggleFloatingTool(tool: GraphTool) {
    const nextTool = floatingTool === tool ? null : tool;
    setFloatingTool(nextTool);
    if (nextTool) {
      requestAnimationFrame(() => {
        document
          .getElementById(`graph-panel-${nextTool}`)
          ?.focus({ preventScroll: true });
      });
    }
  }
  const publishIdentity = useRef<CommandIdentity | null>(null);
  const metadata = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    queryFn: () => request<Draft>(`/api/v1/workflows/${workflowId}/draft`),
  });
  const validation = useQuery({
    queryKey: ["validation", workflowId, draft.data?.value.draft_edit_token],
    enabled: !!draft.data,
    queryFn: async () =>
      parseValidation(
        (
          await mutate<unknown>(
            `/api/v1/workflows/${workflowId}/validate`,
            session.csrf_token,
          )
        ).value,
      ),
  });
  useEffect(() => {
    if (metadata.data) setWorkspace(metadata.data.workspace_id);
  }, [metadata.data, setWorkspace]);
  useEffect(() => {
    if (draft.data && !editing) replaceEditing(editable(draft.data));
  }, [draft.data, editing, replaceEditing]);
  const projection = useMemo(
    () =>
      editing
        ? editorProjection(editing.value)
        : { nodes: [], edges: [], issues: [] },
    [editing],
  );
  const pending = useMemo(() => {
    if (!editing)
      return {
        patch: { operations: [] } as ReturnType<typeof diffGraph>,
        error: null,
      };
    try {
      return { patch: diffGraph(editing.base, editing.value), error: null };
    } catch (error) {
      return { patch: null, error };
    }
  }, [editing]);
  const dirty = !!pending.patch?.operations.length || !!pending.error;
  const currentToken = draft.data
    ? (draft.data.etag ?? `"${draft.data.value.draft_edit_token}"`)
    : null;
  const conflict =
    !!editing && !!currentToken && currentToken !== editing.token;
  function refreshArchived(error: unknown) {
    if (workflowLifecycleChanged(error)) void metadata.refetch();
  }
  const save = useMutation({
    onError: refreshArchived,
    mutationFn: () => {
      if (!editing || !pending.patch?.operations.length)
        throw new Error("There are no graph changes to save.");
      return mutate<Draft>(
        `/api/v1/workflows/${workflowId}/draft`,
        session.csrf_token,
        pending.patch,
        { method: "PATCH", token: editing.token },
      );
    },
    onSuccess: async (result) => {
      client.setQueryData(["draft", workflowId], result);
      replaceEditing(editable(result));
      await Promise.all([
        client.invalidateQueries({ queryKey: ["workflow", workflowId] }),
        client.invalidateQueries({ queryKey: ["library"] }),
        client.invalidateQueries({ queryKey: ["workflow-picker"] }),
      ]);
    },
  });
  const publish = useMutation({
    onError: refreshArchived,
    mutationFn: async () => {
      if (!editing) throw new Error("Load the saved draft first.");
      publishIdentity.current = commandIdentity(
        publishIdentity.current,
        JSON.stringify([workflowId, editing.token]),
      );
      return mutate<Revision>(
        `/api/v1/workflows/${workflowId}/publish`,
        session.csrf_token,
        undefined,
        { token: editing.token, key: publishIdentity.current.key },
      );
    },
    onSuccess: async () => {
      const fresh = await draft.refetch();
      if (fresh.data) replaceEditing(editable(fresh.data));
      await Promise.all([
        metadata.refetch(),
        client.invalidateQueries({ queryKey: ["library"] }),
      ]);
    },
  });
  const applyGeneration = useMutation({
    onError: refreshArchived,
    mutationFn: (job: Versioned<PlanningJob>) =>
      mutate<PlanningApplied>(
        `/api/v1/planning/jobs/${job.value.id}/apply`,
        session.csrf_token,
        { result_hash: job.value.result_hash },
        { token: job.etag ?? `"${job.value.state_version}"` },
      ),
    onSuccess: async ({ value }) => {
      await client.cancelQueries({ queryKey: ["draft", workflowId] });
      const result = {
        value: value.draft,
        etag: `"${value.draft.draft_edit_token}"`,
      };
      client.setQueryData(["draft", workflowId], result);
      replaceEditing(editable(result));
      client.setQueryData(["python-generation", value.job.id], {
        value: value.job,
        etag: `"${value.job.state_version}"`,
      });
      void Promise.all([
        client.invalidateQueries({ queryKey: ["workflow", workflowId] }),
        client.invalidateQueries({ queryKey: ["library"] }),
      ]);
    },
  });
  const archived = workflowArchived(metadata.data);
  const { canEdit } = workflowPermissions(workspace.role, metadata.data);
  const staleCommand = draftNeedsReload(false, save.error, publish.error);
  const locked =
    !canEdit ||
    save.isPending ||
    publish.isPending ||
    applyGeneration.isPending ||
    conflict ||
    staleCommand;
  const graphLocked = locked || settingsDirty;
  const selected = editing?.value.nodes.find((node) => node.id === selectedId);
  const canvasNodes: CanvasNode[] = projection.nodes.map((node) => ({
    ...node,
    type: "workflowStep",
    data: {
      ...node.data,
      onRemove: graphLocked ? undefined : () => removeStep(node.id),
      generation: node.data.type === "python.function" && editing && (
        <details
          id={`ai-instructions-${node.id}`}
          className="graph-generation nodrag nopan nowheel"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <summary>AI instructions</summary>
          <FunctionGeneration
            node={editing.value.nodes.find((item) => item.id === node.id)!}
            workflowId={workflowId}
            draftToken={draft.data?.value.draft_edit_token ?? ""}
            saved={!dirty && !settingsDirty}
            saveDraft={
              dirty && pending.patch && !graphLocked
                ? async () => (await save.mutateAsync()).value.draft_edit_token
                : undefined
            }
            disabled={graphLocked}
            onApplyProposal={async (job) => {
              await applyGeneration.mutateAsync(job);
              setSelectedId(node.id);
              showPanel("settings");
            }}
          />
        </details>
      ),
    },
    selected: node.id === selectedId,
    ariaLabel: `${node.data.label}. ${node.data.issues.length} issues.`,
    draggable: !graphLocked,
    connectable: !graphLocked,
  }));
  const canvasEdges: Edge[] = projection.edges.map((edge) => ({
    ...edge,
    selected: edge.id === selectedEdge,
    markerEnd: { type: MarkerType.ArrowClosed },
    ariaLabel: `Connection from ${editing?.value.nodes.find((node) => node.id === edge.source)?.label ?? edge.source} to ${editing?.value.nodes.find((node) => node.id === edge.target)?.label ?? edge.target}`,
  }));

  function commit(operations: GraphOperation[]) {
    const current = editingRef.current;
    if (!current || locked) return;
    const value = applyCanvasOperations(current.value, operations);
    replaceEditing({ ...current, value });
    setLocalError(null);
  }
  function editMetadata(field: "name" | "description", text: string) {
    const current = editingRef.current;
    if (!current || locked) return;
    replaceEditing({ ...current, value: { ...current.value, [field]: text } });
  }
  function act(action: () => void) {
    try {
      action();
    } catch (error) {
      setLocalError(error);
    }
  }
  function select(id: string | null, showSettings = false) {
    if (settingsDirty && id !== selectedId) {
      setLocalError(
        new Error(
          "Apply or discard the current step settings before selecting another step.",
        ),
      );
      return;
    }
    setSelectedId(id);
    setSelectedEdge(null);
    if (id && showSettings) showPanel("settings");
  }
  function removeStep(id: string) {
    if (!editing || graphLocked) return;
    act(() => {
      commit(removeNodeOperations(editing.value, id));
      if (id === selectedId) setSelectedId(null);
      setSelectedEdge(null);
    });
  }
  function move(id: string, position: { x: number; y: number }) {
    if (!editing || graphLocked) return;
    const positions = Object.fromEntries(
      projection.nodes.map((node) => [
        node.id,
        node.id === id ? position : node.position,
      ]),
    );
    commit([{ op: "set_layout", ui: { ...editing.value.ui, positions } }]);
  }
  function available(type: InstalledNodeType) {
    if (type === "connector.operation") return true;
    return type === "python.function"
      ? capabilities.features.custom_python
      : capabilities.features.execution &&
          capabilities.executable_node_types.includes(type);
  }
  function add(type: InstalledNodeType, position?: { x: number; y: number }) {
    if (
      !editing ||
      graphLocked ||
      !available(type) ||
      (type === "table.filter" && !filterInsertionAvailable(editing.value)) ||
      editing.value.nodes.length >= capabilities.limits.graph_max_nodes
    )
      return;
    const id = `step_${crypto.randomUUID().replaceAll("-", "")}`;
    commit(addNodeOperations(editing.value, type, id, position));
    setSelectedId(id);
    setSelectedEdge(null);
    showPanel(type === "python.function" ? "canvas" : "settings");
  }
  function connect(connection: Connection) {
    if (!editing || graphLocked) return;
    commit(
      connectionOperations(
        editing.value,
        connection.source,
        connection.target,
        connection.sourceHandle,
        connection.targetHandle,
      ),
    );
  }
  function disconnect(id: string) {
    if (!editing || graphLocked) return;
    const edge = projection.edges.find((item) => item.id === id);
    if (edge)
      commit([
        {
          op: "disconnect_control",
          from_node_id: edge.source,
          port: "success",
          to_node_id: edge.target,
        },
      ]);
    setSelectedEdge(null);
  }
  const onNodesChange: OnNodesChange<CanvasNode> = (changes) => {
    if (!editing) return;
    const positions = Object.fromEntries(
      projection.nodes.map((node) => [node.id, node.position]),
    );
    const operations: GraphOperation[] = [];
    let positioned = false;
    for (const change of changes) {
      if (change.type === "select" && change.selected) select(change.id);
      if (graphLocked) continue;
      if (change.type === "remove") {
        operations.push(
          ...removeNodeOperations(
            applyCanvasOperations(editing.value, operations),
            change.id,
          ),
        );
        delete positions[change.id];
        if (change.id === selectedId) setSelectedId(null);
      }
      if (change.type === "position" && change.position) {
        positions[change.id] = change.position;
        positioned = true;
      }
    }
    if (positioned)
      operations.push({
        op: "set_layout",
        ui: { ...editing.value.ui, positions },
      });
    if (operations.length) act(() => commit(operations));
  };
  const onEdgesChange: OnEdgesChange = (changes) => {
    for (const change of changes) {
      if (change.type === "select" && change.selected)
        setSelectedEdge(change.id);
      if (change.type === "remove") act(() => disconnect(change.id));
    }
  };
  function drop(event: DragEvent) {
    event.preventDefault();
    const type = event.dataTransfer.getData("application/conceptflow-node");
    if (!AUTHORABLE_NODE_TYPES.includes(type as InstalledNodeType) || !flow)
      return;
    act(() =>
      add(
        type as InstalledNodeType,
        flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }),
      ),
    );
  }
  async function reload() {
    const fresh = await draft.refetch();
    if (fresh.data) {
      replaceEditing(editable(fresh.data));
      setSelectedId(null);
      setSettingsDirty(false);
      setLocalError(null);
      save.reset();
      publish.reset();
    }
  }
  if (metadata.error || draft.error)
    return (
      <ErrorNotice
        error={metadata.error || draft.error}
        onRetry={() => {
          void metadata.refetch();
          void draft.refetch();
        }}
      />
    );
  if (!editing || !metadata.data)
    return <Loading label="Opening workflow builder…" />;
  const resultBinding = editing.value.outputs.report;
  const resultId =
    resultBinding?.source === "node" ? resultBinding.node_id : "";
  const workflowDetails = (
    <details className="draft-details">
      <summary>Workflow details</summary>
      <div className="settings-row">
        <div>
          <label htmlFor="draft-name">Name</label>
          <input
            id="draft-name"
            value={editing.value.name}
            onChange={(event) => editMetadata("name", event.target.value)}
            maxLength={200}
            required
            aria-invalid={!editing.value.name.trim()}
            readOnly={locked}
          />
        </div>
        <div>
          <label htmlFor="draft-description">Description</label>
          <textarea
            id="draft-description"
            value={editing.value.description}
            onChange={(event) =>
              editMetadata("description", event.target.value)
            }
            maxLength={2000}
            rows={2}
            readOnly={locked}
          />
        </div>
      </div>
    </details>
  );
  return (
    <div
      ref={builderRef}
      className={`graph-builder${fullscreen ? " graph-builder-fullscreen" : ""}`}
    >
      <Link
        className="text-link breadcrumb"
        to={`/app/workflows/${workflowId}`}
      >
        Back to workflow and runs
      </Link>
      <PageHeading
        eyebrow="WORKFLOW BUILDER"
        title={metadata.data.name}
        action={
          <div className="heading-actions">
            <Status
              state={
                archived
                  ? "ARCHIVED"
                  : dirty || settingsDirty
                    ? "UNSAVED_CHANGES"
                    : "DRAFT_SAVED"
              }
            />
            <button
              className="button button-secondary"
              disabled={
                save.isPending ||
                publish.isPending ||
                applyGeneration.isPending ||
                (!dirty && !settingsDirty)
              }
              onClick={() => {
                if (!draft.data) return;
                replaceEditing(editable(draft.data));
                setSettingsDirty(false);
                setResetVersion((version) => version + 1);
                setSelectedId(null);
                setSelectedEdge(null);
                setLocalError(null);
                save.reset();
                publish.reset();
              }}
            >
              {fullscreen ? "Revert changes" : "Revert unsaved changes"}
            </button>
            <button
              className="button"
              disabled={locked || settingsDirty || !dirty || !pending.patch}
              onClick={() => save.mutate()}
            >
              {save.isPending ? "Saving…" : "Save draft"}
            </button>
            <button
              ref={fullscreenButton}
              type="button"
              className="button button-secondary graph-fullscreen-toggle"
              onClick={() => void toggleFullscreen()}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  d={
                    fullscreen
                      ? "M3 9h6V3m6 0v6h6m0 6h-6v6M9 21v-6H3"
                      : "M9 3H3v6m12-6h6v6m0 6v6h-6M3 15v6h6"
                  }
                />
              </svg>
              {fullscreen ? "Exit full screen" : "Full screen"}
            </button>
          </div>
        }
      >
        Add and connect steps. Save your draft and resolve validation issues
        before publishing.
      </PageHeading>
      {!fullscreen && workflowDetails}
      <div className="graph-draft-notices">
        {archived && <ArchivedWorkflowNotice />}
        <ErrorNotice
          error={localError || pending.error || save.error || publish.error}
        />
        {(conflict || staleCommand) && (
          <div className="notice notice-warning" role="alert">
            <div>
              <strong>This draft changed in another session.</strong>
              <p>Reloading replaces your unsaved graph and step settings.</p>
            </div>
            <button
              className="button button-secondary"
              onClick={() => void reload()}
            >
              Reload saved draft
            </button>
          </div>
        )}
      </div>
      {fullscreen && (
        <GraphFullscreenTools
          active={floatingTool}
          onToggle={toggleFloatingTool}
        />
      )}
      <section
        id="graph-panel-palette"
        className="graph-palette panel"
        aria-labelledby="palette-heading"
        hidden={fullscreen && floatingTool !== "palette"}
        tabIndex={fullscreen ? -1 : undefined}
      >
        <div className="graph-palette-heading">
          <h2 id="palette-heading">Available steps</h2>
          <p className="field-help">Select to add, or drag onto the canvas.</p>
          <details className="graph-guide">
            <summary>Editing tips</summary>
            <p>
              Select a step to edit its settings. You can save an incomplete
              draft and return to it later.
            </p>
            <p>
              Use the step list and connection controls for keyboard editing.
              Publication requires a valid linear workflow.
            </p>
          </details>
          {!capabilities.features.execution && (
            <p className="field-help">
              Installed report steps are unavailable in this deployment. You can
              inspect saved drafts.
            </p>
          )}
        </div>
        <div className="graph-palette-items">
          {AUTHORABLE_NODE_TYPES.filter(
            (type) => !functionWorkflow(editing.value) || jsonNode(type),
          ).map((type) => (
            <button
              key={type}
              className="palette-node"
              type="button"
              disabled={
                graphLocked ||
                !available(type) ||
                (jsonNode(type)
                  ? editing.value.nodes.some((node) => !jsonNode(node.type))
                  : editing.value.nodes.some((node) => jsonNode(node.type))) ||
                (type === "table.filter" &&
                  !filterInsertionAvailable(editing.value)) ||
                editing.value.nodes.length >=
                  capabilities.limits.graph_max_nodes
              }
              draggable={
                !graphLocked &&
                available(type) &&
                (type !== "table.filter" ||
                  filterInsertionAvailable(editing.value))
              }
              onDragStart={(event) => {
                event.dataTransfer.setData(
                  "application/conceptflow-node",
                  type,
                );
                event.dataTransfer.effectAllowed = "copy";
              }}
              onClick={() => act(() => add(type))}
            >
              <span className="palette-icon" aria-hidden="true">
                {palette[type].icon}
              </span>
              <span>
                <strong>{palette[type].name}</strong>
                <span>{palette[type].detail}</span>
              </span>
              <span aria-hidden="true">+</span>
            </button>
          ))}
        </div>
      </section>
      <div
        className="graph-tabs"
        role="group"
        aria-label="Builder views"
        hidden={fullscreen}
      >
        {(["canvas", "steps", "settings"] as const).map((view) => (
          <button
            key={view}
            type="button"
            className={panel === view ? "active" : ""}
            aria-pressed={panel === view}
            onClick={() => setPanel(view)}
          >
            {view === "canvas"
              ? "Canvas"
              : view === "steps"
                ? "Step list"
                : "Step settings"}
          </button>
        ))}
      </div>
      <div
        className={
          fullscreen
            ? "graph-builder-grid"
            : `graph-builder-grid graph-panel-${panel}`
        }
      >
        <section
          className="graph-workspace panel"
          aria-label={
            !fullscreen && stepsVisible
              ? "Workflow step list"
              : "Workflow canvas"
          }
        >
          <div
            className="graph-canvas-view"
            hidden={!fullscreen && stepsVisible}
          >
            <div
              className="graph-canvas"
              onDrop={drop}
              onDragOver={(event) => {
                event.preventDefault();
                event.dataTransfer.dropEffect = "copy";
              }}
            >
              <ReactFlow<CanvasNode, Edge>
                nodes={canvasNodes}
                edges={canvasEdges}
                nodeTypes={nodeTypes}
                onInit={setFlow}
                onNodesChange={onNodesChange}
                onEdgesChange={onEdgesChange}
                onNodeClick={(_, node) => select(node.id, true)}
                onConnect={(connection) => act(() => connect(connection))}
                isValidConnection={(connection) => {
                  try {
                    connectionOperations(
                      editing.value,
                      connection.source,
                      connection.target,
                      connection.sourceHandle,
                      connection.targetHandle,
                    );
                    return true;
                  } catch {
                    return false;
                  }
                }}
                nodesDraggable={!graphLocked}
                nodesConnectable={!graphLocked}
                elementsSelectable
                nodesFocusable
                edgesFocusable
                disableKeyboardA11y={false}
                deleteKeyCode={graphLocked ? null : ["Backspace", "Delete"]}
                fitView
                fitViewOptions={{ padding: 40 }}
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
              {!editing.value.nodes.length && (
                <div className="graph-empty">
                  <strong>No steps yet</strong>
                  {canEdit && (
                    <p>
                      Add a starting step from the palette, then connect the
                      steps you need.
                    </p>
                  )}
                </div>
              )}
            </div>
            <p className="graph-canvas-help">
              Select a step to inspect it. Connect output ports to matching
              input ports. Use the step list and connection controls below for
              keyboard-only editing.
            </p>
          </div>
          <section
            id="graph-panel-steps"
            className="graph-step-tools"
            aria-label="Step list and connections"
            hidden={fullscreen && !stepsVisible}
            tabIndex={fullscreen ? -1 : undefined}
          >
            {stepsVisible && (
              <GraphStepList
                canEdit={canEdit}
                nodes={orderedNodes(editing.value)}
                selectedId={selectedId}
                entryId={editing.value.entry_node_id}
                onSelect={(id) => select(id, true)}
              />
            )}
            <div className="graph-connection-controls">
              <h3>Connect steps</h3>
              <div className="graph-connect-row">
                <div>
                  <label htmlFor="connect-source">From step</label>
                  <select
                    id="connect-source"
                    value={sourceId}
                    disabled={graphLocked}
                    onChange={(event) => setSourceId(event.target.value)}
                  >
                    <option value="">Choose source</option>
                    {orderedNodes(editing.value).map((node, index) => (
                      <option key={node.id} value={node.id}>
                        {index + 1}. {node.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="connect-target">To step</label>
                  <select
                    id="connect-target"
                    value={targetId}
                    disabled={graphLocked}
                    onChange={(event) => setTargetId(event.target.value)}
                  >
                    <option value="">Choose next step</option>
                    {orderedNodes(editing.value).map((node, index) => (
                      <option key={node.id} value={node.id}>
                        {index + 1}. {node.label}
                      </option>
                    ))}
                  </select>
                </div>
                <button
                  className="button button-secondary"
                  disabled={graphLocked || !sourceId || !targetId}
                  onClick={() =>
                    act(() =>
                      commit(
                        connectionOperations(editing.value, sourceId, targetId),
                      ),
                    )
                  }
                >
                  Connect
                </button>
              </div>
              {projection.edges.length > 0 && (
                <ul className="graph-connections">
                  {projection.edges.map((edge) => (
                    <li key={edge.id}>
                      <span>
                        {
                          editing.value.nodes.find(
                            (node) => node.id === edge.source,
                          )?.label
                        }{" "}
                        →{" "}
                        {
                          editing.value.nodes.find(
                            (node) => node.id === edge.target,
                          )?.label
                        }
                      </span>
                      <button
                        type="button"
                        className="text-link"
                        disabled={graphLocked}
                        onClick={() => act(() => disconnect(edge.id))}
                      >
                        Disconnect
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              <p className="field-help">
                Connections set both the control order and the matching data
                binding. One incoming and outgoing connection per step; no
                branches or loops.
              </p>
            </div>
          </section>
        </section>
        <aside
          key={resetVersion}
          id="graph-panel-settings"
          className="graph-inspector panel"
          aria-label="Step settings"
          hidden={fullscreen && floatingTool !== "settings"}
          tabIndex={fullscreen ? -1 : undefined}
        >
          <p className="eyebrow">INSPECT AND CONFIGURE</p>
          {selected ? (
            <>
              <h2>{selected.label}</h2>
              <p className="graph-node-reference">{selected.type}</p>
              {jsonNode(selected.type) ? (
                <>
                  {selected.id === editing.value.entry_node_id && (
                    <label>
                      JSON input binding
                      <select
                        disabled={graphLocked}
                        value={
                          selected.inputs.value?.source === "input"
                            ? selected.inputs.value.pointer
                            : ""
                        }
                        onChange={(event) =>
                          act(() =>
                            commit([
                              {
                                op: "set_binding",
                                node_id: selected.id,
                                input_name: "value",
                                binding: {
                                  source: "input",
                                  pointer: event.target.value,
                                },
                              },
                            ]),
                          )
                        }
                      >
                        <option value="">Whole workflow input object</option>
                        {isObject(editing.value.input_schema.properties) &&
                          Object.keys(editing.value.input_schema.properties)
                            .filter(
                              (name) =>
                                Array.isArray(
                                  editing.value.input_schema.required,
                                ) &&
                                editing.value.input_schema.required.includes(
                                  name,
                                ),
                            )
                            .map((name) => (
                              <option
                                key={name}
                                value={`/${name.replaceAll("~", "~0").replaceAll("/", "~1")}`}
                              >
                                {name}
                              </option>
                            ))}
                      </select>
                    </label>
                  )}
                  {selected.type === "connector.operation" ? (
                    <ConnectorNodeEditor
                      key={`${selected.id}:${draft.data?.value.draft_edit_token}`}
                      node={selected}
                      definition={editing.value}
                      disabled={locked}
                      onDirty={setSettingsDirty}
                      onApply={(operations) => commit(operations)}
                    />
                  ) : (
                    <PythonFunctionEditor
                      key={`${selected.id}:${draft.data?.value.draft_edit_token}`}
                      node={selected}
                      workflowId={workflowId}
                      saved={
                        !dirty &&
                        !!(
                          draft.data?.value.definition as
                            WorkflowDefinition | undefined
                        )?.nodes.find((node) => node.id === selected.id)
                      }
                      disabled={locked}
                      onDirty={setSettingsDirty}
                      onApply={(changes) =>
                        commit([
                          {
                            op: "update_node_config",
                            node_id: selected.id,
                            changes,
                          },
                        ])
                      }
                      onShowGeneration={() => {
                        showPanel("canvas");
                        const card = document.getElementById(
                          `ai-instructions-${selected.id}`,
                        );
                        if (card instanceof HTMLDetailsElement)
                          card.open = true;
                        requestAnimationFrame(() => {
                          void flow?.fitView({
                            nodes: [{ id: selected.id }],
                            padding: 0.1,
                            maxZoom: 1,
                          });
                          card
                            ?.querySelector("textarea")
                            ?.focus({ preventScroll: true });
                        });
                      }}
                    />
                  )}
                </>
              ) : (
                <NodeConfigEditor
                  key={`${selected.id}:${selected.type_version}`}
                  node={selected}
                  disabled={locked}
                  onDirty={setSettingsDirty}
                  onUpgrade={() =>
                    act(() =>
                      commit(
                        diffGraph(
                          editing.value,
                          upgradeAggregate(editing.value, selected.id),
                        ).operations,
                      ),
                    )
                  }
                  onApply={(changes) =>
                    commit(
                      selected.type === "table.filter"
                        ? filterConfigOperations(
                            editing.value,
                            selected.id,
                            changes,
                          )
                        : [
                            {
                              op: "update_node_config",
                              node_id: selected.id,
                              changes,
                            },
                          ],
                    )
                  }
                />
              )}
              <div className="graph-node-actions">
                <button
                  type="button"
                  className="button button-small button-secondary"
                  disabled={
                    graphLocked ||
                    editing.value.entry_node_id === selected.id ||
                    selected.type === "table.filter"
                  }
                  onClick={() =>
                    act(() =>
                      commit([{ op: "set_entry_node", node_id: selected.id }]),
                    )
                  }
                >
                  {editing.value.entry_node_id === selected.id
                    ? "First step"
                    : "Make first step"}
                </button>
                <button
                  type="button"
                  className="button button-small button-danger"
                  disabled={graphLocked}
                  onClick={() => removeStep(selected.id)}
                >
                  Delete step
                </button>
              </div>
              <fieldset className="graph-move" disabled={graphLocked}>
                <legend>Move step without dragging</legend>
                {(
                  [
                    [-40, 0, "Left"],
                    [40, 0, "Right"],
                    [0, -40, "Up"],
                    [0, 40, "Down"],
                  ] as const
                ).map(([x, y, label]) => (
                  <button
                    key={label}
                    className="button button-small button-secondary"
                    type="button"
                    onClick={() =>
                      act(() => {
                        const position = projection.nodes.find(
                          (node) => node.id === selected.id,
                        )!.position;
                        move(selected.id, {
                          x: position.x + x,
                          y: position.y + y,
                        });
                      })
                    }
                  >
                    {label}
                  </button>
                ))}
              </fieldset>
              {settingsDirty && (
                <p className="field-help">
                  Apply step settings before saving or changing the graph.
                </p>
              )}
            </>
          ) : (
            <>
              <h2>Select a step</h2>
              <p className="muted">
                Choose a canvas node or open the step list to configure it.
              </p>
            </>
          )}
          {functionWorkflow(editing.value) && (
            <div className="graph-result-setting">
              <h3>Start and inputs</h3>
              <p className="field-help">
                Manual runs collect these typed values. Webhook and timer
                bindings are configured on the workflow page after publication.
              </p>
              <WorkflowInputEditor
                key={JSON.stringify(editing.value.input_schema)}
                schema={editing.value.input_schema}
                disabled={locked}
                onDirty={setSettingsDirty}
                onApply={(schema) =>
                  commit([{ op: "set_input_schema", schema }])
                }
              />
              <label htmlFor="function-result">Result step</label>
              <select
                id="function-result"
                disabled={graphLocked}
                value={
                  editing.value.outputs.result?.source === "node"
                    ? editing.value.outputs.result.node_id
                    : ""
                }
                onChange={(event) =>
                  act(() =>
                    commit([
                      {
                        op: "set_outputs",
                        outputs: event.target.value
                          ? {
                              result: {
                                source: "node",
                                node_id: event.target.value,
                                pointer: "/value",
                              },
                            }
                          : {},
                      },
                    ]),
                  )
                }
              >
                <option value="">Choose result step</option>
                {orderedNodes(editing.value).map((node) => (
                  <option key={node.id} value={node.id}>
                    {node.label} · {node.id}
                  </option>
                ))}
              </select>
              <label htmlFor="result-download-format">Download format</label>
              <select
                id="result-download-format"
                disabled={graphLocked}
                value={resultDownloadFormat(editing.value.ui)}
                onChange={(event) =>
                  commit([
                    {
                      op: "set_layout",
                      ui: {
                        ...editing.value.ui,
                        result_download_format: event.target.value,
                      },
                    },
                  ])
                }
              >
                {Object.entries(resultDownloadLabels).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
              <p className="field-help">
                {resultDownloadFormat(editing.value.ui) === "file"
                  ? "Return an object with filename and either content (text) or content_base64 (binary)."
                  : "The run page prepares the download from the selected step’s saved result."}
              </p>
            </div>
          )}
          {hasFileSteps(editing.value) && (
            <div className="graph-result-setting">
              <label htmlFor="graph-result">Report result</label>
              <select
                id="graph-result"
                value={resultId}
                disabled={graphLocked}
                onChange={(event) =>
                  act(() =>
                    commit([
                      {
                        op: "set_outputs",
                        outputs: event.target.value
                          ? {
                              ...editing.value.outputs,
                              report: {
                                source: "node",
                                node_id: event.target.value,
                                pointer: "/artifact_id",
                              },
                            }
                          : Object.fromEntries(
                              Object.entries(editing.value.outputs).filter(
                                ([key]) => key !== "report",
                              ),
                            ),
                      },
                    ]),
                  )
                }
              >
                <option value="">Choose output step</option>
                {editing.value.nodes
                  .filter((node) => node.type === "artifact.output")
                  .map((node) => (
                    <option key={node.id} value={node.id}>
                      {node.label}
                    </option>
                  ))}
              </select>
              <p className="field-help">
                Choose the step that returns the downloadable file.
              </p>
            </div>
          )}
        </aside>
      </div>
      <section
        id="graph-panel-draft"
        className="panel graph-validation"
        aria-labelledby="graph-validation-heading"
        hidden={fullscreen && floatingTool !== "draft"}
        tabIndex={fullscreen ? -1 : undefined}
      >
        {fullscreen && workflowDetails}
        <div>
          <h2 id="graph-validation-heading">Draft validation</h2>
          <p className="muted">
            {dirty
              ? "Local graph checks are shown below. Save to run complete server validation."
              : "The server validates installed steps, bindings and publication requirements."}
          </p>
        </div>
        {projection.issues.length > 0 && (
          <ul>
            {projection.issues.map((issue, index) => (
              <li key={index}>
                {"path" in issue
                  ? String(issue.path)
                  : "nodeId" in issue
                    ? String(issue.nodeId ?? "")
                    : ""}
                : {issue.message} ({issue.code})
              </li>
            ))}
          </ul>
        )}
        {!dirty && validation.data?.issues.length ? (
          <ul>
            {validation.data.issues.map((issue, index) => (
              <li key={index}>
                {"path" in issue
                  ? String(issue.path)
                  : "nodeId" in issue
                    ? String(issue.nodeId ?? "")
                    : ""}
                : {issue.message} ({issue.code})
              </li>
            ))}
          </ul>
        ) : null}
        {!dirty && validation.data?.publishable && (
          <p className="success-text">Saved draft is ready to publish.</p>
        )}
        <ErrorNotice
          error={validation.error}
          onRetry={() => void validation.refetch()}
        />
        <div className="heading-actions">
          <button
            type="button"
            className="button button-secondary"
            disabled={
              locked || dirty || settingsDirty || !validation.data?.publishable
            }
            onClick={() => publish.mutate()}
          >
            {publish.isPending ? "Publishing…" : "Publish saved draft"}
          </button>
          <Link
            className="button button-secondary"
            to={`/app/workflows/${workflowId}`}
          >
            Open workflow and runs
          </Link>
        </div>
      </section>
    </div>
  );
}

export function GraphStepList({
  canEdit,
  nodes,
  selectedId,
  entryId,
  onSelect,
}: {
  canEdit: boolean;
  nodes: WorkflowNode[];
  selectedId: string | null;
  entryId: string;
  onSelect: (id: string) => void;
}) {
  return nodes.length ? (
    <ol className="graph-accessible-list">
      {nodes.map((node, index) => (
        <li key={node.id}>
          <button
            type="button"
            aria-pressed={node.id === selectedId}
            onClick={() => onSelect(node.id)}
          >
            <span className="step-number" aria-hidden="true">
              {index + 1}
            </span>
            <span>
              <strong>
                {index + 1}. {node.label}
              </strong>
              <span>
                {palette[node.type as InstalledNodeType]?.detail ?? node.type}
                {node.id === entryId ? " · First step" : ""}
              </span>
            </span>
            <span className="text-link">
              {canEdit ? "Configure" : "Inspect"}
            </span>
          </button>
        </li>
      ))}
    </ol>
  ) : (
    <div className="empty">
      <h2>No steps yet</h2>
      {canEdit && <p>Add a step from the palette to start your workflow.</p>}
    </div>
  );
}
