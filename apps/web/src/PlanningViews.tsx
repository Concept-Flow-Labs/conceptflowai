import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import type {
  PlanningJob,
  PlanningProvider,
  PlanningQuestion,
  PlanningResult,
} from "./planning";
import { planningCanApply, planningUsage, proposalSteps } from "./planning";
import { Status, shortDate } from "./ui";

export function PlanningConsent({
  provider,
  model,
  checked,
  disabled,
  onChange,
  workflowName,
  columns,
  workbookSelection,
}: {
  provider: PlanningProvider;
  model: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
  workflowName?: string;
  columns: string[];
  workbookSelection?: { sheetName: string; headerRow: number };
}) {
  return (
    <section
      className="notice notice-warning"
      aria-labelledby="planning-privacy-heading"
    >
      <div>
        <h3 id="planning-privacy-heading">
          Review the context shared with your model
        </h3>
        <p>
          Your request
          {workflowName
            ? ` and the saved configuration of ${workflowName}`
            : ""}
          {columns.length ? ", plus these selected source column names" : ""},
          will be processed by {provider.label} using {model}.
        </p>
        {columns.length > 0 && (
          <details>
            <summary>Review {columns.length} source column names</summary>
            <ul className="planning-context-columns">
              {columns.map((column, index) => (
                <li key={index}>{column}</li>
              ))}
            </ul>
          </details>
        )}
        {workbookSelection && (
          <p className="field-help">
            Selected worksheet name:{" "}
            <strong>{workbookSelection.sheetName || "Not selected"}</strong>;
            physical header row:{" "}
            <strong>{workbookSelection.headerRow || "Not selected"}</strong>.
            This selection metadata and its validated header names are included
            in model context.
          </p>
        )}
        <p className="field-help">
          CSV rows, XLSX data rows, file bytes, filenames, storage links and
          credentials are excluded from model context.
        </p>
        {provider.external_processing ? (
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={checked}
              disabled={disabled}
              onChange={(event) => onChange(event.target.checked)}
            />
            <span>
              Allow this context to be processed by {provider.label} using{" "}
              {model}.
            </span>
          </label>
        ) : (
          <p className="field-help">
            This configured provider uses local processing.
          </p>
        )}
      </div>
    </section>
  );
}

