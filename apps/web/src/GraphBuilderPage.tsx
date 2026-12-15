import { AiNodeEditor } from "./AiNodeEditor";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
} from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Link,
  Navigate,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type Connection,
  type Dimensions,
  type Edge,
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
  type CreatedWorkflow,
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
import {
  ArchivedWorkflowNotice,
  WorkflowEditorDetails,
} from "./WorkflowLifecycleViews";
import {
  hasFileSteps,
  blankWorkflow,
  connectionOperations,
  commonResultStep,
  branchNode,
  branchRoutes,
  conditionalNodeType,
  controlNode,
  matchCases,
  matchNodeType,
  mergeNodeType,
  joinNodeType,
  jsonWorkflowNode,
  previousJsonStep,
  diffGraph,
  editorProjection,
  orderedNodes,
  jsonNode,
  valueSchema,
  fieldMappingNodeType,
  type GraphOperation,
  type InstalledNodeType,
  type WorkflowNode,
} from "./graph";
import { FunctionGeneration } from "./FunctionGeneration";
import { useAiSettings } from "./AiSettings";
import type { PlanningApplied, PlanningJob } from "./planning";
import { PythonFunctionEditor } from "./PythonFunctionEditor";
import { resultDownloadFormat, resultDownloadLabels } from "./resultDownloads";
import { ConnectorNodeEditor } from "./ConnectorNodeEditor";
import { WorkflowInputEditor } from "./WorkflowInputEditor";
import {
  functionWorkflow,
  isObject,
  schemasCompatible,
} from "./functionSchemas";
import { DraftPreview } from "./DraftPreview";
import {
  addNodeOperations,
  disconnectEdgeOperations,
  applyCanvasOperations,
  connectionAdapterOperations,
  removeNodeOperations,
} from "./graphCommands";
import { draftNeedsReload } from "./queryPolicy";
import { ErrorNotice, Loading, PageHeading, Status } from "./ui";
import { retainCanvasMeasurements } from "./canvasMeasurements";
import {
  canvasNodeTypes,
  type WorkflowCanvasNode as CanvasNode,
} from "./WorkflowCanvasStep";
import { useCanvasFullscreen } from "./useCanvasFullscreen";
import { GraphFullscreenTools, type GraphTool } from "./GraphFullscreenTools";
import { ConditionalNodeEditor } from "./ConditionalNodeEditor";
import { MultiConditionsEditor } from "./MultiConditionsEditor";
import { MergeNodeEditor } from "./MergeNodeEditor";
import { actionTestSource, type ActionTestSource } from "./actionRunInput";
import { WorkflowGeneration } from "./WorkflowGeneration";
import { FieldMappingEditor } from "./FieldMappingEditor";
import { useCommandScope } from "./useCommandScope";

const newWorkflowName = "Untitled workflow";

interface EditableDraft {
  base: WorkflowDefinition;
  value: WorkflowDefinition;
  token: string;
}
const palette: Record<
  InstalledNodeType,
  { name: string; detail: string; icon: string }
> = {
  "ai.analyze": {
    name: "AI Node",
    detail: "Analyze input using instructions",
    icon: "AI",
  },
  [fieldMappingNodeType]: {
    name: "Map Fields",
    detail: "Pass data through or select and rename fields",
    icon: "MAP",
  },
  "logic.if": {
    name: "Conditional Node",
    detail: "Choose the next step from a condition",
    icon: "IF",
  },
  "logic.match": {
    name: "Multi-Conditions Node",
    detail: "Choose a route by matching a value",
    icon: "CASE",
  },
  "logic.merge": {
    name: "Merge Node",
    detail: "Continue with the selected route’s output",
    icon: "MERGE",
  },
  [joinNodeType]: {
    name: "Join",
    detail: "Wait for parallel paths and collect their results",
    icon: "JOIN",
  },
  "connector.operation": {
    name: "Connection Node",
    detail: "Choose a connector and operation",
    icon: "API",
  },
  "python.function": {
    name: "Action Node",
    detail: "Describe what this step should do",
    icon: "PY",
  },
};
const canvasStepTypes = [
  "python.function",
  "connector.operation",
  "ai.analyze",
  fieldMappingNodeType,
  conditionalNodeType,
  matchNodeType,
  mergeNodeType,
  joinNodeType,
] as const;
type CanvasStepType = (typeof canvasStepTypes)[number];
const adapterRequirements =
  "Adapt the previous step’s result to the next step’s declared input. Preserve the meaning of the data. Ask if a required value cannot be derived.";
type ActivityEntry = { label: string; message: string };

function savedActivity(key: string): ActivityEntry[] {
  try {
    const value: unknown = JSON.parse(
      window.sessionStorage.getItem(key) ?? "[]",
    );
    return Array.isArray(value)
      ? value
          .filter(
            (item): item is ActivityEntry =>
              isObject(item) &&
              typeof item.label === "string" &&
              typeof item.message === "string",
          )
          .slice(-40)
      : [];
  } catch {
    return [];
  }
}

function requirementsFor(definition: WorkflowDefinition, id: string) {
  const requirements = definition.ui?.action_requirements;
  const value = isObject(requirements) ? requirements[id] : undefined;
  return typeof value === "string" ? value : "";
}

