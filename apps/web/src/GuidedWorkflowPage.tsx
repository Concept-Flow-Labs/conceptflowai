import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import type { Connection, Edge, XYPosition } from "@xyflow/react";
import { useWorkspace } from "./App";
import {
  activeRun,
  commandIdentity,
  mutate,
  parseValidation,
  request,
  type CommandIdentity,
  type CreatedWorkflow,
  type Draft,
  type Revision,
  type Run,
  type Versioned,
} from "./api";
import { JsonInputForm, ValidationIssues } from "./FunctionFields";
import { emptyObjectSchema, isObject, valueIssues } from "./functionSchemas";
import {
  blankWorkflow,
  diffGraph,
  editorProjection,
  orderedNodes,
  type GraphOperation,
} from "./graph";
import {
  addNodeOperations,
  applyCanvasOperations,
  connectorConfigurationOperations,
  removeNodeOperations,
} from "./graphCommands";
import { GuidedAction } from "./GuidedAction";
import { GuidedCanvas, workflowNodeDragType } from "./GuidedCanvas";
import {
  GuidedConnector,
  safeEndpointText,
  type ConnectorDetails,
} from "./GuidedConnector";
import {
  connectorBodySchema,
  conversation,
  guidedConnectionOperations,
  hasWorkflowName,
  inputExample,
  nodeReady,
  withConversation,
  type ActionConversation,
} from "./guidedWorkflow";
import { ErrorNotice, Loading } from "./ui";
import { workflowPermissions, type WorkflowState } from "./workflowLifecycle";
import { useCommandScope } from "./useCommandScope";
import { useCanvasFullscreen } from "./useCanvasFullscreen";
import "./guidedWorkflow.css";

type StepType = "python.function" | "connector.operation";
type PreviewStep = {
  node_id: string;
  state: string;
  error_code: string | null;
};

function definitionOf(draft: Versioned<Draft>) {
  return draft.value.definition as WorkflowDefinition;
}

function connectorDraft(
  definition: WorkflowDefinition,
  id: string,
): ConnectorDetails {
  const drafts = definition.ui?.guided_connectors;
  const value = isObject(drafts) ? drafts[id] : undefined;
  return isObject(value) &&
    typeof value.url === "string" &&
    typeof value.account === "string"
    ? { url: value.url, account: value.account }
    : { url: "", account: "" };
}

export function GuidedWorkflowPage() {
  const { workflowId } = useParams();
  const { workspace, setWorkspace } = useWorkspace();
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
  const workspaceId = metadata.data?.workspace_id;
  useEffect(() => {
    if (workspaceId && workspaceId !== workspace.id) setWorkspace(workspaceId);
  }, [workspaceId, workspace.id, setWorkspace]);
  if (workflowId) {
    if (metadata.error || draft.error)
      return <ErrorNotice error={metadata.error || draft.error} />;
    if (!metadata.data || !draft.data || workspaceId !== workspace.id)
      return <Loading label="Opening draft…" />;
    if (!workflowPermissions(workspace.role, metadata.data).canEdit)
      return <p role="alert">This workflow is read-only.</p>;
  } else if (!["owner", "admin", "builder"].includes(workspace.role)) {
    return <p role="alert">Your role cannot create workflows.</p>;
  }
  return <GuidedWorkflowEditor initial={draft.data} />;
}

