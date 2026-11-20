import { ApiError } from "./api";

export const resultDownloadLabels = {
  json: "JSON file",
  pdf: "PDF document",
  file: "File returned by step",
} as const;

export function resultDownloadFormat(ui?: Record<string, unknown>) {
  const format = ui?.result_download_format;
  return format === "pdf" || format === "file" ? format : "json";
}

export async function downloadRunResult(
  runId: string,
  format: keyof typeof resultDownloadLabels,
) {
  const response = await fetch(
    `/api/v1/runs/${encodeURIComponent(runId)}/result/${format}`,
    { credentials: "same-origin", cache: "no-store" },
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error?.code ?? "REQUEST_FAILED");
  }
  const filename = response.headers
    .get("Content-Disposition")
    ?.match(/filename="([^"]+)"/)?.[1];
  if (!filename) throw new Error("The download is missing its file name.");
  const url = URL.createObjectURL(await response.blob());
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