function newStepId() {
  return `step_${crypto.randomUUID().replaceAll("-", "")}`;
}
function editable(result: Versioned<Draft>): EditableDraft {
  const value = result.value.definition as WorkflowDefinition;
  return {
    base: value,
    value: structuredClone(value),
    token: result.etag ?? `"${result.value.draft_edit_token}"`,
  };
}
export function GraphBuilderPage() {
  const { workflowId = "" } = useParams();
  const [query] = useSearchParams();
  const testSource = actionTestSource(query);
  return (
    <GraphBuilder
      key={JSON.stringify([workflowId, testSource])}
      workflowId={workflowId}
      testSource={testSource}
    />
  );
}

function GraphBuilder({
  workflowId,
  testSource,
}: {
  workflowId: string;
  testSource?: ActionTestSource;
}) {
  const { session, workspace, setWorkspace, capabilities } = useWorkspace();
  const ai = useAiSettings();
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const [editing, setEditing] = useState<EditableDraft | null>(() => {
    if (workflowId) return null;
    const base = blankWorkflow("wf_new", newWorkflowName);
    return { base, value: structuredClone(base), token: "" };
  });
  const editingRef = useRef(editing);
  const replaceEditing = useCallback((value: EditableDraft) => {
    editingRef.current = value;
    setEditing(value);
  }, []);
  const [selectedId, setSelectedId] = useState<string | null>(
    testSource?.nodeId ?? null,
  );
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [resetVersion, setResetVersion] = useState(0);
  const [settingsEditing, setSettingsEditing] = useState<string | null>(null);
  const settingsDirty = settingsEditing !== null;
  const [codeEditing, setCodeEditing] = useState<{
    nodeId: string;
    source: string;
  } | null>(null);
  const [localError, setLocalError] = useState<unknown>(null);
  const [activeAction, setActiveAction] = useState<string | null>(null);
  const [automaticActions, setAutomaticActions] = useState<string[]>([]);
  const activityKey = `conceptflow.activity.${session.user_id}.${workflowId}`;
  const [activity, setActivity] = useState(() => savedActivity(activityKey));
  const activityLog = useRef<HTMLDivElement>(null);
  useEffect(() => {
    try {
      window.sessionStorage.setItem(activityKey, JSON.stringify(activity));
    } catch {
      // Keep activity visible in memory if session storage is unavailable.
    }
    if (activityLog.current)
      activityLog.current.scrollTop = activityLog.current.scrollHeight;
  }, [activity, activityKey]);
  const recordActivity = useCallback((id: string, message: string) => {
    const graph = editingRef.current?.value;
    const nodes = graph ? orderedNodes(graph) : [];
    const index = nodes.findIndex((node) => node.id === id);
    const label =
      index < 0 ? "Workflow" : `${index + 1}. ${nodes[index].label}`;
    setActivity((previous) => [...previous.slice(-39), { label, message }]);
  }, []);
  const trackAction = useCallback((id: string, busy: boolean) => {
    setActiveAction((previous) =>
      busy ? id : previous === id ? null : previous,
    );
  }, []);
  const trackCodeEdits = useCallback(
    (nodeId: string, source: string | null) => {
      setCodeEditing((previous) =>
        source !== null
          ? { nodeId, source }
          : previous?.nodeId === nodeId
            ? null
            : previous,
      );
    },
    [],
  );
  const finishAutomatic = useCallback((id: string) => {
    setAutomaticActions((previous) =>
      previous.includes(id) ? previous.filter((item) => item !== id) : previous,
    );
  }, []);
  const [sourceId, setSourceId] = useState("");
  const [sourcePort, setSourcePort] = useState("true");
  const [targetId, setTargetId] = useState("");
  const [panel, setPanel] = useState<"canvas" | "steps" | "settings">(
    testSource ? "settings" : "canvas",
  );
  const {
    fullscreen,
    container: builderRef,
    button: fullscreenButton,
    toggle,
  } = useCanvasFullscreen();
  const [floatingTool, setFloatingTool] = useState<GraphTool | null>(null);
  const stepsVisible = fullscreen
    ? floatingTool === "steps"
    : panel === "steps";
  const [flow, setFlow] = useState<ReactFlowInstance<CanvasNode, Edge> | null>(
    null,
  );
  const [canvasMeasurements, setCanvasMeasurements] = useState<
    ReadonlyMap<string, Dimensions>
  >(() => new Map());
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
  const createIdentity = useRef<CommandIdentity | null>(null);
  const metadata = useQuery({
    queryKey: ["workflow", workflowId],
    enabled: !!workflowId,
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    enabled: !!workflowId,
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
  const create = useMutation({
    mutationFn: async () => {
      const current = editingRef.current;
      if (!current) throw new Error("Open the workflow builder first.");
      const isCurrent = capture();
      const name = current.value.name.trim();
      const body = {
        ...(name && name !== newWorkflowName ? { name } : {}),
        description: current.value.description,
        definition: current.value,
      };
      createIdentity.current = commandIdentity(
        createIdentity.current,
        JSON.stringify(body),
      );
      const result = await mutate<CreatedWorkflow>(
        `/api/v1/workspaces/${workspace.id}/workflows`,
        session.csrf_token,
        body,
        { key: createIdentity.current.key },
      );
      return { result, isCurrent };
    },
    onSuccess: ({ result, isCurrent }) => {
      const { workflow, draft: savedDraft } = result.value;
      const id = savedDraft.workflow_id;
      client.setQueryData(["workflow", id], workflow);
      client.setQueryData(["draft", id], {
        value: savedDraft,
        etag: result.etag,
      });
      void client.invalidateQueries({ queryKey: ["library", workspace.id] });
      if (isCurrent())
        navigate(`/app/workflows/${id}/build`, { replace: true });
    },
  });
  const save = useMutation({
    onError: refreshArchived,
    mutationFn: (value?: WorkflowDefinition) => {
      const current = editingRef.current;
      const patch =
        value && current ? diffGraph(current.base, value) : pending.patch;
      if (!current || !patch?.operations.length)
        throw new Error("There are no graph changes to save.");
      return mutate<Draft>(
        `/api/v1/workflows/${workflowId}/draft`,
        session.csrf_token,
        patch,
        { method: "PATCH", token: current.token },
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
  async function applyPlanningProposal(
    job: Versioned<PlanningJob>,
    source?: WorkflowDefinition,
  ) {
    if (workflowId) {
      await applyGeneration.mutateAsync(job);
      return;
    }
    const current = editingRef.current;
    const proposal = job.value.result?.proposal;
    if (!current || current.value !== source || !proposal)
      throw new Error("Generate again for the current workflow.");
    const definition = proposal.definition as WorkflowDefinition;
    replaceEditing({
      ...current,
      value: { ...definition, workflow_id: current.value.workflow_id },
    });
  }
  const archived = workflowArchived(metadata.data);
  const canEdit = workflowId
    ? workflowPermissions(workspace.role, metadata.data).canEdit
    : ["owner", "admin", "builder"].includes(workspace.role);
  const staleCommand = draftNeedsReload(false, save.error, publish.error);
  const locked =
    !canEdit ||
    create.isPending ||
    hasFileSteps(editing?.value) ||
    save.isPending ||
    publish.isPending ||
    applyGeneration.isPending ||
    conflict ||
    staleCommand;
  const graphLocked =
    locked || settingsDirty || !!activeAction || !!codeEditing;
  const previewDefinition = useMemo(() => {
    const definition = editing?.value;
    if (!definition || !codeEditing) return definition;
    return {
      ...definition,
      nodes: definition.nodes.map((node) =>
        node.id === codeEditing.nodeId && node.type === "python.function"
          ? {
              ...node,
              config: {
                ...node.config,
                source: codeEditing.source,
                approved_source_hash: "",
              },
            }
          : node,
      ),
    };
  }, [editing?.value, codeEditing]);
  const selected = editing?.value.nodes.find((node) => node.id === selectedId);
  function trackSettings(id: string, dirty: boolean) {
    setSettingsEditing(dirty ? id : null);
  }
  function settingsLocked(id: string) {
    return (
      locked ||
      !!activeAction ||
      !!codeEditing ||
      (settingsDirty && settingsEditing !== id)
    );
  }
  const canvasNodes: CanvasNode[] = projection.nodes.map((node) => ({
    ...node,
    type: "workflowStep",
    measured: canvasMeasurements.get(node.id),
    data: {
      ...node.data,
      icon: palette[node.data.type as InstalledNodeType]?.icon ?? "STEP",
      onRemove: graphLocked ? undefined : () => removeStep(node.id),
      controls: jsonWorkflowNode(node.data.type) && editing && (
        <div
          id={`canvas-controls-${node.id}`}
          className={`graph-node-controls nodrag nopan nowheel${node.data.type === "python.function" ? " graph-python-controls" : ""}`}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          {node.data.type === conditionalNodeType ? (
            <ConditionalNodeEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              definition={editing.value}
              disabled={settingsLocked(node.id)}
              onDirty={(invalid) => trackSettings(node.id, invalid)}
              onSave={(condition) =>
                commit([
                  {
                    op: "update_node_config",
                    node_id: node.id,
                    changes: { condition },
                  },
                ])
              }
            />
          ) : node.data.type === matchNodeType ? (
            <MultiConditionsEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              definition={editing.value}
              disabled={settingsLocked(node.id)}
              onDirty={(invalid) => trackSettings(node.id, invalid)}
              onSave={(changes) => saveCases(node.id, changes)}
            />
          ) : node.data.type === mergeNodeType ? (
            <MergeNodeEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              definition={editing.value}
              disabled={settingsLocked(node.id)}
              onDirty={(invalid) => trackSettings(node.id, invalid)}
              onSave={commit}
            />
          ) : node.data.type === joinNodeType ? (
            <label>
              Run when
              <select
                className="nodrag"
                disabled={graphLocked}
                value={String(
                  editing.value.nodes.find((item) => item.id === node.id)
                    ?.config.trigger_rule,
                )}
                onChange={(event) =>
                  commit([
                    {
                      op: "update_node_config",
                      node_id: node.id,
                      changes: { trigger_rule: event.target.value },
                    },
                  ])
                }
              >
                <option value="all_success">All upstream steps succeed</option>
                <option value="all_terminal">All upstream steps finish</option>
              </select>
            </label>
          ) : node.data.type === "python.function" ? (
            <FunctionGeneration
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              workflowId={workflowId}
              draftToken={draft.data?.value.draft_edit_token ?? ""}
              saved={(!workflowId || !dirty) && !settingsDirty}
              requirements={
                requirementsFor(editing.value, node.id) ||
                (automaticActions.includes(node.id) ? adapterRequirements : "")
              }
              onRequirements={(requirements) => {
                prepareActionRequirements(node.id, requirements);
              }}
              saveDraft={(requirements) =>
                saveActionRequirements(node.id, requirements)
              }
              saveReviewDraft={async () => {
                const current = editingRef.current;
                if (!current || !draft.data)
                  throw new Error("Open the current draft first.");
                return dirty
                  ? (await save.mutateAsync(current.value)).value
                      .draft_edit_token
                  : draft.data.value.draft_edit_token;
              }}
              prepareUnsaved={
                workflowId
                  ? undefined
                  : (requirements) =>
                      prepareActionRequirements(node.id, requirements)
              }
              disabled={
                locked ||
                settingsDirty ||
                (!!codeEditing && codeEditing.nodeId !== node.id) ||
                (!!activeAction && activeAction !== node.id) ||
                (!!automaticActions[0] && automaticActions[0] !== node.id)
              }
              ai={ai}
              autoGenerate={automaticActions[0] === node.id}
              onApplyProposal={applyPlanningProposal}
              onBusy={trackAction}
              onCodeEditing={trackCodeEdits}
              onActivity={recordActivity}
              onAutomaticSettled={finishAutomatic}
              onShowSettings={() => select(node.id, true)}
            />
          ) : node.data.type === "ai.analyze" ? (
            <AiNodeEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              disabled={graphLocked}
              editDraft
              onSave={(instructions) =>
                commit([
                  {
                    op: "update_node_config",
                    node_id: node.id,
                    changes: { instructions },
                  },
                ])
              }
            />
          ) : node.data.type === fieldMappingNodeType ? (
            <FieldMappingEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              disabled={settingsLocked(node.id)}
              onDirty={(dirty) => trackSettings(node.id, dirty)}
              onSave={(fields) =>
                commit([
                  {
                    op: "update_node_config",
                    node_id: node.id,
                    changes: { fields },
                  },
                ])
              }
            />
          ) : (
            <ConnectorNodeEditor
              key={`${node.id}:${resetVersion}`}
              node={editing.value.nodes.find((item) => item.id === node.id)!}
              definition={editing.value}
              disabled={settingsLocked(node.id)}
              onDirty={(dirty) => trackSettings(node.id, dirty)}
              onApply={(operations) => editConnection(node.id, operations)}
              onAdapt={
                editing.value.edges.some((edge) => {
                  if (edge.to !== node.id && edge.from !== node.id)
                    return false;
                  const from = editing.value.nodes.find(
                    (step) => step.id === edge.from,
                  );
                  const to = editing.value.nodes.find(
                    (step) => step.id === edge.to,
                  );
                  return (
                    from &&
                    to &&
                    !controlNode(from.type) &&
                    !controlNode(to.type) &&
                    !schemasCompatible(
                      valueSchema(from),
                      to.config.input_schema,
                    )
                  );
                })
                  ? () => act(() => matchConnectorSchemas(node.id))
                  : undefined
              }
            />
          )}
        </div>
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
  function saveCases(id: string, changes: Record<string, unknown>) {
    const definition = editingRef.current?.value;
    const step = definition?.nodes.find((node) => node.id === id);
    if (!definition || !step) return;
    const updated = matchCases({ ...step, config: changes });
    const removed = matchCases(step).filter(
      ({ port }) => !updated.some((item) => item.port === port),
    );
    const merge = definition.nodes.find(
      (node) => node.id === step.config.merge_node_id,
    );
    commit([
      { op: "update_node_config", node_id: id, changes },
      ...removed.flatMap(({ port }): GraphOperation[] =>
        merge
          ? [
              {
                op: "remove_binding",
                node_id: merge.id,
                input_name: port + "_value",
              },
            ]
          : [],
      ),
    ]);
  }
  async function saveActionRequirements(id: string, requirements: string) {
    if (!draft.data)
      throw new Error("Open the saved Action before generating.");
    const next = actionRequirementsDefinition(id, requirements);
    if (next === editingRef.current?.value && !dirty)
      return draft.data.value.draft_edit_token;
    return (await save.mutateAsync(next)).value.draft_edit_token;
  }
  function actionRequirementsDefinition(id: string, requirements?: string) {
    const current = editingRef.current;
    if (!current?.value.nodes.some((node) => node.id === id))
      throw new Error("Open the Action before generating.");
    if (
      requirements === undefined ||
      requirements === requirementsFor(current.value, id)
    )
      return current.value;
    const prior = current.value.ui?.action_requirements;
    return {
      ...current.value,
      ui: {
        ...current.value.ui,
        action_requirements: {
          ...(isObject(prior) ? prior : {}),
          [id]: requirements,
        },
      },
    };
  }
  function prepareActionRequirements(id: string, requirements?: string) {
    const next = actionRequirementsDefinition(id, requirements);
    const current = editingRef.current!;
    if (next !== current.value) replaceEditing({ ...current, value: next });
    return next;
  }

  function editConnection(id: string, operations: GraphOperation[]) {
    const current = editingRef.current;
    if (!current || locked) return;
    let next = applyCanvasOperations(current.value, operations);
    const node = next.nodes.find((item) => item.id === id);
    const binding = node?.inputs.value;
    if (
      binding?.source === "node" &&
      binding.pointer === "/value" &&
      !next.edges.some(
        (edge) => edge.to === id || edge.from === binding.node_id,
      ) &&
      next.nodes.some(
        (item) => item.id === binding.node_id && jsonNode(item.type),
      )
    ) {
      next = applyCanvasOperations(next, [
        {
          op: "connect_control",
          from_node_id: binding.node_id,
          to_node_id: id,
          port: "success",
        },
      ]);
    }
    replaceEditing({ ...current, value: next });
    setLocalError(null);
  }

  function matchConnectorSchemas(id: string) {
    const current = editingRef.current;
    if (!current || locked) return;
    let next = current.value;
    const inserted: string[] = [];
    let waitingForAction = false;
    let unresolved = false;
    for (const edge of next.edges.filter(
      (item) => item.from === id || item.to === id,
    )) {
      const from = next.nodes.find((node) => node.id === edge.from)!;
      const to = next.nodes.find((node) => node.id === edge.to)!;
      if (
        controlNode(from.type) ||
        controlNode(to.type) ||
        schemasCompatible(valueSchema(from), to.config.input_schema)
      )
        continue;
      if (
        [from, to].some(
          (node) => node.type === "python.function" && !node.config.source,
        )
      ) {
        waitingForAction = true;
        continue;
      }
      if (next.nodes.length < capabilities.limits.graph_max_nodes) {
        const mapping = connectionAdapterOperations(
          next,
          edge.from,
          edge.to,
          newStepId(),
          "fields",
        );
        if (mapping.length) {
          next = applyCanvasOperations(next, mapping);
          continue;
        }
      }
      if (
        ai.blocker ||
        !capabilities.features.custom_python ||
        next.nodes.length >= capabilities.limits.graph_max_nodes
      ) {
        unresolved = true;
        continue;
      }
      const actionId = newStepId();
      const adapter = connectionAdapterOperations(
        next,
        edge.from,
        edge.to,
        actionId,
      );
      if (adapter.length) {
        inserted.push(actionId);
        next = applyCanvasOperations(next, adapter);
      } else {
        unresolved = true;
      }
    }
    replaceEditing({ ...current, value: next });
    setLocalError(null);
    recordActivity(
      id,
      "Checked the connector against its neighboring schemas.",
    );
    if (waitingForAction)
      recordActivity(
        id,
        "Generate the neighboring Action to complete this connection.",
      );
    if (unresolved)
      recordActivity(
        id,
        "A schema mismatch needs attention in Publication checks.",
      );
    for (const actionId of inserted)
      recordActivity(
        actionId,
        "Added an Action to adapt the incompatible schemas.",
      );
    if (inserted.length)
      setAutomaticActions((previous) => [...previous, ...inserted]);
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
          "Fix or discard the incomplete edit before selecting another step.",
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
      finishAutomatic(id);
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
  function available(type: CanvasStepType) {
    if (
      type === mergeNodeType &&
      !editing?.value.nodes.some(
        (node) => branchNode(node.type) && !node.config.merge_node_id,
      )
    )
      return false;
    if (type === joinNodeType && (editing?.value.nodes.length ?? 0) < 2)
      return false;
    if (
      controlNode(type) ||
      type === "ai.analyze" ||
      type === fieldMappingNodeType
    )
      return !!capabilities.executable_node_types?.includes(type);
    if (type === "connector.operation") return capabilities.features.connectors;
    return capabilities.features.custom_python;
  }
  function add(type: CanvasStepType, position?: { x: number; y: number }) {
    if (
      !editing ||
      graphLocked ||
      !available(type) ||
      editing.value.nodes.some((node) => !jsonWorkflowNode(node.type)) ||
      editing.value.nodes.length >= capabilities.limits.graph_max_nodes
    )
      return;
    const id = newStepId();
    commit(addNodeOperations(editing.value, type, id, position));
    setSelectedId(id);
    setSelectedEdge(null);
    showPanel("canvas");
    recordActivity(
      id,
      type === "python.function"
        ? "Added an Action. Enter its requirements to generate and check its schemas."
        : type === "ai.analyze"
          ? "Added an AI Node. Enter its instructions."
          : controlNode(type) || type === fieldMappingNodeType
            ? `Added a ${palette[type].name}.`
            : "Added a Connection. Choose the connector to check how it fits.",
    );
    focusCanvasControls(id);
  }
  function focusCanvasControls(id: string, code = false) {
    requestAnimationFrame(() => {
      void flow?.fitView({ nodes: [{ id }], padding: 0.15, maxZoom: 1 });
      document
        .getElementById(`canvas-controls-${id}`)
        ?.querySelector<HTMLElement>(
          code ? ".action-python-editor textarea" : "textarea, select",
        )
        ?.focus({ preventScroll: true });
    });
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
        editing.value.nodes.length < capabilities.limits.graph_max_nodes
          ? newStepId()
          : undefined,
      ),
    );
  }
  function disconnect(id: string) {
    if (!editing || graphLocked) return;
    const edge = projection.edges.find((item) => item.id === id);
    if (edge)
      commit(
        disconnectEdgeOperations(editing.value, {
          from: edge.source,
          to: edge.target,
          port: edge.port,
        }),
      );
    setSelectedEdge(null);
  }
  const onNodesChange: OnNodesChange<CanvasNode> = (changes) => {
    if (!editing) return;
    const dimensions = changes.getByType("dimensions");
    if (dimensions.length) {
      // React Flow needs the last measured size when the draft supplies new node objects.
      const nodeIds = new Set(projection.nodes.map((node) => node.id));
      setCanvasMeasurements((previous) =>
        retainCanvasMeasurements(previous, dimensions, nodeIds),
      );
    }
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
    if (!canvasStepTypes.includes(type as CanvasStepType) || !flow) return;
    act(() =>
      add(
        type as CanvasStepType,
        flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }),
      ),
    );
  }
  async function reload() {
    const fresh = await draft.refetch();
    if (fresh.data) {
      replaceEditing(editable(fresh.data));
      setSelectedId(null);
      setSettingsEditing(null);
      setCodeEditing(null);
      setAutomaticActions([]);
      setResetVersion((version) => version + 1);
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
  if (
    !editing ||
    (workflowId &&
      (!metadata.data || metadata.data.workspace_id !== workspace.id))
  )
    return <Loading label="Opening workflow builder…" />;
  if (hasFileSteps(editing.value))
    return <Navigate to={`/app/workflows/${workflowId}`} replace />;
  const branchSource = editing.value.nodes.find(
    (node) => node.id === sourceId && branchNode(node.type),
  );
  const routes = branchSource ? branchRoutes(branchSource) : [];
  const chosenRoute =
    routes.find((route) => route.id === sourcePort)?.id ?? routes[0]?.id;
  const branchEdge = editing.value.edges.find(
    (edge) => edge.to === selectedId && edge.port !== "success",
  );
  const branchInput = branchEdge
    ? previousJsonStep(editing.value, branchEdge.from)
    : undefined;
  const workflowFields = (
    <div className="settings-row draft-fields">
      <div>
        <label htmlFor="draft-name">Name</label>
        <input
          id="draft-name"
          value={editing.value.name}
          onChange={(event) => editMetadata("name", event.target.value)}
          maxLength={200}
          required
          aria-invalid={!editing.value.name.trim()}
          readOnly={graphLocked}
        />
      </div>
      <div>
        <label htmlFor="draft-description">Description</label>
        <textarea
          id="draft-description"
          value={editing.value.description}
          onChange={(event) => editMetadata("description", event.target.value)}
          maxLength={2000}
          rows={2}
          readOnly={graphLocked}
        />
      </div>
    </div>
  );
  return (
    <div
      ref={builderRef}
      className={`graph-builder${fullscreen ? " graph-builder-fullscreen" : ""}`}
    >
      <Link
        className="text-link breadcrumb"
        to={
          testSource
            ? `/app/runs/${encodeURIComponent(testSource.runId)}`
            : workflowId
              ? `/app/workflows/${workflowId}`
              : "/app/workflows"
        }
      >
        {testSource
          ? "Back to source run"
          : workflowId
            ? "Back to workflow and runs"
            : "Back to workflow library"}
      </Link>
      {testSource &&
        !editing.value.nodes.some(
          (node) =>
            node.id === testSource.nodeId && node.type === "python.function",
        ) && (
          <p role="status">This Action is unavailable in the current draft.</p>
        )}
      <PageHeading
        eyebrow="WORKFLOW BUILDER"
        title={metadata.data?.name ?? "New workflow"}
        action={
          <div className="heading-actions">
            <Status
              state={
                archived
                  ? "ARCHIVED"
                  : !workflowId || dirty || settingsDirty || codeEditing
                    ? "UNSAVED_CHANGES"
                    : "DRAFT_SAVED"
              }
            />
            {workflowId && (
              <button
                className="button button-secondary"
                disabled={
                  save.isPending ||
                  publish.isPending ||
                  applyGeneration.isPending ||
                  !!activeAction ||
                  !!codeEditing ||
                  (!dirty && !settingsDirty)
                }
                onClick={() => {
                  if (!draft.data) return;
                  replaceEditing(editable(draft.data));
                  setSettingsEditing(null);
                  setAutomaticActions([]);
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
            )}
            <button
              className="button"
              disabled={
                graphLocked || (!!workflowId && (!dirty || !pending.patch))
              }
              onClick={() => (workflowId ? save.mutate() : create.mutate())}
            >
              {save.isPending || create.isPending ? "Saving…" : "Save draft"}
            </button>
            {!!workflowId &&
              canEdit &&
              !dirty &&
              !settingsDirty &&
              !codeEditing &&
              !activeAction &&
              editing.value.ui?.guided_builder === true &&
              editing.value.policy.execution_profile !== "dag.v1" &&
              !editing.value.nodes.some((node) => controlNode(node.type)) && (
                <Link
                  className="button button-secondary"
                  to={`/app/builder/${workflowId}/guided`}
                >
                  Open guided editor
                </Link>
              )}
            <button
              ref={fullscreenButton}
              type="button"
              className="button button-secondary graph-fullscreen-toggle"
              onClick={() => void toggle(() => setFloatingTool(null))}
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
      {metadata.data ? (
        <WorkflowEditorDetails
          workflow={metadata.data}
          fullscreen={fullscreen}
          busy={
            save.isPending ||
            publish.isPending ||
            applyGeneration.isPending ||
            !!activeAction
          }
        >
          {!fullscreen && workflowFields}
        </WorkflowEditorDetails>
      ) : (
        !fullscreen && workflowFields
      )}
      <div className="graph-draft-notices">
        {archived && <ArchivedWorkflowNotice />}
        <ErrorNotice
          error={
            localError ||
            pending.error ||
            create.error ||
            save.error ||
            publish.error
          }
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
          <p className="field-help">Select a node to add it to the workflow.</p>
          {!capabilities.executable_node_types?.includes("ai.analyze") && (
            <p className="field-help">
              AI Nodes require a model configured for workflow runs.
            </p>
          )}
          {editing.value.nodes.some((node) => !jsonWorkflowNode(node.type)) && (
            <p className="field-help">
              Use a new workflow to add Action and Connection Nodes.
            </p>
          )}
        </div>
        <div className="graph-palette-items">
          {canvasStepTypes.map((type) => (
            <button
              key={type}
              className="palette-node"
              type="button"
              disabled={
                graphLocked ||
                !available(type) ||
                editing.value.nodes.some(
                  (node) => !jsonWorkflowNode(node.type),
                ) ||
                editing.value.nodes.length >=
                  capabilities.limits.graph_max_nodes
              }
              draggable={
                !graphLocked &&
                available(type) &&
                !editing.value.nodes.some(
                  (node) => !jsonWorkflowNode(node.type),
                )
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
      <section
        id="graph-panel-ai"
        className="graph-ai panel"
        aria-labelledby="graph-ai-title"
        hidden={fullscreen && floatingTool !== "ai"}
        tabIndex={fullscreen ? -1 : undefined}
      >
        <h2 id="graph-ai-title">AI activity</h2>
        {canEdit && (
          <WorkflowGeneration
            key={workspace.id}
            workflowId={workflowId}
            draftToken={draft.data?.value.draft_edit_token ?? ""}
            unsavedDefinition={workflowId ? undefined : editing.value}
            disabled={graphLocked || (!!workflowId && dirty)}
            nodes={editing.value.nodes}
            ai={ai}
            onApply={async (job, source) => {
              await applyPlanningProposal(job, source);
              if (!workflowId) {
                setResetVersion((version) => version + 1);
                setSelectedId(null);
                setSelectedEdge(null);
              }
            }}
          />
        )}
        {ai.blocker && (
          <div
            className={ai.loading ? "notice" : "notice notice-error"}
            role={ai.loading ? "status" : "alert"}
          >
            <div>
              <strong>{ai.blocker}</strong>
            </div>
            {!ai.loading && (
              <Link
                className="button button-small button-secondary"
                to="/app/settings"
                target={workflowId ? undefined : "_blank"}
                rel={workflowId ? undefined : "noopener"}
              >
                Open AI settings
              </Link>
            )}
          </div>
        )}
        {!capabilities.features.custom_python && (
          <p className="field-help">
            Action Nodes require the Python runtime enabled for this app.
          </p>
        )}
        <div
          className="graph-ai-log"
          ref={activityLog}
          role="log"
          aria-label="Workflow AI activity"
        >
          {activity.length ? (
            <ol>
              {activity.map(({ label, message }, index) => (
                <li key={`${index}:${label}:${message}`}>
                  <strong>{label}</strong> {message}
                </li>
              ))}
            </ol>
          ) : (
            !ai.blocker && (
              <p className="field-help">
                Activity appears here as nodes are added, generated and checked.
              </p>
            )
          )}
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
                nodeTypes={canvasNodeTypes}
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
              {editing.value.policy.execution_profile === "dag.v1" ? (
                <div className="settings-row">
                  {(
                    [
                      ["max_parallel_steps", "Parallel steps per run", 8],
                      ["max_attempts", "Attempts for safe steps", 3],
                    ] as const
                  ).map(([field, label, maximum]) => (
                    <label key={field}>
                      {label}
                      <select
                        disabled={graphLocked}
                        value={editing.value.policy[field]}
                        onChange={(event) =>
                          commit([
                            {
                              op: "set_policy",
                              policy: {
                                ...editing.value.policy,
                                [field]: Number(event.target.value),
                              },
                            },
                          ])
                        }
                      >
                        {Array.from(
                          { length: maximum },
                          (_, index) => index + 1,
                        ).map((count) => (
                          <option key={count} value={count}>
                            {count}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
              ) : (
                <button
                  type="button"
                  className="button button-small button-secondary"
                  disabled={graphLocked}
                  onClick={() =>
                    commit([
                      {
                        op: "set_policy",
                        policy: {
                          ...editing.value.policy,
                          execution_profile: "dag.v1",
                          max_parallel_steps: 4,
                        },
                      },
                    ])
                  }
                >
                  Enable parallel paths
                </button>
              )}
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
                  {branchSource && (
                    <label>
                      Route
                      <select
                        value={chosenRoute}
                        disabled={graphLocked}
                        onChange={(event) => setSourcePort(event.target.value)}
                      >
                        {routes.map((route) => (
                          <option key={route.id} value={route.id}>
                            {route.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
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
                        connectionOperations(
                          editing.value,
                          sourceId,
                          targetId,
                          chosenRoute,
                          undefined,
                          editing.value.nodes.length <
                            capabilities.limits.graph_max_nodes
                            ? newStepId()
                            : undefined,
                        ),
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
                        {edge.label ? `→ ${edge.label} →` : "→"}{" "}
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
                Connect the same output to several steps to start parallel
                paths. A Join waits for their ends. Use a Merge Node for
                exclusive routes.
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
              {jsonWorkflowNode(selected.type) ? (
                <>
                  {jsonNode(selected.type) &&
                    (selected.id === editing.value.entry_node_id ||
                      branchEdge) && (
                      <label>
                        JSON input binding
                        <select
                          disabled={graphLocked}
                          value={
                            selected.inputs.value?.source === "input"
                              ? selected.inputs.value.pointer
                              : selected.inputs.value?.source === "node" &&
                                  selected.inputs.value.node_id ===
                                    branchInput?.id &&
                                  selected.inputs.value.pointer === "/value"
                                ? "previous"
                                : "current"
                          }
                          onChange={(event) =>
                            act(() =>
                              commit([
                                {
                                  op: "set_binding",
                                  node_id: selected.id,
                                  input_name: "value",
                                  binding:
                                    event.target.value === "previous" &&
                                    branchInput
                                      ? {
                                          source: "node",
                                          node_id: branchInput.id,
                                          pointer: "/value",
                                        }
                                      : {
                                          source: "input",
                                          pointer: event.target.value,
                                        },
                                },
                              ]),
                            )
                          }
                        >
                          <option value="current" disabled>
                            Current binding
                          </option>
                          {branchInput && (
                            <option value="previous">
                              Output from {branchInput.label}
                            </option>
                          )}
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
                  {selected.type !== "python.function" ? (
                    <button
                      type="button"
                      className="button button-secondary"
                      onClick={() => {
                        showPanel("canvas");
                        focusCanvasControls(selected.id);
                      }}
                    >
                      {selected.type === "ai.analyze"
                        ? "Open AI Node on canvas"
                        : controlNode(selected.type) ||
                            selected.type === fieldMappingNodeType
                          ? `Open ${selected.label} on canvas`
                          : "Open connector on canvas"}
                    </button>
                  ) : (
                    <PythonFunctionEditor
                      key={`${selected.id}:${resetVersion}:${selected.config.source}`}
                      node={selected}
                      workflowId={workflowId}
                      testSource={
                        canEdit && selected.id === testSource?.nodeId
                          ? testSource
                          : undefined
                      }
                      disabled={settingsLocked(selected.id)}
                      testDisabled={
                        !canEdit ||
                        (settingsDirty && settingsEditing !== selected.id)
                      }
                      editedSource={
                        codeEditing?.nodeId === selected.id
                          ? codeEditing.source
                          : undefined
                      }
                      onDirty={(invalid) => trackSettings(selected.id, invalid)}
                      onApply={(changes) => {
                        const current = editingRef.current?.value.nodes.find(
                          (node) => node.id === selected.id,
                        );
                        if (
                          !current ||
                          current.config.source !== selected.config.source
                        )
                          throw new Error(
                            "The Python source changed. Review the current source.",
                          );
                        commit([
                          {
                            op: "update_node_config",
                            node_id: selected.id,
                            changes,
                          },
                        ]);
                      }}
                      onShowCode={() => {
                        showPanel("canvas");
                        focusCanvasControls(selected.id, true);
                      }}
                    />
                  )}
                </>
              ) : null}
              <div className="graph-node-actions">
                <button
                  type="button"
                  className="button button-small button-secondary"
                  disabled={
                    graphLocked ||
                    editing.value.entry_node_id === selected.id ||
                    selected.type === mergeNodeType ||
                    selected.type === joinNodeType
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
                <div className="button-row">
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
                </div>
              </fieldset>
              {settingsDirty && (
                <p className="field-help">
                  Fix or discard the incomplete edit before saving or changing
                  the graph.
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
                key={resetVersion}
                schema={editing.value.input_schema}
                disabled={settingsLocked("workflow-input")}
                onDirty={(invalid) => trackSettings("workflow-input", invalid)}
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
                                pointer: editing.value.nodes.some(
                                  (node) =>
                                    node.id === event.target.value &&
                                    branchNode(node.type),
                                )
                                  ? "/selected_port"
                                  : "/value",
                              },
                            }
                          : {},
                      },
                    ]),
                  )
                }
              >
                <option value="">Choose result step</option>
                {orderedNodes(editing.value)
                  .filter((node) => commonResultStep(editing.value, node.id))
                  .map((node) => (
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
        </aside>
      </div>
      <section
        id="graph-panel-draft"
        className="panel graph-validation"
        aria-labelledby="graph-validation-heading"
        hidden={fullscreen && floatingTool !== "draft"}
        tabIndex={fullscreen ? -1 : undefined}
      >
        {fullscreen && (
          <div>
            <h2>Workflow details</h2>
            {workflowFields}
          </div>
        )}
        <h2 id="graph-validation-heading">Workflow validation</h2>
        {canEdit && previewDefinition && previewDefinition.nodes.length > 0 && (
          <DraftPreview
            key={editing.token}
            workflowId={
              dirty ||
              settingsDirty ||
              codeEditing ||
              activeAction ||
              conflict ||
              staleCommand
                ? ""
                : workflowId
            }
            token={editing.token}
            definition={previewDefinition}
            canRunWholeDraft
            disabled={hasFileSteps(previewDefinition)}
            hasPendingStepEdits={settingsDirty}
          />
        )}
        <div>
          <h3>Publication checks</h3>
          <p className="muted">
            {!workflowId
              ? "The server checks steps and inputs when you run a preview."
              : dirty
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
              !workflowId ||
              graphLocked ||
              dirty ||
              !validation.data?.publishable
            }
            onClick={() => publish.mutate()}
          >
            {publish.isPending ? "Publishing…" : "Publish saved draft"}
          </button>
          {workflowId && (
            <Link
              className="button button-secondary"
              to={`/app/workflows/${workflowId}`}
            >
              Open workflow and runs
            </Link>
          )}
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
