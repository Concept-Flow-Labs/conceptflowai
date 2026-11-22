import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
} from "./api";
import type { components } from "./generated/api";
import { JsonInputForm } from "./FunctionFields";
import { valueIssues, type JsonSchema } from "./functionSchemas";
import {
  buildRecurrence,
  canManageRepeating,
  recurrenceLabel,
  type RecurrenceForm,
} from "./scheduling";
import { RecurrenceEditor } from "./SchedulingViews";
import { ErrorNotice, Status } from "./ui";
import { useCommandScope } from "./useCommandScope";

export type JsonTrigger = components["schemas"]["JsonTriggerView"];
type CreatedTrigger = components["schemas"]["CreatedJsonTriggerView"];
interface Props {
  workflowId: string;
  revision: number;
  executionHash: string;
  inputSchema: JsonSchema;
  initialInputs: Record<string, unknown>;
  disabled?: boolean;
}
export function triggerTransitionBody(
  action: "activate" | "pause" | "revoke",
  scopeHash: string,
): { scope_hash: string } | undefined {
  return action === "activate" ? { scope_hash: scopeHash } : undefined;
}
export function JsonTriggers(props: Props) {
  const { workspace, session } = useWorkspace();
  return (
    <TriggerControls
      key={`${workspace.id}:${session.user_id}:${props.workflowId}`}
      {...props}
    />
  );
}
function TimerPreview({ trigger }: { trigger: JsonTrigger }) {
  const { workspace, session } = useWorkspace();
  const preview = useQuery({
    queryKey: [
      "json-trigger-preview",
      workspace.id,
      session.user_id,
      trigger.id,
      trigger.state_version,
      trigger.scope_hash,
    ],
    queryFn: async () =>
      (
        await request<components["schemas"]["TriggerPreviewView"]>(
          `/api/v1/triggers/${trigger.id}/preview?count=5`,
        )
      ).value,
    staleTime: 30_000,
  });
  return (
    <section aria-label="Upcoming timer occurrences">
      <h4>Next planned occurrences</h4>
      <p className="field-help">
        Preview only. Nonexistent local times are skipped; repeated local times
        use the earlier offset once. Activation authorizes future occurrences.
      </p>
      {preview.isPending && <p role="status">Loading occurrence preview…</p>}
      <ErrorNotice
        error={preview.error}
        onRetry={() => void preview.refetch()}
      />
      {preview.data && (
        <ul>
          {preview.data.occurrences.map((instant) => (
            <li key={instant}>
              <time dateTime={instant}>{instant}</time>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
function TriggerControls({
  workflowId,
  revision,
  executionHash,
  inputSchema,
  initialInputs,
  disabled = false,
}: Props) {
  const { workspace, session, capabilities } = useWorkspace();
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"webhook" | "timer">("webhook");
  const [inputs, setInputs] = useState<Record<string, unknown>>(() =>
    structuredClone(initialInputs),
  );
  const [rule, setRule] = useState<RecurrenceForm>(() => ({
    kind: "daily",
    timezone: "",
    localTime: "09:00",
    intervalMinutes: 60,
    anchorUtc: new Date().toISOString().slice(0, 16),
    weekdays: [],
    dayOfMonth: 1,
  }));
  const [secret, setSecret] = useState<{ id: string; token: string } | null>(
    null,
  );
  const [reveal, setReveal] = useState(false);
  const [reviews, setReviews] = useState<Record<string, boolean>>({});
  const [revoke, setRevoke] = useState<string | null>(null);
  const createIdentity = useRef<CommandIdentity | null>(null);
  const transitionIdentity = useRef<CommandIdentity | null>(null);
  const enabled = capabilities.features.json_triggers;
  const allowed = canManageRepeating(workspace.role);
  const queryKey = ["json-triggers", workspace.id, session.user_id, workflowId];
  const triggers = useQuery({
    queryKey,
    enabled: enabled && allowed,
    queryFn: async () =>
      (
        await request<JsonTrigger[]>(
          `/api/v1/workflows/${workflowId}/triggers?limit=50`,
        )
      ).value,
    refetchInterval: 10000,
  });
  const create = useMutation({
    mutationFn: async () => {
      if (disabled || !enabled || !allowed)
        throw new Error("Restore the workflow and check trigger permissions.");
      if (
        kind === "timer" &&
        (!capabilities.features.schedules ||
          valueIssues(inputSchema, inputs).length)
      )
        throw new Error("Configure a valid timer and its typed inputs.");
      const body = {
        name: name.trim(),
        kind,
        revision,
        execution_hash: executionHash,
        inputs: kind === "timer" ? inputs : {},
        recurrence: kind === "timer" ? buildRecurrence(rule) : null,
      };
      createIdentity.current = commandIdentity(
        createIdentity.current,
        JSON.stringify(body),
      );
      const current = capture();
      const result = (
        await mutate<CreatedTrigger>(
          `/api/v1/workflows/${workflowId}/triggers`,
          session.csrf_token,
          body,
          { key: createIdentity.current.key },
        )
      ).value;
      if (current()) {
        setSecret(
          result.webhook_token
            ? { id: result.id, token: result.webhook_token }
            : null,
        );
        setReveal(false);
        await client.invalidateQueries({ queryKey });
      }
      return result.id;
    },
  });
  const transition = useMutation({
    mutationFn: async ({
      trigger,
      action,
    }: {
      trigger: JsonTrigger;
      action: "activate" | "pause" | "revoke";
    }) => {
      const current = capture();
      const latest = await request<JsonTrigger>(
        `/api/v1/triggers/${trigger.id}`,
      );
      if (
        latest.value.state_version !== trigger.state_version ||
        latest.value.scope_hash !== trigger.scope_hash ||
        !latest.etag
      )
        throw new ApiError(409, "JSON_TRIGGER_STATE_CONFLICT");
      const reviewKey = `${trigger.id}:${trigger.state_version}:${trigger.scope_hash}`;
      if (action === "activate" && !reviews[reviewKey])
        throw new Error("Review this exact trigger scope before activation.");
      const body = triggerTransitionBody(action, trigger.scope_hash);
      transitionIdentity.current = commandIdentity(
        transitionIdentity.current,
        JSON.stringify({
          id: trigger.id,
          action,
          version: trigger.state_version,
          body,
        }),
      );
      const result = (
        await mutate<JsonTrigger>(
          `/api/v1/triggers/${trigger.id}/${action}`,
          session.csrf_token,
          body,
          { token: latest.etag, key: transitionIdentity.current.key },
        )
      ).value;
      if (current()) {
        setReviews({});
        setRevoke(null);
        if (action === "revoke" && secret?.id === trigger.id) setSecret(null);
        await client.invalidateQueries({ queryKey });
      }
      return result;
    },
  });
  if (!allowed) return null;
  if (!enabled)
    return (
      <section className="panel">
        <h2>Workflow starts</h2>
        <p>
          Manual typed runs are available. An operator must enable JSON triggers
          before webhook or timer activation.
        </p>
      </section>
    );
  return (
    <section className="panel" aria-labelledby="json-triggers-heading">
      <h2 id="json-triggers-heading">Webhook and scheduled starts</h2>
      <p className="field-help">
        Each trigger pins a published revision and requires separate activation.
        Timers reuse their explicitly saved JSON inputs; existing
        file-collection schedules keep their fresh-file policy.
      </p>
      <label htmlFor="json-trigger-name">Trigger name</label>
      <input
        id="json-trigger-name"
        value={name}
        maxLength={200}
        onChange={(event) => setName(event.target.value)}
        disabled={disabled || create.isPending}
      />
      <label htmlFor="json-trigger-kind">Start from</label>
      <select
        id="json-trigger-kind"
        value={kind}
        onChange={(event) => setKind(event.target.value as "webhook" | "timer")}
        disabled={disabled || create.isPending}
      >
        <option value="webhook">Authenticated webhook</option>
        <option value="timer" disabled={!capabilities.features.schedules}>
          Schedule with fixed JSON inputs
        </option>
      </select>
      <p>
        Published version {revision} · execution{" "}
        <code>{executionHash.slice(0, 12)}…</code>
      </p>
      {kind === "timer" && (
        <>
          <RecurrenceEditor
            value={rule}
            disabled={disabled || create.isPending}
            onChange={(changes) =>
              setRule((previous) => ({ ...previous, ...changes }))
            }
          />
          <h3>Saved inputs for every occurrence</h3>
          <button
            type="button"
            className="button button-secondary"
            onClick={() => setInputs(structuredClone(initialInputs))}
          >
            Use current manual inputs
          </button>
          <JsonInputForm
            schema={inputSchema}
            value={inputs}
            onChange={setInputs}
            id="timer-input"
            disabled={disabled || create.isPending}
          />
        </>
      )}
      <button
        type="button"
        className="button button-secondary"
        disabled={
          disabled ||
          create.isPending ||
          !name.trim() ||
          (kind === "timer" && valueIssues(inputSchema, inputs).length > 0)
        }
        onClick={() => create.mutate()}
      >
        {create.isPending ? "Creating…" : "Create paused trigger"}
      </button>
      <ErrorNotice
        error={create.error || transition.error || triggers.error}
        onRetry={() => void triggers.refetch()}
      />
      {secret && (
        <div className="notice notice-warning" role="status">
          <div className="webhook-token-content">
            <strong>Copy your webhook token now</strong>
            <p>
              It is shown only after creation. Keep it private; if lost, revoke
              this trigger and create another.
            </p>
            <label htmlFor="webhook-token">One-time webhook token</label>
            <input
              id="webhook-token"
              type={reveal ? "text" : "password"}
              value={secret.token}
              readOnly
              autoComplete="off"
            />
            <div className="button-row">
              <button
                type="button"
                className="button button-secondary"
                onClick={() => setReveal((value) => !value)}
              >
                {reveal ? "Hide token" : "Reveal token"}
              </button>
              <button
                type="button"
                className="button button-secondary"
                onClick={() => setSecret(null)}
              >
                Dismiss token
              </button>
            </div>
            <p>
              Endpoint:{" "}
              <code>
                {location.origin}/api/v1/hooks/{secret.id}
              </code>
            </p>
            <p>
              Send the token in the Authorization Bearer header, a unique
              Idempotency-Key, and the workflow input object as JSON. Activate
              the reviewed trigger first.
            </p>
          </div>
        </div>
      )}
      {triggers.data?.map((trigger) => {
        const reviewKey = `${trigger.id}:${trigger.state_version}:${trigger.scope_hash}`;
        const pinned =
          trigger.revision === revision &&
          trigger.execution_hash === executionHash;
        return (
          <article className="panel" key={trigger.id}>
            <h3>
              {trigger.name} <Status state={trigger.state} />
            </h3>
            <p>
              {trigger.kind === "webhook"
                ? "Authenticated webhook"
                : "JSON timer"}{" "}
              · version {trigger.revision} ·{" "}
              <code>{trigger.execution_hash.slice(0, 12)}…</code>
              {!pinned && " · Earlier published version"}
            </p>
            {trigger.recurrence && <p>{recurrenceLabel(trigger.recurrence)}</p>}
            {trigger.kind === "timer" && (
              <>
                <details>
                  <summary>Review saved occurrence inputs</summary>
                  <pre>{JSON.stringify(trigger.inputs, null, 2)}</pre>
                </details>
                <TimerPreview trigger={trigger} />
              </>
            )}
            {trigger.next_due_at && (
              <p>Next occurrence: {trigger.next_due_at}</p>
            )}
            {trigger.error_code && (
              <p role="status">Attention: {trigger.error_code}</p>
            )}
            {trigger.state !== "REVOKED" && (
              <>
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={!!reviews[reviewKey]}
                    disabled={
                      disabled ||
                      transition.isPending ||
                      trigger.state === "ACTIVE"
                    }
                    onChange={(event) =>
                      setReviews((previous) => ({
                        ...previous,
                        [reviewKey]: event.target.checked,
                      }))
                    }
                  />
                  I reviewed this revision, typed input scope and recurrence.
                </label>
                <div className="button-row">
                  <button
                    type="button"
                    className="button button-secondary"
                    disabled={
                      disabled ||
                      transition.isPending ||
                      trigger.state === "ACTIVE" ||
                      !reviews[reviewKey]
                    }
                    onClick={() =>
                      transition.mutate({ trigger, action: "activate" })
                    }
                  >
                    Activate reviewed trigger
                  </button>
                  <button
                    type="button"
                    className="button button-secondary"
                    disabled={
                      transition.isPending || trigger.state !== "ACTIVE"
                    }
                    onClick={() =>
                      transition.mutate({ trigger, action: "pause" })
                    }
                  >
                    Pause
                  </button>
                  <button
                    type="button"
                    className="button button-secondary"
                    disabled={transition.isPending}
                    onClick={() => setRevoke(trigger.id)}
                  >
                    Revoke…
                  </button>
                </div>
                {revoke === trigger.id && (
                  <div role="alert">
                    <p>
                      Permanent revocation disables this token and future
                      occurrences. Accepted runs can finish.
                    </p>
                    <div className="button-row">
                      <button
                        type="button"
                        className="button button-danger"
                        disabled={transition.isPending}
                        onClick={() =>
                          transition.mutate({ trigger, action: "revoke" })
                        }
                      >
                        Revoke permanently
                      </button>
                      <button
                        type="button"
                        className="button button-secondary"
                        onClick={() => setRevoke(null)}
                      >
                        Keep trigger
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </article>
        );
      })}
      {triggers.data?.length === 0 && (
        <p>No triggers yet. Creating one never starts a run.</p>
      )}
      <p className="field-help">
        Showing up to 50 owned triggers. Archive pauses automatic starts;
        restoring leaves them paused. Webhook retries must reuse the same
        request key and body.
      </p>
    </section>
  );
}
