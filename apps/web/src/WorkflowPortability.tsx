import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { useWorkspace } from "./App";
import { ErrorNotice } from "./ui";
import { useCommandScope } from "./useCommandScope";
import {
  copyWorkflowName,
  importIdentity,
  importNameValid,
  importWorkflowDraft,
  inspectWorkflowPackage,
  previewWorkflowImport,
  readWorkflowPackage,
  workflowExportText,
  type ImportPreview,
  type WorkflowImportRequest,
} from "./portability";
import { ApiError, type CommandIdentity } from "./api";

interface SavedSource {
  workflowId: string;
  name: string;
  filtered?: boolean;
}
interface CapturedPackage {
  raw: string;
  label: string;
  copy: boolean;
}
interface ImportCommand {
  payload: WorkflowImportRequest;
  identity: CommandIdentity;
}

export function WorkflowPortability({ source }: { source?: SavedSource }) {
  const { workspace, session } = useWorkspace();
  return (
    <PortabilityEditor
      key={`${workspace.id}:${session.user_id}:${source?.workflowId ?? "file"}`}
      source={source}
    />
  );
}

function PortabilityEditor({ source }: { source?: SavedSource }) {
  const { workspace, session } = useWorkspace();
  const captureScope = useCommandScope(`${workspace.id}:${session.user_id}`);
  const client = useQueryClient();
  const navigate = useNavigate();
  const generation = useRef(0);
  const command = useRef<ImportCommand | null>(null);
  const [captured, setCaptured] = useState<CapturedPackage | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState<"reading" | "preview" | "import" | null>(
    null,
  );
  const [error, setError] = useState<unknown>(null);
  const allowed = ["owner", "admin", "builder"].includes(workspace.role);
  const locked = busy !== null || command.current !== null;

  function reset() {
    generation.current += 1;
    command.current = null;
    setCaptured(null);
    setPreview(null);
    setName("");
    setError(null);
  }
  async function inspect(
    reader: () => Promise<string>,
    label: string,
    copy: boolean,
  ) {
    if (!allowed || locked || (copy && source?.filtered)) return;
    reset();
    const selected = generation.current;
    const scoped = captureScope();
    const current = () => scoped() && selected === generation.current;
    setBusy("reading");
    try {
      const result = await inspectWorkflowPackage(
        reader,
        (raw) => previewWorkflowImport(workspace.id, session.csrf_token, raw),
        current,
        (raw) => {
          setCaptured({ raw, label, copy });
          setBusy("preview");
        },
      );
      if (!result) return;
      setPreview(result.preview);
      setName(
        copy ? copyWorkflowName(result.preview.name) : result.preview.name,
      );
    } catch (failure) {
      if (current()) setError(failure);
    } finally {
      if (current()) setBusy(null);
    }
  }
  async function retryPreview() {
    if (!captured || locked) return;
    const scoped = captureScope();
    const selected = generation.current;
    const current = () => scoped() && selected === generation.current;
    setBusy("preview");
    setError(null);
    try {
      const result = await previewWorkflowImport(
        workspace.id,
        session.csrf_token,
        captured.raw,
      );
      if (!current()) return;
      setPreview(result);
      setName(captured.copy ? copyWorkflowName(result.name) : result.name);
    } catch (failure) {
      if (current()) setError(failure);
    } finally {
      if (current()) setBusy(null);
    }
  }
  async function create() {
    if (
      !allowed ||
      busy ||
      !captured ||
      !preview ||
      !importNameValid(name) ||
      preview.issues.some((issue) => issue.code === "WORKFLOW_NODE_RETIRED")
    )
      return;
    if (!command.current) {
      const payload = {
        package_json: captured.raw,
        reviewed_hash: preview.document_hash,
        name: name.trim(),
      };
      command.current = {
        payload,
        identity: importIdentity(null, workspace.id, session.user_id, payload),
      };
    }
    const selectedCommand = command.current;
    const selected = generation.current;
    const scoped = captureScope();
    const current = () => scoped() && selected === generation.current;
    setBusy("import");
    setError(null);
    try {
      const result = await importWorkflowDraft(
        workspace.id,
        session.csrf_token,
        selectedCommand.payload,
        selectedCommand.identity.key,
      );
      if (!current()) return;
      await client.invalidateQueries({ queryKey: ["library", workspace.id] });
      if (current()) navigate(`/app/workflows/${result.workflow.id}/build`);
    } catch (failure) {
      if (current()) {
        setError(failure);
        if (
          failure instanceof ApiError &&
          failure.code === "IMPORT_REVIEW_CHANGED"
        ) {
          command.current = null;
          setPreview(null);
        }
      }
    } finally {
      if (current()) setBusy(null);
    }
  }
  if (!allowed) return null;
  return (
    <section
      className="panel"
      aria-label={source ? "Duplicate saved draft" : "Import workflow"}
    >
      <div className="section-heading">
        <div>
          <h2>{source ? "Reuse this workflow" : "Import workflow"}</h2>
          <p className="muted">
            {source
              ? source.filtered
                ? "This saved workflow contains filters. AI editing, export and new duplication are unavailable to keep saved filter values private. Edit its steps in the graph."
                : "Copy the saved server draft. Unsaved changes are not copied. Private values and layout are not transferred; review the captured package before creating a new draft."
              : "Choose an exported JSON package up to 1 MiB. Review its required inputs before creating a new private draft."}
          </p>
        </div>
        {source && (
          <button
            className="button button-secondary"
            type="button"
            disabled={locked || source.filtered}
            onClick={() =>
              void inspect(
                () => workflowExportText(source.workflowId),
                `Saved draft: ${source.name}`,
                true,
              )
            }
          >
            Duplicate saved draft
          </button>
        )}
      </div>
      {!source && (
        <>
          <label htmlFor="workflow-import-file">Workflow package (.json)</label>
          <input
            id="workflow-import-file"
            type="file"
            accept=".json,application/json"
            disabled={locked}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file)
                void inspect(() => readWorkflowPackage(file), file.name, false);
            }}
          />
        </>
      )}
      {busy && (
        <p role="status">
          {busy === "reading"
            ? "Reading the selected package…"
            : busy === "preview"
              ? "Reviewing the workflow package…"
              : "Creating the reviewed draft…"}
        </p>
      )}
      <ErrorNotice error={error} />
      {preview && captured && (
        <ImportReview
          preview={preview}
          sourceLabel={captured.label}
          name={name}
          disabled={locked}
          pending={busy === "import"}
          retry={command.current !== null}
          onName={setName}
          onImport={() => void create()}
        />
      )}
      {command.current && !!error && (
        <p className="field-help" role="status">
          The import may already have created a draft. Retry uses the same
          captured package and request key.{" "}
          <Link to="/app/workflows">Check your workflow library</Link> before
          starting another import.
        </p>
      )}
      {captured && !busy && (
        <div className="button-row">
          {!preview && (
            <button
              className="button button-secondary"
              type="button"
              onClick={() => void retryPreview()}
            >
              Retry package review
            </button>
          )}
          <button
            className="button button-secondary"
            type="button"
            onClick={reset}
          >
            {command.current ? "Start another review" : "Clear review"}
          </button>
        </div>
      )}
    </section>
  );
}