function GuidedWorkflowEditor({ initial }: { initial?: Versioned<Draft> }) {
  const { workspace, session, capabilities } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const { fullscreen, container, button, toggle } = useCanvasFullscreen();
  const [definition, setDefinition] = useState<WorkflowDefinition>(() =>
    initial
      ? definitionOf(initial)
      : {
          ...blankWorkflow("wf_new", "Untitled workflow"),
          ui: { guided_builder: true },
        },
  );
  const [name, setName] = useState(initial ? definitionOf(initial).name : "");
  const [saved, setSaved] = useState(initial);
  const savedRef = useRef(initial);
  const [selectedId, select] = useState<string | null>(() =>
    initial
      ? (orderedNodes(definitionOf(initial)).find(
          (node) => !nodeReady(definitionOf(initial), node),
        )?.id ?? null)
      : null,
  );
  const [connector, setConnector] = useState<ConnectorDetails>(() =>
    selectedId
      ? connectorDraft(definition, selectedId)
      : { url: "", account: "" },
  );
  const [activity, setActivity] = useState<string[]>([]);
  const [canvasError, setCanvasError] = useState<unknown>(null);
  const [fromId, setFromId] = useState("");
  const [toId, setToId] = useState("");
  const [inputs, setInputs] = useState<Record<string, unknown>>({});
  const [showInputs, setShowInputs] = useState(false);
  const [runId, setRunId] = useState<string>();
  const createKey = useRef<CommandIdentity | null>(null);
  const publishKey = useRef<CommandIdentity | null>(null);
  const runKey = useRef<CommandIdentity | null>(null);
  const selected = definition.nodes.find((node) => node.id === selectedId);
  const nodes = orderedNodes(definition);
  const dirty = !saved || definition !== definitionOf(saved);
  const readyNodes =
    nodes.length > 0 && nodes.every((node) => nodeReady(definition, node));
  const token = saved?.value.draft_edit_token;
  const workflowId = saved?.value.workflow_id;

  function log(message: string) {
    setActivity((previous) => [...previous.slice(-11), message]);
  }

  function update(value: WorkflowDefinition) {
    setCanvasError(null);
    setDefinition(value);
    setRunId(undefined);
    setShowInputs(false);
    setInputs({});
    runKey.current = null;
    run.reset();
  }

  const save = useMutation({
    mutationFn: async (value: WorkflowDefinition) => {
      const isCurrent = capture();
      const current = savedRef.current;
      const workflowName =
        name.trim() || (current ? definitionOf(current).name : "");
      const next = { ...value, name: workflowName || "Untitled workflow" };
      if (current) {
        const patch = diffGraph(definitionOf(current), next);
        if (!patch.operations.length) return current;
        const result = await mutate<Draft>(
          `/api/v1/workflows/${current.value.workflow_id}/draft`,
          session.csrf_token,
          patch,
          {
            method: "PATCH",
            token: current.etag ?? `"${current.value.draft_edit_token}"`,
          },
        );
        savedRef.current = result;
        return result;
      }
      const body = {
        ...(workflowName && { name: workflowName }),
        definition: next,
      };
      createKey.current = commandIdentity(
        createKey.current,
        JSON.stringify(body),
      );
      const result = await mutate<CreatedWorkflow>(
        `/api/v1/workspaces/${workspace.id}/workflows`,
        session.csrf_token,
        body,
        { key: createKey.current.key },
      );
      const created: Versioned<Draft> = {
        value: result.value.draft,
        etag: result.etag,
      };
      savedRef.current = created;
      client.setQueryData(
        ["workflow", created.value.workflow_id],
        result.value.workflow,
      );
      client.setQueryData(["draft", created.value.workflow_id], created);
      if (isCurrent())
        navigate(`/app/builder/${created.value.workflow_id}`, {
          replace: true,
        });
      return created;
    },
    onSuccess: (result) => {
      setSaved(result);
      setDefinition(definitionOf(result));
      setName(definitionOf(result).name);
      client.setQueryData(["draft", result.value.workflow_id], result);
      void client.invalidateQueries({ queryKey: ["library", workspace.id] });
      void client.invalidateQueries({
        queryKey: ["workflow", result.value.workflow_id],
      });
    },
  });
  const validation = useQuery({
    queryKey: ["guided-validation", workflowId, token],
    enabled: readyNodes && !dirty && !!token,
    queryFn: async () => {
      const { value } = await mutate<unknown>(
        `/api/v1/workflows/${workflowId}/validate`,
        session.csrf_token,
      );
      return {
        ...parseValidation(value),
        token: isObject(value) ? value.draft_edit_token : undefined,
      };
    },
  });
  const ready =
    readyNodes &&
    !dirty &&
    validation.data?.publishable === true &&
    validation.data.token === token &&
    !validation.error;
  const runStatus = useQuery({
    queryKey: ["guided-run", runId],
    enabled: !!runId,
    queryFn: async () => (await request<Run>(`/api/v1/runs/${runId}`)).value,
    refetchInterval: ({ state }) =>
      !state.data || activeRun(state.data.state) ? 950 : false,
  });
  const runSteps = useQuery({
    queryKey: ["guided-run-steps", runId, runStatus.data?.state_version],
    enabled: !!runId && !!runStatus.data,
    queryFn: async () =>
      (await request<PreviewStep[]>(`/api/v1/runs/${runId}/steps`)).value,
    refetchInterval:
      runStatus.data && activeRun(runStatus.data.state) ? 1000 : false,
  });
  const run = useMutation({
    mutationFn: async () => {
      if (!ready || !workflowId || !token)
        throw new Error("Complete workflow validation first.");
      const body = { inputs };
      runKey.current = commandIdentity(
        runKey.current,
        JSON.stringify([token, body]),
      );
      return mutate<Run>(
        `/api/v1/workflows/${workflowId}/preview-run`,
        session.csrf_token,
        body,
        { token: `"${token}"`, key: runKey.current.key },
      );
    },
    onSuccess: ({ value }) => {
      runKey.current = null;
      client.setQueryData(["guided-run", value.id], value);
      setRunId(value.id);
      log("Started the draft run.");
    },
  });
  const publish = useMutation({
    mutationFn: async () => {
      if (!ready || !hasWorkflowName(name))
        throw new Error("Enter a workflow name before publishing.");
      const current = await save.mutateAsync(definition);
      publishKey.current = commandIdentity(
        publishKey.current,
        current.value.draft_edit_token,
      );
      const isCurrent = capture();
      const { value } = await mutate<Revision>(
        `/api/v1/workflows/${current.value.workflow_id}/publish`,
        session.csrf_token,
        undefined,
        {
          token: current.etag ?? `"${current.value.draft_edit_token}"`,
          key: publishKey.current.key,
        },
      );
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      void client.invalidateQueries({ queryKey: ["library", workspace.id] });
      void client.invalidateQueries({
        queryKey: ["workflow", value.workflow_id],
      });
      void client.invalidateQueries({ queryKey: ["draft", value.workflow_id] });
      if (isCurrent()) navigate(`/app/workflows/${value.workflow_id}`);
    },
  });

  const busy = save.isPending || publish.isPending || run.isPending;
  const running = !!runStatus.data && activeRun(runStatus.data.state);
  const runFailed =
    !!runStatus.data && !running && runStatus.data.state !== "SUCCEEDED";
  const inputIssues = valueIssues(definition.input_schema, inputs);
  const example = inputExample(definition.input_schema);
  const requiresInput =
    isObject(definition.input_schema.properties) &&
    Object.keys(definition.input_schema.properties).length > 0;

  function canAdd(type: StepType) {
    return (
      !busy &&
      !running &&
      (!nodes.length || readyNodes) &&
      nodes.length < capabilities.limits.graph_max_nodes &&
      (type === "connector.operation"
        ? capabilities.features.connectors
        : capabilities.features.custom_python)
    );
  }

  function add(type: StepType, position?: XYPosition) {
    if (!canAdd(type)) return;
    const id = `step_${crypto.randomUUID().replaceAll("-", "")}`;
    update(
      applyCanvasOperations(
        definition,
        addNodeOperations(definition, type, id, position),
      ),
    );
    setConnector({ url: "", account: "" });
    select(id);
    log(
      type === "python.function"
        ? "Action added. Waiting for requirements."
        : "Connector added. Waiting for an account and URL.",
    );
  }

  function connect(link: Edge | Connection) {
    return applyCanvasOperations(
      definition,
      guidedConnectionOperations(definition, link),
    );
  }

  function applyConnection(link: Connection) {
    try {
      update(connect(link));
    } catch (error) {
      setCanvasError(error);
    }
  }

  function selectCanvasNode(id: string | null) {
    if (busy || running || id === selectedId || id?.startsWith("schema_"))
      return;
    select(id);
    if (id) setConnector(connectorDraft(definition, id));
  }

  function remove(id: string) {
    const next = applyCanvasOperations(
      definition,
      removeNodeOperations(definition, id),
    );
    const current = next.ui ?? {};
    // Keep only setup information for steps that remain in the workflow.
    const retained = Object.fromEntries(
      ["guided_actions", "guided_connectors"].map((key) => [
        key,
        isObject(current[key])
          ? Object.fromEntries(
              Object.entries(current[key]).filter(([nodeId]) => nodeId !== id),
            )
          : {},
      ]),
    );
    update({ ...next, ui: { ...current, ...retained } });
    if (selectedId === id) select(null);
  }

  function editConversation(value: ActionConversation) {
    if (!selected) return;
    setDefinition((current) => withConversation(current, selected.id, value));
  }

  function generated(operations: GraphOperation[]) {
    if (!selected) return;
    update(
      withConversation(
        applyCanvasOperations(definition, operations),
        selected.id,
        {
          requirements: conversation(definition, selected.id).requirements,
          phase: "test",
        },
      ),
    );
  }

  async function saveNode(
    operations: GraphOperation[],
    activityMessage: string,
  ) {
    const next = applyCanvasOperations(definition, operations);
    await save.mutateAsync(next);
    select(null);
    setRunId(undefined);
    log(activityMessage);
  }

  function connectorChanges(value: ConnectorDetails) {
    setConnector(value);
    if (!selected) return;
    update({
      ...definition,
      ui: {
        ...definition.ui,
        guided_connectors: {
          ...(isObject(definition.ui?.guided_connectors) &&
            definition.ui.guided_connectors),
          [selected.id]: { ...value, url: safeEndpointText(value.url) },
        },
      },
    });
  }

  function saveConnector(path: string, account: string) {
    if (!selected) return;
    const operations = connectorConfigurationOperations(
      definition,
      selected.id,
      {
        operation_id: "http.get_json",
        input_schema: {
          ...emptyObjectSchema,
          properties: {
            path: { type: "string", minLength: 1, maxLength: 2048 },
          },
          required: ["path"],
        },
        output_schema: connectorBodySchema,
        result_pointer: "/body_json",
      },
      account,
    );
    operations.push({
      op: "set_binding",
      node_id: selected.id,
      input_name: "value",
      binding: {
        source: "literal",
        value: { path },
      },
    });
    void saveNode(
      operations,
      "Saved the connector. Its account and URL will be checked before a run.",
    ).catch(() => {});
  }

  return (
    <div
      ref={container}
      className={`guided-builder${fullscreen ? " guided-builder-fullscreen" : ""}`}
    >
      <header className="guided-header">
        <div>
          <h1>Workflow builder</h1>
          <label htmlFor="guided-workflow-name">Workflow name</label>
          <input
            id="guided-workflow-name"
            maxLength={200}
            value={name}
            disabled={busy}
            onChange={(event) => setName(event.target.value)}
            placeholder="Name before publishing"
          />
        </div>
        <div className="heading-actions">
          <button
            className="button button-secondary"
            disabled={busy}
            onClick={() => save.mutate(definition)}
          >
            {save.isPending ? "Saving…" : "Save draft"}
          </button>
          <button
            ref={button}
            className="button button-secondary"
            type="button"
            onClick={() => void toggle()}
          >
            {fullscreen ? "Exit full screen" : "Full screen"}
          </button>
        </div>
      </header>
      <ErrorNotice error={save.error || publish.error} />
      <div className="guided-columns">
        <section
          aria-label="Workflow steps and controls"
          className="panel guided-main"
        >
          {!selected && (
            <div className="heading-actions" aria-label="Add node">
              {(
                [
                  ["connector.operation", "Add connector node"],
                  ["python.function", "Add Action Node"],
                ] as const
              ).map(([type, label]) => (
                <button
                  className="button button-secondary"
                  key={type}
                  disabled={!canAdd(type)}
                  draggable={canAdd(type)}
                  onDragStart={(event) => {
                    event.dataTransfer.setData(workflowNodeDragType, type);
                    event.dataTransfer.effectAllowed = "copy";
                  }}
                  onClick={() => add(type)}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
          <GuidedCanvas
            definition={definition}
            selectedId={selectedId}
            disabled={busy || running}
            fullscreen={fullscreen}
            onSelect={selectCanvasNode}
            onRemove={remove}
            onConnect={applyConnection}
            acceptConnection={(link) => {
              try {
                connect(link);
                return true;
              } catch {
                return false;
              }
            }}
            onDisconnect={(id) => {
              const edge = editorProjection(definition).edges.find(
                (item) => item.id === id,
              );
              if (edge)
                update(
                  applyCanvasOperations(definition, [
                    {
                      op: "disconnect_control",
                      from_node_id: edge.source,
                      to_node_id: edge.target,
                      port: "success",
                    },
                  ]),
                );
            }}
            onDropNode={(type, position) => {
              if (type === "connector.operation" || type === "python.function")
                add(type, position);
            }}
            onMove={(positions) => {
              setDefinition((current) => ({
                ...current,
                ui: {
                  ...current.ui,
                  positions: {
                    ...(isObject(current.ui?.positions) &&
                      current.ui.positions),
                    ...positions,
                  },
                },
              }));
            }}
          />
          {nodes.length > 0 && (
            <details>
              <summary>Step list</summary>
              <ol className="graph-accessible-list">
                {nodes
                  .filter((node) => !node.id.startsWith("schema_"))
                  .map((node) => (
                    <li key={node.id}>
                      <button
                        type="button"
                        aria-pressed={node.id === selectedId}
                        disabled={busy || running}
                        onClick={() => selectCanvasNode(node.id)}
                      >
                        {node.label}
                      </button>
                    </li>
                  ))}
              </ol>
              {nodes.length > 1 && (
                <form
                  className="graph-connect-row"
                  aria-label="Connect steps"
                  onSubmit={(event) => {
                    event.preventDefault();
                    applyConnection({
                      source: fromId,
                      target: toId,
                      sourceHandle: null,
                      targetHandle: null,
                    });
                  }}
                >
                  <label>
                    From step
                    <select
                      value={fromId}
                      onChange={(event) => setFromId(event.target.value)}
                    >
                      <option value="">Select a step</option>
                      {nodes.map((node) => (
                        <option key={node.id} value={node.id}>
                          {node.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    To step
                    <select
                      value={toId}
                      onChange={(event) => setToId(event.target.value)}
                    >
                      <option value="">Select a step</option>
                      {nodes.map((node) => (
                        <option key={node.id} value={node.id}>
                          {node.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button
                    className="button button-secondary"
                    disabled={busy || running || !fromId || !toId}
                  >
                    Connect
                  </button>
                </form>
              )}
            </details>
          )}
          {selected?.type === "python.function" && (
            <GuidedAction
              key={selected.id}
              node={selected}
              conversation={conversation(definition, selected.id)}
              disabled={busy}
              persist={() => save.mutateAsync(definition)}
              onConversation={editConversation}
              onGenerated={generated}
              onActivity={log}
              onSave={(hash) =>
                saveNode(
                  [
                    {
                      op: "update_node_config",
                      node_id: selected.id,
                      changes: { approved_source_hash: hash },
                    },
                  ],
                  "Saved the tested Action.",
                )
              }
            />
          )}
          {selected?.type === "connector.operation" && (
            <GuidedConnector
              key={selected.id}
              disabled={busy}
              value={connector}
              onChange={connectorChanges}
              onSave={saveConnector}
            />
          )}
          {!selected && (
            <>
              {ready && (
                <form
                  className="guided-run"
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (!showInputs && requiresInput) setShowInputs(true);
                    else if (!inputIssues.length) run.mutate();
                  }}
                >
                  {showInputs && (
                    <JsonInputForm
                      schema={definition.input_schema}
                      value={inputs}
                      disabled={busy || running}
                      onChange={(value) => {
                        setInputs(value);
                        run.reset();
                      }}
                    />
                  )}
                  {showInputs && !!inputIssues.length && example && (
                    <details open>
                      <summary>Example input</summary>
                      <pre>{example}</pre>
                    </details>
                  )}
                  <div className="heading-actions">
                    <button
                      className="button"
                      disabled={
                        busy || running || (showInputs && !!inputIssues.length)
                      }
                    >
                      {running || run.isPending ? "Running…" : "Run Workflow"}
                    </button>
                    {!runFailed && !run.error && (
                      <button
                        type="button"
                        className="button button-secondary"
                        disabled={busy || running || !hasWorkflowName(name)}
                        onClick={() => publish.mutate()}
                      >
                        {publish.isPending ? "Publishing…" : "Save and publish"}
                      </button>
                    )}
                  </div>
                  {!hasWorkflowName(name) && (
                    <p className="field-help">
                      Enter a workflow name before publishing.
                    </p>
                  )}
                  <ErrorNotice
                    error={run.error || runStatus.error || runSteps.error}
                  />
                  {runStatus.data?.state === "SUCCEEDED" && (
                    <>
                      <h2>Run output</h2>
                      <pre>
                        {JSON.stringify(
                          runStatus.data.outputs?.result,
                          null,
                          2,
                        )}
                      </pre>
                    </>
                  )}
                </form>
              )}
            </>
          )}
        </section>
        <aside className="panel guided-bot" aria-labelledby="guided-bot-title">
          <h2 id="guided-bot-title">Concept Flow AI Bot</h2>
          <ErrorNotice error={canvasError} />
          <p role="status">
            {ready
              ? "Workflow validation passed."
              : validation.isFetching
                ? "Checking the workflow…"
                : !nodes.length
                  ? "Waiting for the first node."
                  : !readyNodes
                    ? "Waiting for node setup."
                    : dirty
                      ? "Waiting for the draft to save."
                      : "Review workflow validation."}
          </p>
          {!dirty && (
            <ValidationIssues
              issues={(validation.data?.issues ?? []).map((issue) => ({
                ...issue,
                path: issue.path ?? "/workflow",
              }))}
            />
          )}
          <ErrorNotice error={validation.error} />
          {activity.length > 0 && (
            <ol className="guided-activity" role="log">
              {activity.map((message, index) => (
                <li key={`${index}:${message}`}>{message}</li>
              ))}
            </ol>
          )}
          {runStatus.data && (
            <p role="status">
              Draft run {runStatus.data.state.toLowerCase()}
              {runStatus.data.error_code
                ? ` (${runStatus.data.error_code})`
                : ""}
              .
            </p>
          )}
          {runSteps.data?.length ? (
            <ol className="guided-activity" aria-label="Run steps">
              {runSteps.data.map((step) => (
                <li key={step.node_id}>
                  {nodes.find((node) => node.id === step.node_id)?.label ??
                    step.node_id}
                  : {step.state.toLowerCase()}
                  {step.error_code && ` (${step.error_code})`}
                </li>
              ))}
            </ol>
          ) : null}
        </aside>
      </div>
    </div>
  );
}
