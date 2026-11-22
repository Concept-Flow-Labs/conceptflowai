import type {
  RecurrenceForm,
  SchedulePreview,
  InputCollection,
  InputItem,
  ScheduleOccurrence,
} from "./scheduling";
import { inputReleaseKey, weekdays } from "./scheduling";
import { Link } from "react-router-dom";
import { bytes, Status } from "./ui";
import { failureMessage } from "./api";
import { usageUtc } from "./usage";
export function ArchivedSchedulePauseNotice() {
  return (
    <div className="notice notice-warning" role="status">
      <div>
        <strong>Archiving paused this schedule</strong>
        <p>
          Restoring the workflow leaves this schedule paused. Review its
          settings and explicitly activate it to resume future scheduled runs.
        </p>
      </div>
    </div>
  );
}
export function RepeatingDisabled() {
  return (
    <div className="notice notice-warning" role="status">
      <div>
        <strong>File-based schedules are disabled</strong>
        <p>
          Existing collections and schedules remain readable. Pause and eligible
          input-release controls remain available. Ask the operator to enable
          file-based schedules before creating or activating them.
        </p>
      </div>
    </div>
  );
}
export function RecurrenceEditor({
  value,
  disabled,
  onChange,
}: {
  value: RecurrenceForm;
  disabled: boolean;
  onChange: (changes: Partial<RecurrenceForm>) => void;
}) {
  return (
    <fieldset className="planning-form" disabled={disabled}>
      <legend>Recurrence and explicit timezone</legend>
      <label htmlFor="schedule-kind">Repeat</label>
      <select
        id="schedule-kind"
        value={value.kind}
        onChange={(event) =>
          onChange({ kind: event.target.value as RecurrenceForm["kind"] })
        }
      >
        <option value="interval">Every N minutes</option>
        <option value="daily">Daily</option>
        <option value="weekly">Weekly</option>
        <option value="monthly">Monthly</option>
      </select>
      <label htmlFor="schedule-zone">IANA timezone</label>
      <input
        id="schedule-zone"
        required
        maxLength={100}
        list="schedule-timezones"
        value={value.timezone}
        onChange={(event) => onChange({ timezone: event.target.value })}
        placeholder="For example, Europe/Berlin"
      />
      <datalist id="schedule-timezones">
        {[
          "UTC",
          "Europe/Berlin",
          "Europe/London",
          "America/New_York",
          "America/Los_Angeles",
          "Asia/Kolkata",
          "Asia/Tokyo",
          "Australia/Sydney",
        ].map((zone) => (
          <option value={zone} key={zone} />
        ))}
      </datalist>
      {value.kind === "interval" ? (
        <>
          <label htmlFor="schedule-minutes">
            Elapsed minutes between occurrences
          </label>
          <input
            id="schedule-minutes"
            type="number"
            min={5}
            max={525600}
            required
            value={value.intervalMinutes || ""}
            onChange={(event) =>
              onChange({ intervalMinutes: event.target.valueAsNumber || 0 })
            }
          />
          <label htmlFor="schedule-anchor">Interval anchor (UTC)</label>
          <input
            id="schedule-anchor"
            type="datetime-local"
            required
            min="1970-01-01T00:00"
            max="2100-12-31T23:59"
            value={value.anchorUtc}
            onChange={(event) => onChange({ anchorUtc: event.target.value })}
          />
          <p className="field-help">
            The anchor is explicitly UTC. Intervals follow elapsed UTC time
            across daylight-saving changes.
          </p>
        </>
      ) : (
        <>
          <label htmlFor="schedule-clock">Local wall-clock time</label>
          <input
            id="schedule-clock"
            type="time"
            required
            value={value.localTime}
            onChange={(event) => onChange({ localTime: event.target.value })}
          />
          {value.kind === "weekly" && (
            <fieldset>
              <legend>Weekdays</legend>
              {weekdays.map((day, index) => (
                <label className="checkbox-label" key={day}>
                  <input
                    type="checkbox"
                    checked={value.weekdays.includes(index)}
                    onChange={(event) =>
                      onChange({
                        weekdays: event.target.checked
                          ? [...value.weekdays, index]
                          : value.weekdays.filter((value) => value !== index),
                      })
                    }
                  />
                  <span>{day}</span>
                </label>
              ))}
            </fieldset>
          )}
          {value.kind === "monthly" && (
            <>
              <label htmlFor="schedule-monthday">Day of month</label>
              <input
                id="schedule-monthday"
                type="number"
                min={1}
                max={31}
                required
                value={value.dayOfMonth || ""}
                onChange={(event) =>
                  onChange({ dayOfMonth: event.target.valueAsNumber || 0 })
                }
              />
              <p className="field-help">Months without that day are skipped.</p>
            </>
          )}
        </>
      )}
    </fieldset>
  );
}
export function OccurrencePreview({ preview }: { preview: SchedulePreview }) {
  return (
    <section className="panel">
      <h2>Next planned occurrences</h2>
      <p className="field-help">
        Nonexistent local times are skipped. Repeated local times occur once,
        using the earlier offset. The supported horizon is {preview.horizon}.
      </p>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Scheduled UTC instant</th>
              <th>Local time with offset</th>
            </tr>
          </thead>
          <tbody>
            {preview.occurrences.map((item) => (
              <tr key={item.scheduled_for}>
                <td>{usageUtc(item.scheduled_for)}</td>
                <td>{item.local_time}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="field-help">
        After downtime, stale occurrences are skipped. At most the latest
        occurrence within {preview.misfire_grace_seconds / 60} minutes may
        start. One active run per workflow prevents overlap; skipped occurrences
        stay visible.
      </p>
    </section>
  );
}
export function CollectionScope({
  collection,
}: {
  collection: InputCollection;
}) {
  return (
    <dl className="detail-list">
      <div>
        <dt>Source format</dt>
        <dd>{collection.source_format.toUpperCase()}</dd>
      </div>
      {collection.source_format === "xlsx" && (
        <>
          <div>
            <dt>Worksheet</dt>
            <dd>{collection.sheet_name}</dd>
          </div>
          <div>
            <dt>Physical header row</dt>
            <dd>{collection.header_row}</dd>
          </div>
        </>
      )}
      <div>
        <dt>Required columns</dt>
        <dd>
          {collection.required_columns.join(", ") ||
            "No additional columns required by this collection"}
        </dd>
      </div>
      <div>
        <dt>Maximum file size</dt>
        <dd>{bytes(collection.max_size_bytes)}</dd>
      </div>
      <div>
        <dt>Collection policy</dt>
        <dd>Version {collection.policy_version}</dd>
      </div>
      <div>
        <dt>Selection policy</dt>
        <dd>Next available unprocessed file, oldest finalized first (FIFO)</dd>
      </div>
      <div>
        <dt>No new input</dt>
        <dd>Skip the occurrence; never reuse the last file automatically</dd>
      </div>
    </dl>
  );
}
export function InputItemRow({
  item,
  canRelease,
  pending,
  confirmation,
  onConfirm,
  onRelease,
}: {
  item: InputItem;
  canRelease: boolean;
  pending: boolean;
  confirmation: string;
  onConfirm: (value: string) => void;
  onRelease: () => void;
}) {
  return (
    <article className="delivery-authorization" id={`item-${item.id}`}>
      <div className="section-heading">
        <h3>Input finalized {usageUtc(item.finalized_at)}</h3>
        <Status state={item.state} />
      </div>
      <p>
        {bytes(item.artifact_size_bytes)} ·{" "}
        {item.row_count.toLocaleString("en-US")} data rows ·{" "}
        {item.columns.join(", ")}
      </p>
      {item.reserved_run_id && (
        <Link className="text-link" to={`/app/runs/${item.reserved_run_id}`}>
          Open assigned run
        </Link>
      )}
      {item.error_code && (
        <p className="danger-text">
          {failureMessage(item.error_code)}{" "}
          <span className="error-code">{item.error_code}</span>
        </p>
      )}
      {item.consumed_at && (
        <p className="field-help">
          Source consumed {usageUtc(item.consumed_at)}. Downstream failure does
          not automatically put this file back in the queue.
        </p>
      )}
      {item.state === "NEEDS_ATTENTION" && (
        <div>
          <p>
            The former run must be terminal and fenced, with no successful
            source consumption, before this item can be released. The server
            verifies those conditions.
          </p>
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={confirmation === inputReleaseKey(item)}
              disabled={!canRelease || pending}
              onChange={(event) =>
                onConfirm(event.target.checked ? inputReleaseKey(item) : "")
              }
            />
            <span>
              I explicitly want this unconsumed file returned to the available
              queue after the server's safety checks.
            </span>
          </label>
          <div className="button-row">
            <button
              className="button button-secondary"
              type="button"
              disabled={
                !canRelease || pending || confirmation !== inputReleaseKey(item)
              }
              onClick={onRelease}
            >
              {pending ? "Releasing…" : "Release unconsumed input"}
            </button>
          </div>
        </div>
      )}
    </article>
  );
}
export function OccurrenceHistory({
  items,
  collectionId,
}: {
  items: ScheduleOccurrence[];
  collectionId: string;
}) {
  return (
    <section className="panel">
      <h2>Occurrence history</h2>
      {items.length ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Scheduled UTC</th>
                <th>Outcome</th>
                <th>Skipped count</th>
                <th>Reason / run</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id}>
                  <td>{usageUtc(item.scheduled_for)}</td>
                  <td>
                    <Status state={item.state} />
                  </td>
                  <td>{item.skipped_count}</td>
                  <td>
                    {item.error_code && (
                      <span>{failureMessage(item.error_code)}</span>
                    )}
                    {item.run_id && (
                      <Link
                        className="text-link"
                        to={`/app/runs/${item.run_id}`}
                      >
                        Open workflow run
                      </Link>
                    )}
                    {item.item_id && (
                      <p>
                        <Link
                          className="text-link"
                          to={`/app/inputs/${collectionId}#item-${item.item_id}`}
                        >
                          Open input assignment
                        </Link>
                      </p>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">
          No occurrences have been recorded. A skipped occurrence is not a
          failed run.
        </p>
      )}
    </section>
  );
}