export function ImportReview({
  preview,
  sourceLabel,
  name,
  disabled,
  pending,
  retry,
  onName,
  onImport,
}: {
  preview: ImportPreview;
  sourceLabel: string;
  name: string;
  disabled: boolean;
  pending: boolean;
  retry: boolean;
  onName: (value: string) => void;
  onImport: () => void;
}) {
  return (
    <div>
      <p className="muted reference">{sourceLabel}</p>
      <h3 className="reference">{preview.name}</h3>
      {preview.description && <p>{preview.description}</p>}
      <p>{preview.node_count} steps · imports as an unpublished draft</p>
      <h3>Required inputs</h3>
      {preview.required_inputs.length ? (
        <ul>
          {preview.required_inputs.map((input) => (
            <li className="reference" key={input}>
              {input}
            </li>
          ))}
        </ul>
      ) : (
        <p>No required inputs declared.</p>
      )}
      {preview.warnings.length > 0 && (
        <ul>
          {preview.warnings.map((warning, index) => (
            <li key={index}>{warning}</li>
          ))}
        </ul>
      )}
      {!preview.ready_for_report_editor && (
        <div className="notice notice-warning" role="status">
          <div>
            <strong>Review this draft in the canvas</strong>
            <p>
              Check the imported steps, connections and required inputs, then
              validate your changes before publishing.
            </p>
          </div>
        </div>
      )}
      {preview.issues.length > 0 && (
        <ul>
          {preview.issues.map((issue, index) => (
            <li key={index}>
              {issue.message}{" "}
              <span className="muted reference">
                {issue.code}
                {issue.path ? ` · ${issue.path}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
      <label htmlFor="imported-workflow-name">New workflow name</label>
      <input
        id="imported-workflow-name"
        required
        maxLength={200}
        value={name}
        disabled={disabled}
        onChange={(event) => onName(event.target.value)}
      />
      <p className="field-help">
        Creates an unpublished draft. Files, connections, schedules, approvals
        and run history are not imported.
      </p>
      <div className="button-row">
        <button
          className="button"
          type="button"
          disabled={
            pending ||
            (disabled && !retry) ||
            !importNameValid(name) ||
            preview.issues.some(
              (issue) => issue.code === "WORKFLOW_NODE_RETIRED",
            )
          }
          onClick={onImport}
        >
          {pending
            ? "Creating draft…"
            : retry
              ? "Retry draft import"
              : "Import as draft"}
        </button>
      </div>
    </div>
  );
}
