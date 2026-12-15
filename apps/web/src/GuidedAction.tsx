import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { useAiSettings } from "./AiSettings";
import {
  commandIdentity,
  mutate,
  request,
  sha256,
  type CommandIdentity,
  type Draft,
  type Versioned,
} from "./api";
import { ValidationIssues } from "./FunctionFields";
import { parseJson, type FunctionCheck } from "./functionSchemas";
import { functionGenerationCommand } from "./functionRuns";
import { inputExample, type ActionConversation } from "./guidedWorkflow";
import type { GraphOperation, WorkflowNode } from "./graph";
import {
  planningActive,
  planningQuestionsReady,
  type PlanningJob,
} from "./planning";
import { ErrorNotice } from "./ui";

export function GuidedAction({
  node,
  conversation,
  disabled,
  persist,
  onConversation,
  onGenerated,
  onSave,
  onActivity,
}: {
  node: WorkflowNode;
  conversation: ActionConversation;
  disabled: boolean;
  persist: () => Promise<Versioned<Draft>>;
  onConversation: (value: ActionConversation) => void;
  onGenerated: (operations: GraphOperation[]) => void;
  onSave: (hash: string) => Promise<void>;
  onActivity: (message: string) => void;
}) {
  const { session, workspace } = useWorkspace();
  const ai = useAiSettings();
  const { requirements, job: jobId, phase, answers = {} } = conversation;
  const source =
    typeof node.config.source === "string" ? node.config.source : "";
  const mode = phase ?? (source ? "test" : "clarify");
  const [testInput, setTestInput] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const applied = useRef("");
  const job = useQuery({
    queryKey: ["guided-action-job", jobId],
    enabled: !!jobId,
    queryFn: async () =>
      (await request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`)).value,
    refetchInterval: ({ state }) =>
      state.data && planningActive(state.data.state) ? 900 : false,
  });
  const result = job.data?.result;
  const ready = mode === "clarify" && result?.kind === "explanation";
  const questions =
    mode === "clarify" && result?.kind === "clarification"
      ? result.questions
      : [];
  const start = useMutation({
    mutationFn: async (next: "clarify" | "generate") => {
      if (next === "clarify" && questions.length && jobId) {
        const body = {
          answers: questions
            .filter((question) => answers[question.id]?.trim())
            .map((question) => ({
              question_id: question.id,
              value: answers[question.id].trim(),
            })),
        };
        identity.current = commandIdentity(
          identity.current,
          JSON.stringify([jobId, body]),
        );
        return mutate<PlanningJob>(
          `/api/v1/planning/jobs/${jobId}/clarify`,
          session.csrf_token,
          body,
          { key: identity.current.key },
        );
      }
      if (!ai.provider || !ai.model || ai.blocker)
        throw new Error(ai.blocker || "Configure an AI provider to continue.");
      const saved = await persist();
      const confirmed = conversation.confirmed ?? result?.summary ?? "";
      const prompt =
        next === "generate" && confirmed.trim()
          ? confirmed.trim()
          : requirements.trim();
      const body = {
        ...functionGenerationCommand({
          workflowId: saved.value.workflow_id,
          nodeId: node.id,
          draftToken: saved.value.draft_edit_token,
          provider: ai.provider.id,
          model: ai.model.id,
          prompt,
          allowExternalProcessing: ai.allowExternal,
        }),
        purpose:
          next === "clarify" ? "python_requirements" : "guided_python_function",
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify(body),
      );
      return mutate<PlanningJob>(
        `/api/v1/workspaces/${workspace.id}/planning/jobs`,
        session.csrf_token,
        body,
        { key: identity.current.key },
      );
    },
    onSuccess: ({ value }, next) => {
      identity.current = null;
      onConversation({
        requirements,
        phase: next,
        job: value.id,
        ...(next === "generate" && {
          confirmed: conversation.confirmed ?? result?.summary ?? "",
        }),
      });
      onActivity(
        next === "generate"
          ? "Generating code and checking connected schemas."
          : "Checking the requirements for missing details.",
      );
    },
  });
  const proposal = mode === "generate" ? result?.proposal : undefined;
  useEffect(() => {
    if (!proposal || !jobId || disabled || applied.current === jobId) return;
    applied.current = jobId;
    onGenerated(proposal.operations as GraphOperation[]);
    for (const change of proposal.changes)
      if (change.kind === "schema_mapping") onActivity(change.label);
    onActivity(
      "Generated code passed syntax and connection checks. Ready to review.",
    );
  }, [proposal, jobId, disabled, onGenerated, onActivity]);

  const test = useMutation({
    mutationFn: async () => {
      const inputs = parseJson(testInput);
      const saved = await persist();
      return (
        await mutate<FunctionCheck>(
          `/api/v1/workflows/${saved.value.workflow_id}/functions/${node.id}/test`,
          session.csrf_token,
          { config: node.config, inputs },
        )
      ).value;
    },
    onSuccess: ({ valid }) =>
      onActivity(
        valid
          ? "Test passed for the supplied input."
          : "The node test reported an issue.",
      ),
  });
  const accept = useMutation({
    mutationFn: async () => {
      await onSave(await sha256(new Blob([source])));
    },
  });
  const waiting =
    !!jobId &&
    (job.isPending || (!!job.data && planningActive(job.data.state)));
  const busy =
    disabled ||
    start.isPending ||
    waiting ||
    test.isPending ||
    accept.isPending;
  const alert = job.data?.error_code;
  const revise = () => {
    start.reset();
    test.reset();
    setTestInput("");
    onConversation({ requirements, phase: "clarify" });
  };
  if (mode === "test") {
    const example = inputExample(node.config.input_schema);
    return (
      <section className="guided-node" aria-labelledby="guided-review-heading">
        <h2 id="guided-review-heading">Review Action</h2>
        {source && (
          <div>
            <h3 id="guided-source-heading">Generated Python code</h3>
            <pre
              className="guided-source"
              aria-labelledby="guided-source-heading"
              tabIndex={0}
            >
              <code>{source}</code>
            </pre>
          </div>
        )}
        <p>
          Review the code before saving. Saving approves this exact version.
        </p>
        <div className="heading-actions">
          <button
            className="button"
            disabled={busy || !source.trim()}
            onClick={() => accept.mutate()}
          >
            Save node
          </button>
          <button
            className="button button-secondary"
            disabled={busy}
            onClick={revise}
          >
            Back to chatbot
          </button>
        </div>
        <ErrorNotice error={accept.error} />
        <details>
          <summary>Test Action (optional)</summary>
          <p>The test runs the generated code in isolation.</p>
          <label htmlFor="guided-node-input">Test input (JSON)</label>
          <textarea
            id="guided-node-input"
            className="mono"
            rows={5}
            placeholder={example ?? undefined}
            value={testInput}
            disabled={busy}
            onChange={(event) => {
              setTestInput(event.target.value);
              test.reset();
            }}
          />
          <button
            className="button button-secondary"
            disabled={busy || !source.trim() || !testInput.trim()}
            onClick={() => test.mutate()}
          >
            {test.isPending ? "Testing…" : "Test"}
          </button>
          <ErrorNotice error={test.error} />
          <ValidationIssues issues={test.data?.issues ?? []} />
          {test.data?.valid && (
            <>
              <h3>Test output</h3>
              <pre>{JSON.stringify(test.data.output, null, 2)}</pre>
            </>
          )}
        </details>
      </section>
    );
  }
  return (
    <section className="guided-node" aria-labelledby="guided-action-heading">
      <h2 id="guided-action-heading">Action chatbot</h2>
      <label htmlFor="guided-action-requirements">
        What should this Action do?
      </label>
      <textarea
        id="guided-action-requirements"
        rows={4}
        value={requirements}
        maxLength={1800}
        disabled={busy || questions.length > 0 || ready}
        onChange={(event) =>
          onConversation({ requirements: event.target.value, phase: "clarify" })
        }
      />
      {questions.map((question) => (
        <label key={question.id}>
          {question.label}
          {question.choices.length ? (
            <select
              value={answers[question.id] ?? ""}
              disabled={busy}
              onChange={(event) =>
                onConversation({
                  ...conversation,
                  answers: { ...answers, [question.id]: event.target.value },
                })
              }
            >
              <option value="">Choose an answer</option>
              {question.choices.map((choice) => (
                <option key={choice}>{choice}</option>
              ))}
            </select>
          ) : (
            <textarea
              rows={2}
              maxLength={1000}
              value={answers[question.id] ?? ""}
              disabled={busy}
              onChange={(event) =>
                onConversation({
                  ...conversation,
                  answers: { ...answers, [question.id]: event.target.value },
                })
              }
            />
          )}
        </label>
      ))}
      {ready && <p className="notice">{result.summary}</p>}
      {result?.kind === "unsupported" && (
        <p role="alert">{result.blockers.join(" ")}</p>
      )}
      {alert && (
        <p role="alert">
          {alert === "ACTION_REQUIREMENTS_TECHNICAL_QUESTION" ||
          alert === "PLANNING_CLARIFICATION_INVALID"
            ? "The chatbot could not confirm the requested behavior. Choose Continue to retry."
            : alert === "PLANNING_WORKER_UPDATE_REQUIRED" ||
                alert === "PYTHON_GENERATION_CONTEXT_INVALID"
              ? "The AI worker could not verify this Action. Reload and retry from the saved draft. If the error returns in a local development stack, restart the planning worker."
              : `The AI request could not complete (${alert}).`}
        </p>
      )}
      <ErrorNotice error={start.error || job.error} />
      {waiting ? (
        <p role="status">
          {mode === "generate" ? "Generating code…" : "Checking requirements…"}
        </p>
      ) : (
        <button
          className="button"
          disabled={
            busy ||
            !requirements.trim() ||
            (!!questions.length && !planningQuestionsReady(questions, answers))
          }
          onClick={() =>
            start.mutate(ready || mode === "generate" ? "generate" : "clarify")
          }
        >
          {ready || mode === "generate" ? "Generate code" : "Continue"}
        </button>
      )}
    </section>
  );
}
