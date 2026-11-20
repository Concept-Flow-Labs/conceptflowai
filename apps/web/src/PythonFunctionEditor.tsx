import { useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  commandIdentity,
  mutate,
  request,
  sha256,
  type CommandIdentity,
} from "./api";
import type { WorkflowNode } from "./graph";
import { SchemaEditor, ValidationIssues } from "./FunctionFields";
import {
  isObject,
  parseJson,
  schemaValid,
  type FunctionCheck,
} from "./functionSchemas";
import {
  planningActive,
  planningCanApply,
  planningQuestionsReady,
  type PlanningJob,
  type PlanningProvider,
} from "./planning";
import { ClarificationForm } from "./PlanningViews";
import { useCommandScope } from "./useCommandScope";
import { functionGenerationCommand, reviewedSourceHash } from "./functionRuns";
import { ErrorNotice, Status } from "./ui";

function selectedOrOnly<T extends { id: string }>(
  options: readonly T[],
  selected: string,
) {
  return options.length === 1
    ? options[0]
    : options.find((option) => option.id === selected);
}

export function PythonFunctionEditor({
  node,
  workflowId,
  draftToken,
  saved,
  disabled,
  onApply,
  onDirty,
  onGeneratedApply,
}: {
  node: WorkflowNode;
  workflowId: string;
  draftToken: string;
  saved: boolean;
  disabled: boolean;
  onApply: (changes: Record<string, unknown>) => void;
  onDirty: (dirty: boolean) => void;
  onGeneratedApply: () => Promise<void>;
}) {
  const { session, workspace, capabilities } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const [source, setSource] = useState(String(node.config.source ?? ""));
  const [input, setInput] = useState(
    JSON.stringify(node.config.input_schema, null, 2),
  );
  const [output, setOutput] = useState(
    JSON.stringify(node.config.output_schema, null, 2),
  );
  const sourceRef = useRef(source);
  sourceRef.current = source;
  const [approved, setApproved] = useState(
    String(node.config.approved_source_hash ?? ""),
  );
  const [dirty, setDirty] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [testInputs, setTestInputs] = useState("{}");
  const [prompt, setPrompt] = useState("");
  const [selection, setSelection] = useState({ provider: "", model: "" });
  const [consent, setConsent] = useState("");
  const [jobId, setJobId] = useState("");
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const clarificationIdentity = useRef<CommandIdentity | null>(null);
  const identity = useRef<CommandIdentity | null>(null);
  const providers = useQuery({
    queryKey: ["planning-providers", workspace.id],
    enabled: capabilities.features.ai_planning,
    queryFn: async () =>
      (
        await request<PlanningProvider[]>(
          `/api/v1/planning/providers?workspace_id=${workspace.id}`,
        )
      ).value,
  });
  const availableProviders =
    (capabilities.features.ai_planning && providers.data) || [];
  const provider = selectedOrOnly(availableProviders, selection.provider);
  const models = provider?.models ?? [];
  const model = selectedOrOnly(
    models,
    selection.provider === provider?.id ? selection.model : "",
  );
  const contextKey = JSON.stringify([
    workflowId,
    node.id,
    draftToken,
    prompt,
    provider?.id,
    model?.id,
    input,
    output,
  ]);
  const job = useQuery({
    queryKey: ["python-generation", jobId],
    enabled: !!jobId,
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 1500
        : false,
  });
  function config() {
    const inputSchema = parseJson(input),
      outputSchema = parseJson(output);
    if (!schemaValid(inputSchema) || !schemaValid(outputSchema))
      throw new Error(
        "Declare valid input and output schemas before applying or testing.",
      );
    if (!source.trim() || new TextEncoder().encode(source).length > 65536)
      throw new Error(
        "Use function source within 64 KiB, defining main(inputs).",
      );
    return {
      source,
      input_schema: inputSchema,
      output_schema: outputSchema,
      approved_source_hash: approved,
    };
  }
  function change(action: () => void, sourceChanged = false) {
    action();
    setDirty(true);
    onDirty(true);
    setError(null);
    test.reset();
    if (sourceChanged) {
      setApproved("");
      setReviewed(false);
    }
  }
  const test = useMutation({
    mutationFn: async () => {
      const value = config();
      const inputs = parseJson(testInputs);
      return (
        await mutate<FunctionCheck>(
          `/api/v1/workflows/${workflowId}/functions/${node.id}/test`,
          session.csrf_token,
          { config: value, inputs },
        )
      ).value;
    },
  });
  const generate = useMutation({
    mutationFn: async () => {
      if (!saved || dirty || !provider || !model || !prompt.trim())
        throw new Error(
          "Save this function and choose a model before generation.",
        );
      if (provider.external_processing && consent !== contextKey)
        throw new Error(
          "Review the exact generation context and allow external processing.",
        );
      const isCurrent = capture();
      const body = functionGenerationCommand({
        nodeId: node.id,
        workflowId,
        draftToken,
        provider: provider.id,
        model: model.id,
        prompt,
        allowExternalProcessing:
          provider.external_processing && consent === contextKey,
      });
      identity.current = commandIdentity(
        jobId && job.data && !planningActive(job.data.value.state)
          ? null
          : identity.current,
        JSON.stringify(body),
      );
      const value = (
        await mutate<PlanningJob>(
          `/api/v1/workspaces/${workspace.id}/planning/jobs`,
          session.csrf_token,
          body,
          { key: identity.current.key },
        )
      ).value;
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      if (isCurrent()) setJobId(value.id);
    },
  });
  const apply = useMutation({
    mutationFn: async () => {
      const current = job.data;
      if (!saved || dirty || !current || !planningCanApply(current.value))
        throw new Error(
          "Review a current successful proposal before applying.",
        );
      await mutate(
        `/api/v1/planning/jobs/${current.value.id}/apply`,
        session.csrf_token,
        { result_hash: current.value.result_hash },
        { token: current.etag ?? `"${current.value.state_version}"` },
      );
      await onGeneratedApply();
    },
  });
  const cancel = useMutation({
    mutationFn: async () => {
      const current = job.data;
      if (!current || !planningActive(current.value.state)) return;
      await mutate(
        `/api/v1/planning/jobs/${current.value.id}/cancel`,
        session.csrf_token,
        undefined,
        { token: current.etag ?? `"${current.value.state_version}"` },
      );
      await job.refetch();
    },
  });
  const clarify = useMutation({
    mutationFn: async () => {
      const questions = job.data?.value.result?.questions ?? [];
      if (!saved || dirty || !planningQuestionsReady(questions, answers))
        throw new Error(
          "Save the current function and answer the required questions before continuing.",
        );
      const isCurrent = capture();
      const body = {
        answers: questions
          .filter((question) => !!answers[question.id]?.trim())
          .map((question) => ({
            question_id: question.id,
            value: answers[question.id],
          })),
      };
      clarificationIdentity.current = commandIdentity(
        clarificationIdentity.current,
        JSON.stringify([jobId, body]),
      );
      const next = (
        await mutate<PlanningJob>(
          `/api/v1/planning/jobs/${jobId}/clarify`,
          session.csrf_token,
          body,
          { key: clarificationIdentity.current.key },
        )
      ).value;
      return { next, isCurrent };
    },
    onSuccess: ({ next, isCurrent }) => {
      if (isCurrent()) {
        setJobId(next.id);
        setAnswers({});
      }
    },
  });
  const proposed = job.data?.value.result?.proposal?.definition;
  const proposedNode =
    isObject(proposed) && Array.isArray(proposed.nodes)
      ? (proposed.nodes.find(
          (item: unknown) => isObject(item) && item.id === node.id,
        ) as Record<string, unknown> | undefined)
      : undefined;
  const proposedSource =
    proposedNode &&
    isObject(proposedNode.config) &&
    typeof proposedNode.config.source === "string"
      ? proposedNode.config.source
      : null;
  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      onApply(config());
      setDirty(false);
      onDirty(false);
      setError(null);
    } catch (failure) {
      setError(failure);
    }
  }
  async function approve() {
    if (!reviewed) return;
    try {
      const hash = await reviewedSourceHash(
        source,
        () => sourceRef.current,
        (value) => sha256(new Blob([value])),
      );
      if (hash === null) return;
      setApproved(hash);
      setDirty(true);
      onDirty(true);
      setError(null);
    } catch (failure) {
      setError(failure);
    }
  }
  return (
    <div className="node-config-form">
      <form onSubmit={(event) => void submit(event)}>
        <fieldset disabled={disabled}>
          <legend>Python function</legend>
          <p className="field-help">
            Define main(inputs) returning JSON. Runs use an isolated runner with
            no network or credentials; authoring works while the runner is
            unavailable. Libraries must already be installed in its approved
            image.
          </p>
          <SchemaEditor
            id={`function-input-${node.id}`}
            label="Function input schema"
            text={input}
            disabled={disabled}
            onChange={(text) => change(() => setInput(text))}
          />
          <SchemaEditor
            id={`function-output-${node.id}`}
            label="Function output schema"
            text={output}
            disabled={disabled}
            onChange={(text) => change(() => setOutput(text))}
          />
          <details open={!approved}>
            <summary>Advanced: source and explicit review</summary>
            <label htmlFor={`function-source-${node.id}`}>Python source</label>
            <textarea
              id={`function-source-${node.id}`}
              className="mono"
              rows={12}
              value={source}
              spellCheck={false}
              onChange={(event) =>
                change(() => setSource(event.target.value), true)
              }
            />
            <label>
              <input
                type="checkbox"
                checked={reviewed}
                onChange={(event) => setReviewed(event.target.checked)}
              />
              I reviewed this exact source, its calculations and declared
              inputs/outputs.
            </label>
            <button
              type="button"
              className="button button-secondary"
              disabled={!reviewed || !source.trim()}
              onClick={() => void approve()}
            >
              Approve reviewed source
            </button>
            <p className="field-help">
              {approved
                ? `Approval recorded: ${approved.slice(0, 12)}… The server verifies this exact source hash before publication. Apply settings and save the draft.`
                : "Source is not approved. Generation never grants approval; source edits clear it."}
            </p>
          </details>
          <button className="button" disabled={!dirty}>
            Apply function settings
          </button>
        </fieldset>
      </form>
      <ErrorNotice error={error} />
      <section aria-label="Test function">
        <label htmlFor={`function-test-${node.id}`}>
          Test input (JSON value)
        </label>
        <textarea
          id={`function-test-${node.id}`}
          className="mono"
          rows={4}
          disabled={disabled}
          value={testInputs}
          onChange={(event) => {
            setTestInputs(event.target.value);
            test.reset();
          }}
        />
        <button
          type="button"
          className="button button-secondary"
          disabled={disabled || !saved || test.isPending}
          onClick={() => test.mutate()}
        >
          {test.isPending ? "Testing in isolation…" : "Test function"}
        </button>
        {!saved && (
          <p className="field-help">
            Save the node before testing or generating code.
          </p>
        )}
        <ErrorNotice error={test.error} />
        {test.data && (
          <>
            <ValidationIssues
              issues={test.data.issues}
              count={test.data.issue_count}
            />
            {test.data.valid && (
              <>
                <p className="success-text">Test passed for these inputs.</p>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {JSON.stringify(test.data.output, null, 2)}
                </pre>
              </>
            )}
          </>
        )}
      </section>
      <section aria-label="Generate function">
        <h3>Describe this function</h3>
        <label htmlFor={`function-prompt-${node.id}`}>
          What should this function do?
        </label>
        <textarea
          id={`function-prompt-${node.id}`}
          value={prompt}
          rows={3}
          maxLength={6000}
          disabled={disabled}
          onChange={(event) => setPrompt(event.target.value)}
        />
        <label>
          Provider
          <select
            disabled={disabled || !availableProviders.length}
            value={provider?.id ?? ""}
            onChange={(event) => {
              setSelection({ provider: event.target.value, model: "" });
              setConsent("");
            }}
          >
            {availableProviders.length !== 1 && (
              <option value="">
                {availableProviders.length
                  ? "Choose configured provider"
                  : providers.isFetching
                    ? "Loading providers…"
                    : "No available provider"}
              </option>
            )}
            {availableProviders.map((value) => (
              <option key={value.id} value={value.id}>
                {value.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Model
          <select
            disabled={disabled || !models.length}
            value={model?.id ?? ""}
            onChange={(event) => {
              if (!provider) return;
              setSelection({
                provider: provider.id,
                model: event.target.value,
              });
              setConsent("");
            }}
          >
            {models.length !== 1 && <option value="">Choose model</option>}
            {models.map((value) => (
              <option key={value.id} value={value.id}>
                {value.label}
              </option>
            ))}
          </select>
        </label>
        <p className="field-help">
          Only this description and the saved function's declared schemas are
          sent. Save changes first. Generated code is a proposal requiring
          review.
        </p>
        {provider?.external_processing && (
          <label>
            <input
              type="checkbox"
              checked={consent === contextKey}
              disabled={disabled}
              onChange={(event) =>
                setConsent(event.target.checked ? contextKey : "")
              }
            />
            Allow this provider to process the displayed description and saved
            schemas.
          </label>
        )}
        <button
          type="button"
          className="button button-secondary"
          disabled={
            disabled ||
            !saved ||
            dirty ||
            !provider ||
            !model ||
            !prompt.trim() ||
            generate.isPending ||
            (!!jobId &&
              (job.isPending ||
                (!!job.data && planningActive(job.data.value.state)))) ||
            (provider.external_processing && consent !== contextKey)
          }
          onClick={() => generate.mutate()}
        >
          Generate source proposal
        </button>
        {!capabilities.features.ai_planning && (
          <p className="field-help">
            Configure an AI provider and restart the app to generate a function.
            You can also write and review source directly.
          </p>
        )}
        {capabilities.features.ai_planning &&
          providers.isSuccess &&
          !availableProviders.length && (
            <p className="field-help">
              No AI provider is available to this workspace. Check the
              workspace’s provider policy.
            </p>
          )}
        <ErrorNotice
          error={
            providers.error ||
            generate.error ||
            job.error ||
            apply.error ||
            cancel.error ||
            clarify.error
          }
        />
        {job.data && (
          <>
            <Status state={job.data.value.state} />
            {planningActive(job.data.value.state) && (
              <button
                type="button"
                className="button button-small button-secondary"
                disabled={disabled || cancel.isPending}
                onClick={() => cancel.mutate()}
              >
                Cancel generation
              </button>
            )}
            {job.data.value.error_code && (
              <p role="alert">
                Generation could not complete: {job.data.value.error_code}.
                Review configuration or usage before starting another job.
              </p>
            )}
            <p>{job.data.value.result?.summary}</p>
            {job.data.value.result?.kind === "clarification" && (
              <ClarificationForm
                questions={job.data.value.result.questions}
                answers={answers}
                disabled={disabled || dirty || !saved || clarify.isPending}
                ready={planningQuestionsReady(
                  job.data.value.result.questions,
                  answers,
                )}
                onChange={(id, value) =>
                  setAnswers({ ...answers, [id]: value })
                }
                onSubmit={(event) => {
                  event.preventDefault();
                  clarify.mutate();
                }}
                provider={job.data.value.provider}
                model={job.data.value.model}
              />
            )}
            {job.data.value.result?.blockers.map((blocker, index) => (
              <p key={index} role="alert">
                {blocker}
              </p>
            ))}
            {proposedSource !== null && (
              <>
                <label htmlFor={`proposed-source-${node.id}`}>
                  Proposed source (not approved)
                </label>
                <textarea
                  id={`proposed-source-${node.id}`}
                  className="mono"
                  rows={10}
                  readOnly
                  value={proposedSource}
                />
                <button
                  type="button"
                  className="button button-secondary"
                  disabled={
                    disabled ||
                    dirty ||
                    !saved ||
                    !planningCanApply(job.data.value) ||
                    apply.isPending
                  }
                  onClick={() => apply.mutate()}
                >
                  Apply source proposal to saved draft
                </button>
              </>
            )}
          </>
        )}
      </section>
    </div>
  );
}
