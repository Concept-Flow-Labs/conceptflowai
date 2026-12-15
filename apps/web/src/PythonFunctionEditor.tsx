import { useRef, useState } from "react";
import { skipToken, useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { mutationHeaders, request, sha256 } from "./api";
import type { WorkflowNode } from "./graph";
import { SchemaEditor, ValidationIssues } from "./FunctionFields";
import {
  isObject,
  parseJson,
  schemaValid,
  type FunctionCheck,
} from "./functionSchemas";
import { reviewedSourceHash } from "./functionRuns";
import { ErrorNotice } from "./ui";
import { actionInputQuery, type ActionTestSource } from "./actionRunInput";
import { inputExample } from "./guidedWorkflow";

function stringFromJson(text: string): string {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "string" ? value : "";
  } catch {
    return "";
  }
}

export function PythonFunctionEditor({
  node,
  workflowId,
  disabled,
  testDisabled = disabled,
  editedSource,
  onApply,
  onDirty,
  onShowCode,
  testSource,
}: {
  node: WorkflowNode;
  workflowId: string;
  disabled: boolean;
  testDisabled?: boolean;
  editedSource?: string;
  onApply: (changes: Record<string, unknown>) => void;
  onDirty: (dirty: boolean) => void;
  onShowCode: () => void;
  testSource?: ActionTestSource;
}) {
  const { session, workspace } = useWorkspace();
  const source = String(node.config.source ?? "");
  const testSourceCode = editedSource ?? source;
  const sourceRef = useRef(source);
  sourceRef.current = source;
  const savedSchemas = {
    input: JSON.stringify(node.config.input_schema, null, 2),
    output: JSON.stringify(node.config.output_schema, null, 2),
  };
  const schemaKey = JSON.stringify(savedSchemas);
  const [edits, setEdits] = useState<{
    input: string;
    output: string;
    key: string;
  }>();
  const { input, output } = edits?.key === schemaKey ? edits : savedSchemas;
  const approved = String(node.config.approved_source_hash ?? "");
  const [schemaError, setSchemaError] = useState<unknown>(null);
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
  const stringInput =
    isObject(node.config.input_schema) &&
    node.config.input_schema.type === "string";
  const rawInputs =
    editedTestInputs ??
    captured.data ??
    inputExample(node.config.input_schema) ??
    (stringInput ? '""' : "{}");
  const displayedInput = stringInput ? stringFromJson(rawInputs) : rawInputs;
  const testInputs = stringInput ? JSON.stringify(displayedInput) : rawInputs;
  function schemas(inputText: string, outputText: string) {
    const inputSchema = parseJson(inputText);
    const outputSchema = parseJson(outputText);
    if (!schemaValid(inputSchema) || !schemaValid(outputSchema))
      throw new Error("Declare valid input and output schemas.");
    return { input_schema: inputSchema, output_schema: outputSchema };
  }
  function change(field: "input" | "output", text: string) {
    const next = { input, output, [field]: text };
    test.reset();
    try {
      const changes = schemas(next.input, next.output);
      onApply(changes);
      setEdits({
        ...next,
        key: JSON.stringify({
          input: JSON.stringify(changes.input_schema, null, 2),
          output: JSON.stringify(changes.output_schema, null, 2),
        }),
      });
      setSchemaError(null);
      onDirty(false);
    } catch (failure) {
      setEdits({ ...next, key: schemaKey });
      setSchemaError(failure);
      onDirty(true);
    }
  }
  const test = useMutation({
    mutationFn: async () => {
      if (
        !testSourceCode.trim() ||
        new TextEncoder().encode(testSourceCode).length > 65536
      )
        throw new Error(
          "Use function source within 64 KiB, defining main(inputs) or main(**kwargs).",
        );
      const value = {
        ...schemas(input, output),
        source: testSourceCode,
        approved_source_hash: testSourceCode === source ? approved : "",
      };
      parseJson(testInputs);
      const { value: result } = await request<FunctionCheck>(
        `/api/v1/workspaces/${workspace.id}/functions/test`,
        {
          method: "POST",
          headers: mutationHeaders(session.csrf_token),
          // Keep JSON numbers such as 1.0 intact for the Python function.
          body: `{"config":${JSON.stringify(value)},"inputs":${testInputs}}`,
        },
      );
      return { result, source: testSourceCode };
    },
  });
  async function approve() {
    if (!reviewed) return;
    try {
      const hash = await reviewedSourceHash(
        source,
        () => sourceRef.current,
        (value) => sha256(new Blob([value])),
      );
      if (hash === null) return;
      onApply({ approved_source_hash: hash });
      setError(null);
    } catch (failure) {
      setError(failure);
    }
  }
  const testResult =
    test.data?.source === testSourceCode ? test.data.result : undefined;
  return (
    <div className="node-config-form">
      <fieldset disabled={disabled}>
        <legend>Generated function</legend>
        <details>
          <summary>Input and output schemas</summary>
          <SchemaEditor
            id={`function-input-${node.id}`}
            label="Function input schema"
            text={input}
            disabled={disabled}
            onChange={(text) => change("input", text)}
          />
          <SchemaEditor
            id={`function-output-${node.id}`}
            label="Function output schema"
            text={output}
            disabled={disabled}
            onChange={(text) => change("output", text)}
          />
          <ErrorNotice error={schemaError} />
          {!!schemaError && (
            <button
              type="button"
              className="text-link"
              onClick={() => {
                setEdits(undefined);
                setSchemaError(null);
                onDirty(false);
              }}
            >
              Discard invalid edit
            </button>
          )}
        </details>
        <div>
          <label htmlFor={`function-source-${node.id}`}>Python source</label>
          <textarea
            id={`function-source-${node.id}`}
            className="mono"
            rows={12}
            value={source}
            spellCheck={false}
            placeholder="Generate this function from the Action’s requirements."
            readOnly
          />
          <details>
            <summary>Review source for publication</summary>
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
              disabled={!reviewed || !source.trim() || !!schemaError}
              onClick={() => void approve()}
            >
              Approve reviewed source
            </button>
            <p className="field-help">
              {approved
                ? `Approval recorded: ${approved.slice(0, 12)}… The server verifies this exact source hash before publication.`
                : "Source is not approved. Generation never grants approval; source edits clear it."}
            </p>
          </details>
        </div>
      </fieldset>
      <ErrorNotice error={error} />
      <details>
        <summary>Test this Action</summary>
        {editedSource !== undefined && (
          <p className="field-help">
            This test uses the Python code currently in the editor.
          </p>
        )}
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
          {stringInput ? "Test input" : "Test input (JSON value)"}
        </label>
        <textarea
          id={`function-test-${node.id}`}
          className="mono"
          rows={4}
          disabled={testDisabled}
          value={displayedInput}
          onChange={(event) => {
            setTestInputs(
              stringInput
                ? JSON.stringify(event.target.value)
                : event.target.value,
            );
            test.reset();
          }}
        />
        <button
          type="button"
          className="button button-secondary"
          disabled={
            testDisabled ||
            !testSourceCode.trim() ||
            test.isPending ||
            loadingCaptured
          }
          onClick={() => test.mutate()}
        >
          {test.isPending ? "Testing in isolation…" : "Test function"}
        </button>
        {!testSourceCode.trim() && (
          <p className="field-help">
            Generate or apply Python code to test this Action.
          </p>
        )}
        <ErrorNotice error={test.error} />
        {testResult && (
          <>
            <ValidationIssues
              issues={testResult.issues}
              count={testResult.issue_count}
            />
            {testResult.valid && (
              <>
                <p className="success-text">Test passed for these inputs.</p>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {JSON.stringify(testResult.output, null, 2)}
                </pre>
              </>
            )}
          </>
        )}
      </details>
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
