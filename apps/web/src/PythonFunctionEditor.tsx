import { useRef, useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { mutate, sha256 } from "./api";
import type { WorkflowNode } from "./graph";
import { SchemaEditor, ValidationIssues } from "./FunctionFields";
import { parseJson, schemaValid, type FunctionCheck } from "./functionSchemas";
import { reviewedSourceHash } from "./functionRuns";
import { ErrorNotice } from "./ui";

export function PythonFunctionEditor({
  node,
  workflowId,
  saved,
  disabled,
  onApply,
  onDirty,
  onShowGeneration,
}: {
  node: WorkflowNode;
  workflowId: string;
  saved: boolean;
  disabled: boolean;
  onApply: (changes: Record<string, unknown>) => void;
  onDirty: (dirty: boolean) => void;
  onShowGeneration: () => void;
}) {
  const { session } = useWorkspace();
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
            Use main(**kwargs) for object fields or main(inputs) for the full
            JSON value. Return JSON. Runs use an isolated runner with no network
            or credentials; authoring works while the runner is unavailable.
            Libraries must already be installed in its approved image.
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
            Save the draft before testing. You can save and generate from AI
            instructions.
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
        onClick={onShowGeneration}
      >
        Open AI instructions on canvas
      </button>
    </div>
  );
}
