import type { components, paths } from "./generated/api";
import {
  ApiError,
  commandIdentity,
  mutate,
  readIssues,
  type CommandIdentity,
  type CreatedWorkflow,
} from "./api";

export type ImportPreview = components["schemas"]["ImportPreviewView"];
export type WorkflowImportRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/workflow-imports"]["post"]["requestBody"]
>["content"]["application/json"];
export const MAX_WORKFLOW_PACKAGE_BYTES = 1_048_576;
class PackageReadError extends Error {}

function packageSizeError(): Error {
  return new PackageReadError(
    "Choose a workflow package no larger than 1 MiB.",
  );
}

export async function readWorkflowPackage(
  file: Pick<File, "name" | "size" | "arrayBuffer">,
): Promise<string> {
  if (!/\.json$/i.test(file.name))
    throw new Error("Choose an exported workflow JSON package (.json).");
  if (file.size === 0)
    throw new PackageReadError("The workflow package is empty.");
  if (
    !Number.isSafeInteger(file.size) ||
    file.size < 1 ||
    file.size > MAX_WORKFLOW_PACKAGE_BYTES
  )
    throw packageSizeError();
  let bytes: ArrayBuffer;
  try {
    bytes = await file.arrayBuffer();
  } catch {
    throw new PackageReadError(
      "The workflow package could not be read. Choose the file again.",
    );
  }
  if (bytes.byteLength === 0)
    throw new PackageReadError("The workflow package is empty.");
  if (bytes.byteLength > MAX_WORKFLOW_PACKAGE_BYTES) throw packageSizeError();
  try {
    // Retain a BOM if supplied so the server, rather than the browser, decides
    // whether this exact package is accepted. No JSON numeric/key coercion occurs.
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(
      bytes,
    );
  } catch {
    throw new Error("The workflow package must contain valid UTF-8 text.");
  }
}

export async function workflowExportText(
  workflowId: string,
  purpose: "duplicate" | "download" = "duplicate",
): Promise<string> {
  let response: Response;
  try {
    response = await fetch(
      `/api/v1/workflows/${encodeURIComponent(workflowId)}/export`,
      {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      },
    );
  } catch {
    throw new ApiError(0, "DEPENDENCY_UNAVAILABLE");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const error =
      typeof body === "object" &&
      body !== null &&
      "error" in body &&
      typeof body.error === "object" &&
      body.error !== null
        ? body.error
        : {};
    throw new ApiError(
      response.status,
      "code" in error && typeof error.code === "string"
        ? error.code
        : "REQUEST_FAILED",
      readIssues("issues" in error ? error.issues : undefined),
    );
  }
  const announced = response.headers.get("Content-Length");
  if (
    purpose === "duplicate" &&
    announced &&
    /^\d+$/.test(announced) &&
    Number(announced) > MAX_WORKFLOW_PACKAGE_BYTES
  ) {
    await response.body?.cancel().catch(() => undefined);
    throw packageSizeError();
  }
  if (!response.body) throw new ApiError(0, "DEPENDENCY_UNAVAILABLE");
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  let size = 0;
  const parts: string[] = [];
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (purpose === "duplicate" && size > MAX_WORKFLOW_PACKAGE_BYTES)
        throw packageSizeError();
      parts.push(decoder.decode(value, { stream: true }));
    }
    parts.push(decoder.decode());
    if (!size)
      throw new PackageReadError("The exported workflow package is empty.");
    return parts.join("");
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    if (error instanceof PackageReadError) throw error;
    throw new PackageReadError(
      "The workflow package could not be read as UTF-8 text. Try again.",
    );
  } finally {
    reader.releaseLock();
  }
}

export async function previewWorkflowImport(
  workspaceId: string,
  csrf: string,
  raw: string,
): Promise<ImportPreview> {
  return (
    await mutate<ImportPreview>(
      `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/workflow-import-preview`,
      csrf,
      { package_json: raw },
    )
  ).value;
}

export async function inspectWorkflowPackage(
  read: () => Promise<string>,
  preview: (raw: string) => Promise<ImportPreview>,
  current: () => boolean,
  onCaptured?: (raw: string) => void,
): Promise<{ raw: string; preview: ImportPreview } | null> {
  const raw = await read();
  if (!current()) return null;
  onCaptured?.(raw);
  if (!current()) return null;
  const result = await preview(raw);
  return current() ? { raw, preview: result } : null;
}

export function copyWorkflowName(name: string): string {
  return `${Array.from(name).slice(0, 193).join("")} (copy)`;
}

export function importNameValid(name: string): boolean {
  return name.trim().length > 0 && Array.from(name.trim()).length <= 200;
}

export function importIdentity(
  previous: CommandIdentity | null,
  workspaceId: string,
  actorId: string,
  payload: WorkflowImportRequest,
): CommandIdentity {
  return commandIdentity(
    previous,
    JSON.stringify([workspaceId, actorId, payload]),
  );
}

export async function importWorkflowDraft(
  workspaceId: string,
  csrf: string,
  payload: WorkflowImportRequest,
  key: string,
): Promise<CreatedWorkflow> {
  return (
    await mutate<CreatedWorkflow>(
      `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/workflow-imports`,
      csrf,
      payload,
      { key },
    )
  ).value;
}
