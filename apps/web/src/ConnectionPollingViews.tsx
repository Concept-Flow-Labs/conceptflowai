import { Link } from "react-router-dom";
import { failureMessage } from "./api";
import {
  pollBudget,
  type Connection,
  type ConnectionPoll,
  type ConnectionProvider,
} from "./connections";
import { Status } from "./ui";
import { usageUtc } from "./usage";

export function PollingEditor({
  provider,
  minutes,
  intervalDraft,
  disabled,
  onModeChange,
  onIntervalChange,
}: {
  provider: ConnectionProvider | undefined;
  minutes: number | null;
  intervalDraft: number;
  disabled: boolean;
  onModeChange: (scheduled: boolean) => void;
  onIntervalChange: (minutes: number) => void;
}) {
  const budget =
    provider && minutes !== null
      ? pollBudget(provider.request_allowance, minutes)
      : null;
  return (
    <>
      <label htmlFor="connection-cadence">
        When may this source be checked?
      </label>
      <select
        id="connection-cadence"
        value={minutes === null ? "manual" : "interval"}
        disabled={disabled}
        onChange={(event) => onModeChange(event.target.value === "interval")}
      >
        <option value="manual">Manual imports only (default)</option>
        <option
          value="interval"
          disabled={provider?.minimum_poll_minutes == null}
        >
          At a reviewed interval
        </option>
      </select>
      {minutes !== null && (
        <>
          <label htmlFor="connection-poll-minutes">
            Polling interval (minutes)
          </label>
          <input
            id="connection-poll-minutes"
            type="number"
            min={Math.max(5, provider?.minimum_poll_minutes ?? 5)}
            max={1440}
            step={1}
            required
            disabled={disabled}
            value={intervalDraft || ""}
            onChange={(event) =>
              onIntervalChange(event.target.valueAsNumber || 0)
            }
          />
          {provider?.minimum_poll_minutes != null && (
            <p className="field-help">
              The server's minimum affordable interval for this policy is{" "}
              {provider.minimum_poll_minutes} minutes. At that minimum, the
              worst-case daily allowance is{" "}
              {provider.minimum_poll_worst_case_requests_per_day?.toLocaleString(
                "en-US",
              )}{" "}
              requests.
            </p>
          )}
          {budget && (
            <p
              className={`notice${budget.requestsPerDay > provider!.daily_request_limit ? " notice-error" : ""}`}
            >
              This cadence permits up to {budget.pollsPerDay} polls per UTC day,
              allowing up to {budget.requestsPerDay.toLocaleString("en-US")}{" "}
              requests/day before manual imports,{" "}
              {budget.requestsPerDay <= provider!.daily_request_limit
                ? "within"
                : "exceeding"}{" "}
              the policy's{" "}
              {provider!.daily_request_limit.toLocaleString("en-US")} daily
              request limit.
            </p>
          )}
          <p className="field-help">
            Activation makes the first poll due immediately. Later UTC slots use
            this immutable interval until grant expiry. Polling and manual
            imports share one source-request budget; manual work can cause a
            poll to skip. Changing cadence requires a new reviewed grant.
          </p>
        </>
      )}
      {minutes === null && (
        <p className="field-help">
          Only an explicit Start import action reads this manual grant. Choosing
          a polling interval prepares automatic reads for a separate activation
          review.
        </p>
      )}
      {provider && provider.minimum_poll_minutes === null && (
        <p className="field-help">
          No polling interval fits the current provider allowance. Ask the
          operator to review its request limit and bounded import size before
          configuring interval polling.
        </p>
      )}
    </>
  );
}

export function PollingScope({ connection }: { connection: Connection }) {
  const minutes = connection.poll_every_minutes;
  const budget =
    minutes != null
      ? pollBudget(
          (1 + connection.max_messages_per_import) *
            connection.requests_per_operation,
          minutes,
        )
      : null;
  return (
    <>
      <dl className="detail-grid">
        <div>
          <dt>Read cadence</dt>
          <dd>
            {minutes == null
              ? "Manual imports only"
              : `Every ${minutes} minutes`}
          </dd>
        </div>
        {budget && (
          <>
            <div>
              <dt>Worst-case polls per UTC day</dt>
              <dd>{budget.pollsPerDay}</dd>
            </div>
            <div>
              <dt>Worst-case polling requests per day</dt>
              <dd>
                {budget.requestsPerDay.toLocaleString("en-US")} /{" "}
                {connection.daily_request_limit.toLocaleString("en-US")}
              </dd>
            </div>
          </>
        )}
        <div>
          <dt>Next poll (UTC)</dt>
          <dd>
            {connection.state === "ACTIVE" && connection.next_poll_at
              ? usageUtc(connection.next_poll_at)
              : "No active polling slot"}
          </dd>
        </div>
      </dl>
      {minutes != null && (
        <p className="field-help">
          This interval is pinned to the reviewed grant. Manual imports share
          its quota. Paused or attention-required authority does not resume
          itself: review its recorded outcome and explicitly activate the
          current exact scope, or reconnect when its account policy changed.
          Missed intervals do not trigger an unlimited backlog of reads.
        </p>
      )}
    </>
  );
}

export function PollHistory({
  occurrences,
}: {
  occurrences: ConnectionPoll[];
}) {
  return (
    <>
      {occurrences.length ? (
        occurrences.map((occurrence) => (
          <article className="revision" key={occurrence.id}>
            <p>
              <Status state={occurrence.state} /> ·{" "}
              {usageUtc(occurrence.scheduled_for)}
            </p>
            <p>
              Due since {usageUtc(occurrence.due_from)} ·{" "}
              {occurrence.skipped_count.toLocaleString("en-US")} earlier slots
              skipped · grant version {occurrence.connection_version}
            </p>
            {occurrence.state === "ACCEPTED" && occurrence.job_id ? (
              <Link
                className="text-link"
                to={`/app/connection-imports/${occurrence.job_id}`}
              >
                Review admitted import
              </Link>
            ) : (
              <p>No import was admitted for this occurrence.</p>
            )}
            {occurrence.error_code && (
              <p>
                {failureMessage(occurrence.error_code)}{" "}
                <span className="error-code">{occurrence.error_code}</span>
              </p>
            )}
          </article>
        ))
      ) : (
        <p className="muted">
          No polling occurrence has been recorded for this grant.
        </p>
      )}
      <p className="field-help">
        Showing up to 100 occurrences. An accepted slot only queues an import;
        its file validation and enrollment remain separate. A missed backlog is
        summarized, with at most one latest due slot considered.
      </p>
    </>
  );
}
