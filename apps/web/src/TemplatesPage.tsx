import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { useWorkspace } from "./App";
import { type CommandIdentity } from "./api";
import { importNameValid } from "./portability";
import { useCommandScope } from "./useCommandScope";
import { Empty, ErrorNotice, Loading, PageHeading } from "./ui";
import {
  canCreateFromTemplate,
  groupTemplateVersions,
  instantiateTemplate,
  templateCatalog,
  templateIdentity,
  templateMatchesSearch,
  templateReadiness,
  templateReportReady,
  templateReviewChanged,
  type TemplateGroup,
  type TemplateInstantiation,
  type TemplateVersion,
} from "./templates";

interface TemplateCommand {
  version: TemplateVersion;
  payload: TemplateInstantiation;
  identity: CommandIdentity;
}

export function TemplatesPage() {
  const { workspace, session } = useWorkspace();
  return <TemplateCatalog key={`${workspace.id}:${session.user_id}`} />;
}

function TemplateCatalog() {
  const { workspace, session } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const captureScope = useCommandScope(`${workspace.id}:${session.user_id}`);
  const command = useRef<TemplateCommand | null>(null);
  const generation = useRef(0);
  const [selected, setSelected] = useState<TemplateVersion | null>(null);
  const [name, setName] = useState("");
  const [search, setSearch] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [reviewChanged, setReviewChanged] = useState(false);
  const catalog = useQuery({
    queryKey: ["templates", workspace.id, session.user_id],
    queryFn: templateCatalog,
  });
  const allowed = canCreateFromTemplate(workspace.role);
  const locked = pending || command.current !== null;
  const groups = groupTemplateVersions(
    (catalog.data ?? []).filter((template) =>
      templateMatchesSearch(template, search),
    ),
  );

  function clearReview() {
    generation.current += 1;
    command.current = null;
    setSelected(null);
    setName("");
    setError(null);
    setReviewChanged(false);
  }

  function review(template: TemplateVersion) {
    if (locked) return;
    clearReview();
    setSelected(template);
    setName(template.name);
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    if (!allowed || pending || !selected || !importNameValid(name)) return;
    if (!command.current) {
      const payload: TemplateInstantiation = {
        workspace_id: workspace.id,
        name: name.trim(),
        reviewed_hash: selected.document_hash,
      };
      command.current = {
        version: selected,
        payload,
        identity: templateIdentity(
          null,
          session.user_id,
          selected.template_version_id,
          payload,
        ),
      };
    }
    const captured = command.current;
    const scope = captureScope();
    const currentGeneration = generation.current;
    const current = () => scope() && currentGeneration === generation.current;
    setPending(true);
    setError(null);
    try {
      const result = await instantiateTemplate(
        captured.version.template_version_id,
        session.csrf_token,
        captured.payload,
        captured.identity.key,
      );
      if (!current()) return;
      await client.invalidateQueries({
        queryKey: ["library", captured.payload.workspace_id],
      });
      if (current())
        navigate(
          `/app/workflows/${result.workflow.id}${templateReportReady(captured.version) ? "" : "/build"}`,
        );
    } catch (failure) {
      if (current()) {
        setError(failure);
        if (templateReviewChanged(failure)) {
          command.current = null;
          setSelected(null);
          setName("");
          setReviewChanged(true);
          void catalog.refetch();
        }
      }
    } finally {
      if (current()) setPending(false);
    }
  }

  return (
    <>
      <PageHeading
        eyebrow="START WITH A CLEAR PATH"
        title="Workflow templates"
        action={
          <Link className="button button-secondary" to="/app/workflows">
            Your workflows
          </Link>
        }
      >
        Choose an installed example and review its exact version. Every copy
        starts as your own unpublished draft.
      </PageHeading>
      {!allowed && (
        <div className="notice" role="status">
          <div>
            <strong>Browse templates</strong>
            <p>
              A workspace owner, admin or builder can create an editable copy.
              You can still inspect versions and prerequisites here.
            </p>
          </div>
        </div>
      )}
      <ErrorNotice error={error} />
      {reviewChanged && (
        <div className="notice notice-warning" role="status">
          <div>
            <strong>Review the current template again</strong>
            <p>
              The reviewed template no longer matches this installation. Choose
              and review a version from the refreshed catalog before creating a
              draft.
            </p>
          </div>
        </div>
      )}
      {selected && (
        <TemplateReview
          key={`${selected.template_version_id}:${selected.document_hash}`}
          template={selected}
          name={name}
          allowed={allowed}
          locked={locked}
          pending={pending}
          retry={command.current !== null}
          onName={setName}
          onSubmit={(event) => void create(event)}
          onClear={clearReview}
        />
      )}
      {command.current && !!error && (
        <p className="field-help" role="status">
          The draft may already have been created. Retry keeps the same reviewed
          version, name and request key.{" "}
          <Link to="/app/workflows">Check your workflow library</Link> before
          starting another copy.
        </p>
      )}
      <section aria-labelledby="templates-heading">
        <div className="section-heading">
          <div>
            <h2 id="templates-heading">Installed examples</h2>
            <p className="muted">
              Templates are curated for this installation. Copies never activate
              schedules, connections or delivery approvals.
            </p>
          </div>
          <label className="search">
            <span className="sr-only">Search templates</span>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              disabled={locked}
              placeholder="Search templates…"
            />
          </label>
        </div>
        <ErrorNotice
          error={catalog.error}
          onRetry={() => void catalog.refetch()}
        />
        {catalog.isPending ? (
          <Loading label="Loading installed template versions…" />
        ) : catalog.isError && !catalog.data ? null : !catalog.data?.length ? (
          <Empty title="No templates are installed">
            Ask the operator to install a supported template catalog, or return
            to your workflow library to start a blank draft.
          </Empty>
        ) : !groups.length ? (
          <Empty title="No matching templates">
            Try a different name, source format or required column.
          </Empty>
        ) : (
          <div className="workflow-grid template-grid">
            {groups.map((group) => (
              <TemplateCard
                key={group.id}
                group={group}
                locked={locked}
                onReview={review}
              />
            ))}
          </div>
        )}
      </section>
    </>
  );
}