export function ClarificationForm({
  questions,
  answers,
  disabled,
  ready,
  onChange,
  onSubmit,
  provider,
  model,
}: {
  questions: PlanningQuestion[];
  answers: Record<string, string>;
  disabled: boolean;
  ready: boolean;
  onChange: (id: string, value: string) => void;
  onSubmit: (event: FormEvent) => void;
  provider: string;
  model: string;
}) {
  return (
    <form
      className="planning-form"
      onSubmit={onSubmit}
      aria-label="Answer planning questions"
    >
      <p>
        The planner needs these choices before it can prepare a proposal. Your
        answers will be processed by {provider} using {model}.
      </p>
      <fieldset disabled={disabled}>
        <legend className="sr-only">Clarification answers</legend>
        {questions.map((question) => (
          <div key={question.id}>
            <label htmlFor={`planning-question-${question.id}`}>
              {question.label}
              {question.required ? " *" : " (optional)"}
            </label>
            {question.choices.length ? (
              <select
                id={`planning-question-${question.id}`}
                required={question.required}
                value={answers[question.id] ?? ""}
                onChange={(event) => onChange(question.id, event.target.value)}
              >
                <option value="">Choose an answer</option>
                {question.choices.map((choice) => (
                  <option value={choice} key={choice}>
                    {choice}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={`planning-question-${question.id}`}
                required={question.required}
                maxLength={1000}
                value={answers[question.id] ?? ""}
                onChange={(event) => onChange(question.id, event.target.value)}
              />
            )}
          </div>
        ))}
        <button className="button" type="submit" disabled={!ready || disabled}>
          {disabled ? "Submitting answers…" : "Continue planning"}
        </button>
      </fieldset>
    </form>
  );
}

export function PlanningResultReview({
  result,
  appliedWorkflowId,
  canApply,
  pending,
  onApply,
}: {
  result: PlanningResult;
  appliedWorkflowId: string | null;
  canApply: boolean;
  pending: boolean;
  onApply: () => void;
}) {
  const steps = proposalSteps(result);
  return (
    <>
      <section className="panel" aria-labelledby="planning-result-heading">
        <p className="eyebrow">
          {result.kind === "proposal"
            ? "REVIEW THE PROPOSAL"
            : result.kind.replaceAll("_", " ").toUpperCase()}
        </p>
        <h2 id="planning-result-heading">
          {result.kind === "proposal"
            ? "A proposed workflow for your review"
            : result.kind === "clarification"
              ? "A few choices are needed"
              : result.kind === "unsupported"
                ? "This request needs an unavailable capability"
                : "Planner explanation"}
        </h2>
        <p className="page-description">{result.summary}</p>
        {result.blockers.length > 0 && (
          <div className="notice notice-warning" role="alert">
            <div>
              <strong>Before this can continue</strong>
              <ul>
                {result.blockers.map((text, index) => (
                  <li key={index}>{text}</li>
                ))}
              </ul>
            </div>
          </div>
        )}
        {result.assumptions.length > 0 && (
          <div>
            <h3>Assumptions to review</h3>
            <ul>
              {result.assumptions.map((text, index) => (
                <li key={index}>{text}</li>
              ))}
            </ul>
          </div>
        )}
        {result.proposal && (
          <>
            <h3>Proposed steps</h3>
            <ol className="step-list">
              {steps.map((label, index) => (
                <li className="step-item" key={`${index}-${label}`}>
                  <span className="step-number" aria-hidden="true">
                    {index + 1}
                  </span>
                  <span>{label}</span>
                </li>
              ))}
            </ol>
            <h3>What will change</h3>
            <div className="planning-changes">
              {result.proposal.changes.map((change, index) => (
                <div key={`${index}-${change.label}`}>
                  <strong>{change.label}</strong>
                  {change.before !== null && (
                    <p>
                      <span className="muted">Current: </span>
                      {change.before}
                    </p>
                  )}
                  {change.after !== null && (
                    <p>
                      <span className="muted">Proposed: </span>
                      {change.after}
                    </p>
                  )}
                  {change.kind === "remove_step" && (
                    <p>This step will be removed from the draft.</p>
                  )}
                </div>
              ))}
            </div>
            <p className="field-help">
              Applying creates or updates the saved draft. Review and publish it
              separately when you are ready.
            </p>
            {appliedWorkflowId ? (
              <div className="notice">
                <div>
                  <strong>This proposal has been applied to a draft.</strong>
                  <p>The saved workflow is ready for review.</p>
                </div>
                <Link
                  className="button"
                  to={`/app/workflows/${appliedWorkflowId}/build`}
                >
                  Open saved draft
                </Link>
              </div>
            ) : (
              <button
                className="button"
                type="button"
                onClick={onApply}
                disabled={!canApply || pending}
              >
                {pending
                  ? "Applying to draft…"
                  : result.proposal.mode === "create"
                    ? "Create this draft"
                    : "Apply changes to draft"}
              </button>
            )}
          </>
        )}
      </section>
    </>
  );
}

export function PlanningJobFacts({ job }: { job: PlanningJob }) {
  return (
    <section className="panel" aria-labelledby="planning-facts-heading">
      <p className="eyebrow">REQUEST DETAILS</p>
      <h2 id="planning-facts-heading">A record of this request</h2>
      <dl className="detail-list">
        <div>
          <dt>Provider</dt>
          <dd>{job.provider}</dd>
        </div>
        <div>
          <dt>Model</dt>
          <dd>{job.model}</dd>
        </div>
        <div>
          <dt>Created</dt>
          <dd>{shortDate(job.created_at)}</dd>
        </div>
        <div>
          <dt>Accounted tokens</dt>
          <dd>{planningUsage(job.charged_tokens)}</dd>
        </div>
        <div>
          <dt>Reserved token limit</dt>
          <dd>{planningUsage(job.reserved_tokens)}</dd>
        </div>
        <div>
          <dt>Request retained until</dt>
          <dd>{shortDate(job.retain_until)}</dd>
        </div>
      </dl>
      <p className="field-help">
        {job.cost_mode === "token_only"
          ? "This deployment budgets tokens without a configured monetary estimate."
          : "Cost accounting uses the configured model price policy."}
      </p>
      {job.usage_anomaly && (
        <p className="field-help">
          Provider usage was incomplete. Accounting retains a conservative
          allowance for this request.
        </p>
      )}
      {job.parent_job_id && (
        <Link className="text-link" to={`/app/plans/${job.parent_job_id}`}>
          Previous request and questions
        </Link>
      )}
      {job.target_workflow_id && (
        <p>
          <Link
            className="text-link"
            to={`/app/workflows/${job.target_workflow_id}`}
          >
            Open the original workflow
          </Link>
        </p>
      )}
    </section>
  );
}

export function PlanningHistory({ jobs }: { jobs: PlanningJob[] }) {
  return (
    <section
      className="panel recent-runs"
      aria-labelledby="planning-history-heading"
    >
      <h2 id="planning-history-heading">Recent planning requests</h2>
      {jobs.length ? (
        jobs.map((job) => (
          <Link key={job.id} to={`/app/plans/${job.id}`}>
            <Status state={job.state} />
            <span>
              {job.result?.summary.slice(0, 100) ||
                (job.target_workflow_id
                  ? "Workflow edit request"
                  : "New workflow request")}
            </span>
            <span>{shortDate(job.created_at)}</span>
            <span className="text-link">
              {planningCanApply(job) ? "Review proposal" : "View request"}
            </span>
          </Link>
        ))
      ) : (
        <p className="field-help">
          Your requests will appear here after you start planning.
        </p>
      )}
    </section>
  );
}
