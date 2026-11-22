import { useCallback, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { request } from "./api";
import type { PlanningProvider } from "./planning";
import { ErrorNotice, Loading, PageHeading } from "./ui";

interface AiPreferences {
  provider: string;
  model: string;
  external: boolean;
}

const defaultPreferences: AiPreferences = {
  provider: "",
  model: "",
  external: false,
};
const preferencesChanged = "conceptflow-ai-settings";

function subscribe(listener: () => void) {
  window.addEventListener(preferencesChanged, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(preferencesChanged, listener);
    window.removeEventListener("storage", listener);
  };
}

function readPreferences(value: string): AiPreferences {
  try {
    const parsed = JSON.parse(value);
    if (
      typeof parsed?.provider === "string" &&
      typeof parsed.model === "string" &&
      typeof parsed.external === "boolean"
    )
      return parsed as AiPreferences;
  } catch {
    return defaultPreferences;
  }
  return defaultPreferences;
}

export function resolveAiSettings(
  providers: PlanningProvider[],
  preferences: AiPreferences,
) {
  const available = providers.filter((provider) => provider.models.length > 0);
  const provider =
    available.find((item) => item.id === preferences.provider) ??
    (available.length === 1 ? available[0] : undefined);
  const models = provider?.models ?? [];
  const model =
    models.find(
      (item) =>
        provider?.id === preferences.provider && item.id === preferences.model,
    ) ?? (models.length === 1 ? models[0] : undefined);
  const allowExternal =
    !!provider?.external_processing &&
    provider.id === preferences.provider &&
    preferences.external;
  return { available, models, provider, model, allowExternal };
}

export function useAiSettings() {
  const { workspace, session, capabilities } = useWorkspace();
  const key = `conceptflow.ai.${session.user_id}.${workspace.id}`;
  const getSnapshot = useCallback(
    () => window.localStorage.getItem(key) ?? "",
    [key],
  );
  const preferences = readPreferences(
    useSyncExternalStore(subscribe, getSnapshot, () => ""),
  );
  const providers = useQuery({
    queryKey: ["planning-providers", workspace.id],
    enabled: capabilities.features.ai_planning,
    queryFn: async () =>
      (
        await request<PlanningProvider[]>(
          `/api/v1/planning/providers?workspace_id=${workspace.id}`,
        )
      ).value,
  });
  const resolved = resolveAiSettings(
    capabilities.features.ai_planning ? (providers.data ?? []) : [],
    preferences,
  );
  const loading = capabilities.features.ai_planning && providers.isPending;
  const blocker = loading
    ? "Checking AI providers…"
    : providers.isError
      ? "AI providers could not be loaded."
      : !resolved.available.length
        ? "AI is required to build with Action and Connection Nodes. Enable an AI provider in Settings."
        : !resolved.provider || !resolved.model
          ? "Choose an AI provider and model in Settings."
          : resolved.provider.external_processing && !resolved.allowExternal
            ? "Allow external AI processing for Action Nodes in Settings."
            : "";
  return {
    ...resolved,
    blocker,
    loading,
    error: providers.error,
    refresh: providers.refetch,
    save(value: AiPreferences) {
      window.localStorage.setItem(key, JSON.stringify(value));
      window.dispatchEvent(new Event(preferencesChanged));
    },
  };
}

export function AiSettingsPage() {
  const ai = useAiSettings();
  return (
    <>
      <PageHeading eyebrow="WORKSPACE" title="Settings">
        Choose the AI used to build workflows in this workspace.
      </PageHeading>
      <section
        className="panel node-config-form"
        aria-labelledby="ai-settings-title"
      >
        <h2 id="ai-settings-title">AI provider</h2>
        {ai.loading && <Loading label="Checking AI providers…" />}
        <ErrorNotice error={ai.error} />
        {!ai.loading && !ai.error && !ai.available.length && (
          <div className="notice notice-error" role="alert">
            <div>
              <strong>No AI provider is enabled</strong>
              <p>
                AI is required to build Action and Connection Nodes. Set a
                supported provider key such as <code>OPENAI_API_KEY</code>,{" "}
                <code>ANTHROPIC_API_KEY</code>, or <code>GEMINI_API_KEY</code>{" "}
                in the app’s environment and restart the app.
              </p>
            </div>
          </div>
        )}
        {!!ai.available.length && (
          <>
            <label>
              Provider
              <select
                value={ai.provider?.id ?? ""}
                onChange={(event) =>
                  ai.save({
                    provider: event.target.value,
                    model: "",
                    external: false,
                  })
                }
              >
                {ai.available.length > 1 && (
                  <option value="">Choose a provider</option>
                )}
                {ai.available.map((provider) => (
                  <option key={provider.id} value={provider.id}>
                    {provider.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Model
              <select
                disabled={!ai.provider}
                value={ai.model?.id ?? ""}
                onChange={(event) =>
                  ai.save({
                    provider: ai.provider?.id ?? "",
                    model: event.target.value,
                    external: ai.allowExternal,
                  })
                }
              >
                {ai.models.length !== 1 && (
                  <option value="">Choose a model</option>
                )}
                {ai.models.map((model) => (
                  <option key={model.id} value={model.id}>
                    {model.label}
                  </option>
                ))}
              </select>
            </label>
            {ai.provider?.external_processing && (
              <label className="consent">
                <input
                  type="checkbox"
                  checked={ai.allowExternal}
                  onChange={(event) =>
                    ai.save({
                      provider: ai.provider?.id ?? "",
                      model: ai.model?.id ?? "",
                      external: event.target.checked,
                    })
                  }
                />
                <span>
                  Allow this provider to process Action requirements,
                  clarification answers and declared schemas for the Action and
                  connected values. Keep secrets out of descriptions and
                  schemas.
                </span>
              </label>
            )}
            {!ai.blocker && (
              <p className="success-text" role="status">
                AI is ready.
              </p>
            )}
          </>
        )}
      </section>
    </>
  );
}