export function TemplateCard({
  group,
  locked,
  onReview,
}: {
  group: TemplateGroup;
  locked: boolean;
  onReview: (template: TemplateVersion) => void;
}) {
  const [versionId, setVersionId] = useState("");
  const version = group.versions.find(
    (item) => item.template_version_id === versionId,
  );
  return (
    <section className="workflow-card template-card" aria-label={group.name}>
      <h3>{group.name}</h3>
      <p>{(version ?? group.versions[0]).description}</p>
      <label htmlFor={`template-version-${group.id}`}>Template version</label>
      <select
        id={`template-version-${group.id}`}
        value={versionId}
        onChange={(event) => setVersionId(event.target.value)}
        disabled={locked}
      >
        <option value="">Choose a version</option>
        {group.versions.map((item) => (
          <option
            key={item.template_version_id}
            value={item.template_version_id}
          >
            {item.version}
            {item.is_latest ? " · Latest" : ""} · {templateReadiness(item)}
          </option>
        ))}
      </select>
      {version && (
        <p className="field-help" role="status">
          {templateReadiness(version)} · {version.publisher}
        </p>
      )}
      <button
        className="button button-secondary"
        type="button"
        disabled={locked || !version}
        onClick={() => version && onReview(version)}
      >
        Review {group.name}
      </button>
    </section>
  );
}

