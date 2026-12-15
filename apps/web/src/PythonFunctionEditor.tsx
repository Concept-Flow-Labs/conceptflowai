import { useRef, useState, type FormEvent } from "react";
import { skipToken, useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { mutationHeaders, request, sha256 } from "./api";
import type { WorkflowNode } from "./graph";
import { SchemaEditor, ValidationIssues } from "./FunctionFields";
import { parseJson, schemaValid, type FunctionCheck } from "./functionSchemas";
import { reviewedSourceHash } from "./functionRuns";
import { ErrorNotice } from "./ui";
import { actionInputQuery, type ActionTestSource } from "./actionRunInput";

export function PythonFunctionEditor({
  node,
  workflowId,
  saved,
  disabled,
  onApply,
  onDirty,
  onShowCode,
  testSource,
}: {
  node: WorkflowNode;
  workflowId: string;
  saved: boolean;
  disabled: boolean;
  onApply: (changes: Record<string, unknown>) => void;
  onDirty: (dirty: boolean) => void;
  onShowCode: () => void;
  testSource?: ActionTestSource;
}) {
  const { session } = useWorkspace();
  const source = String(node.config.source ?? "");
  const sourceRef = useRef(source);
  sourceRef.current = source;
  const [input, setInput] = useState(
    JSON.stringify(node.config.input_schema, null, 2),
  );
  const [output, setOutput] = useState(
    JSON.stringify(node.config.output_schema, null, 2),
  );
  const [approved, setApproved] = useState(
    String(node.config.approved_source_hash ?? ""),
  );
  const [dirty, setDirty] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [editedTestInputs, setTestInputs] = useState<string>();
  const captured = useQuery(
    testSource
      ? actionInputQuery(session.user_id, workflowId, testSource)
      : { queryKey: ["action-run-input", "disabled"], queryFn: skipToken },
  );
  const loadingCaptured =
    !!testSource && captured.isPending && editedTestInputs === undefined;
  const testInputs = editedTestInputs ?? captured.data ?? "{}";
  function config() {
    const inputSchema = parseJson(input),
      outputSchema = parseJson(output);
    if (!schemaValid(inputSchema) || !schemaValid(outputSchema))
      throw new Error(
        "Declare valid input and output schemas before applying or testing.",
      );
    if (!source.trim() || new TextEncoder().encode(source).length > 65536)
      throw new Error(
        "Use function source within 64 KiB, defining main(inputs) or main(**kwargs).",
      );
    return {
      source,
      input_schema: inputSchema,
      output_schema: outputSchema,
      approved_source_hash: approved,
    };
  }
  function change(action: () => void) {
    action();
    setDirty(true);
    onDirty(true);
    setError(null);
    test.reset();
  }
  const test = useMutation({
    mutationFn: async () => {
      const value = config();
      parseJson(testInputs);
      return (
        await request<FunctionCheck>(
          `/api/v1/workflows/${workflowId}/functions/${node.id}/test`,
          {
            method: "POST",
            headers: mutationHeaders(session.csrf_token),
            // Keep JSON numbers such as 1.0 intact for the Python function.
            body: `{"config":${JSON.stringify(value)},"inputs":${testInputs}}`,
          },
        )
      ).value;
    },
  });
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
          <legend>Generated function</legend>
          <details>
            <summary>Input and output schemas</summary>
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
          </details>
          <div>
            <label htmlFor={`function-source-${node.id}`}>
              Saved Python source
            </label>
            <textarea
              id={`function-source-${node.id}`}
              className="mono"
              rows={12}
              value={source}
              spellCheck={false}
              placeholder="Generate this function from the Action’s requirements."
              readOnly
            />
            <label className="checkbox-label">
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
                ? `Approval recorded: ${approved.slice(0, 12)}… The server verifies this exact source hash before publication. Apply the function settings.`
                : "Source is not approved. Generation never grants approval; source edits clear it."}
            </p>
          </div>
          <button className="button" disabled={!dirty}>
            Apply function settings
          </button>
        </fieldset>
      </form>
      <ErrorNotice error={error} />
      {!workflowId && (
        <p className="field-help">
          Approve the reviewed source and apply the function settings, then use
          Test workflow to run this Action.
        </p>
      )}
      <section aria-label="Test function" hidden={!workflowId}>
        {testSource && (
          <>
            <p className="field-help" role="status">
              {loadingCaptured
                ? "Loading input from the source run…"
                : captured.data !== undefined
                  ? "The test input started with data from the source run. The test executes only this Action in isolation."
                  : "Enter a test input to test this Action in isolation."}
            </p>
            <ErrorNotice
              error={captured.error}
              onRetry={() => void captured.refetch()}
            />
          </>
        )}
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
          disabled={disabled || !saved || test.isPending || loadingCaptured}
          onClick={() => test.mutate()}
        >
          {test.isPending ? "Testing in isolation…" : "Test function"}
        </button>
        {!saved && (
          <p className="field-help">
            Save the draft before testing. Generation saves the Action’s
            requirements automatically.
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
      <button
        type="button"
        className="button button-secondary"
        onClick={onShowCode}
      >
        Edit Python on canvas
      </button>
    </div>
  );
}
