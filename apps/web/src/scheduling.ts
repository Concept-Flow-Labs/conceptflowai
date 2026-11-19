import type { Artifact, Preview, Revision } from "./api";
import { XLSX_MEDIA_TYPE, validSheetSelection } from "./spreadsheets";
import type { components, paths } from "./generated/api";
export type InputCollection = components["schemas"]["InputCollectionView"];
export type InputItem = components["schemas"]["InputItemView"];
export type Recurrence = components["schemas"]["Recurrence"];
export type Schedule = components["schemas"]["ScheduleView"];
export type ScheduleOccurrence =
  components["schemas"]["ScheduleOccurrenceView"];
export type SchedulePreview = components["schemas"]["PreviewView"];
export type CollectionCreateRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/input-collections"]["post"]["requestBody"]
>["content"]["application/json"];
export type ScheduleCreateRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/schedules"]["post"]["requestBody"]
>["content"]["application/json"];
export interface RecurrenceForm {
  kind: Recurrence["kind"];
  timezone: string;
  localTime: string;
  intervalMinutes: number;
  anchorUtc: string;
  weekdays: number[];
  dayOfMonth: number;
}
export function canManageRepeating(role: string): boolean {
  return ["owner", "admin", "builder"].includes(role);
}
export const weekdays = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];
export function buildRecurrence(form: RecurrenceForm): Recurrence {
  if (!["interval", "daily", "weekly", "monthly"].includes(form.kind))
    throw new Error("Choose a supported recurrence.");
  const timezone = form.timezone.trim();
  if (!timezone || timezone.length > 100)
    throw new Error("Choose an explicit IANA timezone.");
  if (form.kind === "interval") {
    if (
      !Number.isInteger(form.intervalMinutes) ||
      form.intervalMinutes < 5 ||
      form.intervalMinutes > 525600
    )
      throw new Error("Choose an interval from 5 to 525,600 whole minutes.");
    if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(form.anchorUtc))
      throw new Error("Choose an explicit UTC interval anchor.");
    const instant = new Date(form.anchorUtc + ":00Z");
    if (
      !Number.isFinite(instant.getTime()) ||
      instant.toISOString().slice(0, 16) !== form.anchorUtc ||
      instant.getUTCFullYear() < 1970 ||
      instant.getUTCFullYear() > 2100
    )
      throw new Error("Choose a valid UTC interval anchor in 1970–2100.");
    return {
      kind: "interval",
      timezone,
      interval_minutes: form.intervalMinutes,
      anchor: instant.toISOString(),
    };
  }
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(form.localTime))
    throw new Error("Choose a local time in HH:MM form.");
  if (form.kind === "weekly") {
    if (
      !form.weekdays.length ||
      new Set(form.weekdays).size !== form.weekdays.length ||
      form.weekdays.some((day) => !Number.isInteger(day) || day < 0 || day > 6)
    )
      throw new Error("Choose at least one distinct weekday.");
    return {
      kind: "weekly",
      timezone,
      local_time: form.localTime,
      weekdays: [...form.weekdays].sort((a, b) => a - b),
    };
  }
  if (form.kind === "monthly") {
    if (
      !Number.isInteger(form.dayOfMonth) ||
      form.dayOfMonth < 1 ||
      form.dayOfMonth > 31
    )
      throw new Error("Choose a day of month from 1 to 31.");
    return {
      kind: "monthly",
      timezone,
      local_time: form.localTime,
      day_of_month: form.dayOfMonth,
    };
  }
  return { kind: "daily", timezone, local_time: form.localTime };
}
export function recurrenceLabel(rule: Recurrence): string {
  if (rule.kind === "interval")
    return `Every ${rule.interval_minutes.toLocaleString("en-US")} minutes, anchored at ${rule.anchor}, displayed in ${rule.timezone}`;
  const cadence =
    rule.kind === "daily"
      ? "Every day"
      : rule.kind === "monthly"
        ? `Day ${rule.day_of_month} of each month`
        : rule.weekdays.map((day) => weekdays[day]).join(", ");
  return `${cadence} at ${rule.local_time} ${rule.timezone}`;
}
export function collectionColumns(text: string): string[] {
  const columns = text.split(/\r?\n/).filter((line) => line !== "");
  if (
    columns.length > 200 ||
    new Set(columns).size !== columns.length ||
    columns.some((column) => !column.trim() || Array.from(column).length > 200)
  )
    throw new Error(
      "Use distinct nonempty column names, one per line (at most 200).",
    );
  return columns;
}
export function collectionPolicyValid(
  format: "csv" | "xlsx",
  sheetName: string,
  headerRow: number,
  maxBytes: number,
  uploadLimit: number,
): boolean {
  return (
    ["csv", "xlsx"].includes(format) &&
    Number.isSafeInteger(maxBytes) &&
    maxBytes >= 1 &&
    maxBytes <= Math.min(uploadLimit, 26214400) &&
    (format === "csv" || validSheetSelection({ sheetName, headerRow }))
  );
}
export function collectionCanEnroll(
  collection: InputCollection,
  artifact: Artifact | undefined,
  preview: Preview | undefined,
  now = Date.now(),
): boolean {
  return (
    collection.state === "ACTIVE" &&
    !!artifact &&
    artifact.workspace_id === collection.workspace_id &&
    artifact.state === "READY" &&
    Number.isSafeInteger(artifact.size_bytes) &&
    artifact.size_bytes > 0 &&
    Date.parse(artifact.expires_at) > now &&
    artifact.size_bytes <= collection.max_size_bytes &&
    artifact.media_type ===
      (collection.source_format === "csv" ? "text/csv" : XLSX_MEDIA_TYPE) &&
    !!preview &&
    collection.required_columns.every((column) =>
      preview.columns.some(
        (value) => (typeof value === "string" ? value : value.name) === column,
      ),
    ) &&
    (collection.source_format === "csv"
      ? preview.source_format !== "xlsx"
      : preview.source_format === "xlsx" &&
        preview.sheet_name === collection.sheet_name &&
        preview.header_row === collection.header_row)
  );
}
export function collectionMatchesRevision(
  collection: InputCollection,
  revision: Revision,
): boolean {
  const nodes = revision.definition.nodes;
  if (!Array.isArray(nodes)) return false;
  const sources = nodes.filter(
    (node) =>
      node &&
      typeof node === "object" &&
      ["file.read_csv", "file.read_xlsx"].includes(
        String((node as Record<string, unknown>).type),
      ),
  ) as {
    id: string;
    type: string;
    config: Record<string, unknown>;
    inputs: Record<string, unknown>;
  }[];
  if (
    sources.length !== 1 ||
    revision.definition.entry_node_id !== sources[0].id ||
    sources[0].type !== `file.read_${collection.source_format}`
  )
    return false;
  const required = sources[0].config.required_columns;
  const binding = sources[0].inputs?.artifact_id as
    Record<string, unknown> | undefined;
  if (
    binding?.source !== "input" ||
    typeof binding.pointer !== "string" ||
    !/^\/(?:[^~/]|~[01])+$/.test(binding.pointer)
  )
    return false;
  const name = binding.pointer
    .slice(1)
    .replaceAll("~1", "/")
    .replaceAll("~0", "~");
  const schema = revision.definition.input_schema as
    Record<string, unknown> | undefined;
  const properties = schema?.properties as Record<string, unknown> | undefined;
  if (
    !schema ||
    schema.additionalProperties !== false ||
    !Array.isArray(schema.required) ||
    schema.required.length !== 1 ||
    schema.required[0] !== name ||
    !properties ||
    Object.keys(properties).length !== 1 ||
    !Object.hasOwn(properties, name)
  )
    return false;
  return (
    collection.state === "ACTIVE" &&
    Array.isArray(required) &&
    required.every(
      (column) =>
        typeof column === "string" &&
        collection.required_columns.includes(column),
    ) &&
    (collection.source_format === "csv" ||
      (sources[0].config.sheet_name === collection.sheet_name &&
        sources[0].config.header_row === collection.header_row))
  );
}
export function scheduleCanActivate(
  schedule: Schedule,
  collection: InputCollection | undefined,
): boolean {
  return (
    ["DRAFT", "PAUSED", "NEEDS_ATTENTION"].includes(schedule.state) &&
    !!collection &&
    collection.workspace_id === schedule.workspace_id &&
    collection.owner_user_id === schedule.owner_user_id &&
    collection.state === "ACTIVE" &&
    collection.id === schedule.collection_id &&
    collection.policy_version === schedule.collection_policy_version &&
    collection.policy_hash === schedule.collection_policy_hash
  );
}
export function activationReviewKey(
  schedule: Schedule,
  etag: string | null,
  collection: InputCollection | undefined,
  preview: SchedulePreview | undefined,
): string {
  return JSON.stringify([
    schedule.id,
    schedule.state_version,
    schedule.scope_hash,
    etag,
    collection?.policy_hash,
    collection?.policy_version,
    collection?.state,
    collection?.state_version,
    preview,
  ]);
}
export function pinnedOccurrencePreview(
  preview: SchedulePreview,
  graceSeconds: number,
): SchedulePreview | undefined {
  return Number.isInteger(graceSeconds) &&
    graceSeconds >= 0 &&
    graceSeconds <= 900
    ? { ...preview, misfire_grace_seconds: graceSeconds }
    : undefined;
}
export function inputReleaseKey(item: InputItem): string {
  return JSON.stringify([item.id, item.state_version, item.reserved_run_id]);
}