export function TemplateReview({
  template,
  name,
  allowed,
  locked,
  pending,
  retry,
  onName,
  onSubmit,
  onClear,
}: {
  template: TemplateVersion;
  name: string;
  allowed: boolean;
  locked: boolean;
  pending: boolean;
  retry: boolean;
  onName: (name: string) => void;
  onSubmit: (event: FormEvent) => void;
  onClear: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const ready = templateReportReady(template);
  return (
    <section
      className="panel template-review"
      aria-labelledby="template-review-heading"
    >
      <div className="section-heading">
        <div>
          <p className="eyebrow">REVIEW YOUR STARTING POINT</p>
          <h2 id="template-review-heading" tabIndex={-1} ref={heading}>
            {template.name}
          </h2>
          <p className="muted">
            Version {template.version} · {template.publisher} ·{" "}
            {templateReadiness(template)}
          </p>
        </div>
        <button
          className="button button-secondary"
          type="button"
          disabled={pending}
          onClick={onClear}
        >
          {retry ? "Start another review" : "Clear review"}
        </button>
      </div>
      <p>{template.description}</p>
      <div className="template-requirements">
        <div>
          <h3>Your source data</h3>
          {template.data_requirements.map((requirement) => (
            <div key={requirement.input_name}>
              <p>
                <strong>{requirement.format.toUpperCase()}</strong> · up to{" "}
                {requirement.max_rows.toLocaleString()} data rows
              </p>
              <p className="reference">
                Required columns: {requirement.required_columns.join(", ")}
              </p>
              {requirement.sheet_name && (
                <p className="reference">
                  Worksheet: {requirement.sheet_name} · header row{" "}
                  {requirement.header_row}
                </p>
              )}
              {!!requirement.notes?.length && (
                <ul>
                  {requirement.notes.map((note, index) => (
                    <li key={index}>{note}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}
          {!template.data_requirements.length && (
            <p>No file requirements declared.</p>
          )}
          <p className="field-help reference">
            Required workflow inputs:{" "}
            {template.required_inputs.join(", ") || "None"}
          </p>
        </div>
        <div>
          <h3>Services and setup</h3>
          {template.required_services.length ? (
            <ul>
              {template.required_services.map((service) => (
                <li key={service}>{service}</li>
              ))}
            </ul>
          ) : (
            <p>No external service connection required.</p>
          )}
          <p>Upload your own fresh file after creating the draft.</p>
        </div>
      </div>
      {!ready && (
        <div className="notice notice-warning" role="status">
          <div>
            <strong>This version needs setup</strong>
            <p>
              You can copy it into an editable setup draft. Review missing
              services, inputs and installed steps before publishing or running.
            </p>
          </div>
        </div>
      )}
      {template.warnings.length > 0 && (
        <ul>
          {template.warnings.map((warning, index) => (
            <li key={index}>{warning}</li>
          ))}
        </ul>
      )}
      {template.issues.length > 0 && (
        <ul>
          {template.issues.map((issue, index) => (
            <li key={index}>
              {issue.message} <span className="error-code">{issue.code}</span>
            </li>
          ))}
        </ul>
      )}
      <details>
        <summary>Template step versions</summary>
        <ul className="reference">
          {template.node_dependencies.map((dependency) => (
            <li key={`${dependency.type}:${dependency.type_version}`}>
              {dependency.type} · {dependency.type_version}
            </li>
          ))}
        </ul>
      </details>
      {allowed ? (
        <form onSubmit={onSubmit}>
          <label htmlFor="template-workflow-name">New workflow name</label>
          <input
            id="template-workflow-name"
            value={name}
            onChange={(event) => onName(event.target.value)}
            maxLength={200}
            required
            disabled={locked}
          />
          <p className="field-help">
            Creates a private, unpublished draft. Files, connection grants, run
            history, schedules and approvals are not copied or activated.
          </p>
          <button
            className="button"
            disabled={pending || (locked && !retry) || !importNameValid(name)}
          >
            {pending
              ? "Creating draft…"
              : retry
                ? "Retry draft creation"
                : ready
                  ? "Create editable draft"
                  : "Create setup draft"}
          </button>
        </form>
      ) : (
        <p className="field-help">
          A workspace owner, admin or builder can create this draft.
        </p>
      )}
    </section>
  );
}
