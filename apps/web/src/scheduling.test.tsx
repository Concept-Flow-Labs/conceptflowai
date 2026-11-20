import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { ReactNode } from "react";
import fixture from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import {
  failureMessage,
  type Artifact,
  type Preview,
  type Revision,
} from "./api";
import {
  activationReviewKey,
  buildRecurrence,
  canManageRepeating,
  collectionCanEnroll,
  collectionColumns,
  collectionMatchesRevision,
  collectionPolicyValid,
  inputReleaseKey,
  recurrenceLabel,
  pinnedOccurrencePreview,
  scheduleCanActivate,
  type InputCollection,
  type InputItem,
  type RecurrenceForm,
  type Schedule,
  type SchedulePreview,
  type ScheduleOccurrence,
} from "./scheduling";
import {
  ArchivedSchedulePauseNotice,
  CollectionScope,
  InputItemRow,
  OccurrenceHistory,
  OccurrencePreview,
  RecurrenceEditor,
  RepeatingDisabled,
} from "./SchedulingViews";
import { XLSX_MEDIA_TYPE } from "./spreadsheets";
import { ArchivedWorkflowNotice } from "./WorkflowLifecycleViews";

const now = Date.parse("2026-11-19T12:00:00Z");
const form: RecurrenceForm = {
  kind: "daily",
  timezone: "Europe/Berlin",
  localTime: "09:00",
  intervalMinutes: 60,
  anchorUtc: "2026-11-19T12:00",
  weekdays: [4, 0],
  dayOfMonth: 31,
};
const collection: InputCollection = {
  id: "collection",
  workspace_id: "workspace",
  owner_user_id: "owner",
  name: "Monthly sales",
  source_format: "csv",
  required_columns: ["region", "product", "revenue"],
  sheet_name: null,
  header_row: 1,
  max_size_bytes: 26214400,
  policy_version: 1,
  policy_hash: "c".repeat(64),
  state: "ACTIVE",
  state_version: 1,
  created_at: "2026-11-19T11:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
};
const artifact: Artifact = {
  id: "artifact",
  workspace_id: "workspace",
  file_name: "sales.csv",
  media_type: "text/csv",
  size_bytes: 100,
  sha256: "a".repeat(64),
  state: "READY",
  error_code: null,
  expires_at: "2026-12-19T12:00:00Z",
  upload_expires_at: "2026-12-19T12:00:00Z",
  validation_policy: "csv-structural-v1",
};
const preview: Preview = {
  columns: ["region", "product", "revenue"],
  rows: [],
  row_count: 3,
  truncated: false,
};
const revision: Revision = {
  id: "revision",
  workspace_id: "workspace",
  workflow_id: "workflow",
  revision: 2,
  definition: structuredClone(fixture),
  definition_hash: "d".repeat(64),
  execution_hash: "e".repeat(64),
  execution_available: true,
  pinned_dependencies: [],
  publisher_user_id: "owner",
  created_at: "2026-11-19T11:00:00Z",
};
const schedule: Schedule = {
  id: "schedule",
  workspace_id: "workspace",
  owner_user_id: "owner",
  workflow_id: "workflow",
  revision: 2,
  execution_hash: revision.execution_hash,
  collection_id: "collection",
  collection_policy_version: 1,
  collection_policy_hash: collection.policy_hash,
  source_node_id: "parse",
  input_pointer: "/sales_file",
  recurrence: buildRecurrence(form),
  run_timeout_seconds: 1800,
  max_active_runs: 4,
  max_artifact_bytes: 10485760,
  scope_hash: "s".repeat(64),
  misfire_grace_seconds: 300,
  state: "DRAFT",
  state_version: 1,
  next_due_at: null,
  authorized_at: null,
  error_code: null,
  created_at: "2026-11-19T11:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
};
const item: InputItem = {
  id: "item",
  workspace_id: "workspace",
  owner_user_id: "owner",
  collection_id: "collection",
  artifact_id: "artifact",
  artifact_sha256: artifact.sha256!,
  artifact_size_bytes: 100,
  row_count: 3,
  media_type: "text/csv",
  columns: ["region", "revenue"],
  state: "NEEDS_ATTENTION",
  state_version: 3,
  reserved_run_id: "old-run",
  error_code: null,
  consumed_at: null,
  finalized_at: "2026-11-19T11:00:00Z",
  created_at: "2026-11-19T11:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
};
const occurrencePreview: SchedulePreview = {
  occurrences: [
    {
      scheduled_for: "2026-11-20T08:00:00Z",
      local_time: "2026-11-20T09:00:00+01:00",
    },
  ],
  horizon: "1970–2100 UTC",
  gap_policy: "skip",
  fold_policy: "earlier",
  misfire_grace_seconds: 900,
};
function render(node: ReactNode) {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}

describe("explicit recurrence construction", () => {
  it("requires a timezone instead of permanently inferring it from the browser", () => {
    expect(() => buildRecurrence({ ...form, timezone: "" })).toThrow(
      "explicit IANA",
    );
    expect(buildRecurrence(form)).toEqual({
      kind: "daily",
      timezone: "Europe/Berlin",
      local_time: "09:00",
    });
  });
  it("uses explicit UTC anchors for elapsed intervals and rejects calendar rollover", () => {
    expect(buildRecurrence({ ...form, kind: "interval" })).toEqual({
      kind: "interval",
      timezone: "Europe/Berlin",
      interval_minutes: 60,
      anchor: "2026-11-19T12:00:00.000Z",
    });
    for (const intervalMinutes of [0, 4, 525601, 1.5, Number.NaN])
      expect(() =>
        buildRecurrence({ ...form, kind: "interval", intervalMinutes }),
      ).toThrow("interval");
    for (const anchorUtc of [
      "2026-02-30T12:00",
      "1969-12-31T23:59",
      "2101-01-01T00:00",
      "2026-11-19T12:00Z",
      "",
    ])
      expect(() =>
        buildRecurrence({ ...form, kind: "interval", anchorUtc }),
      ).toThrow("UTC interval anchor");
  });
  it.each(["24:00", "09:60", "9:00", "", "12:30:30"])(
    "rejects invalid wall-clock time %s",
    (localTime) =>
      expect(() => buildRecurrence({ ...form, localTime })).toThrow("HH:MM"),
  );
  it("keeps weekly Monday=0 semantics and never clamps monthly day31 to month end", () => {
    expect(buildRecurrence({ ...form, kind: "weekly" })).toMatchObject({
      weekdays: [0, 4],
    });
    expect(form.weekdays).toEqual([4, 0]);
    for (const weekdays of [[], [0, 0], [7], [-1], [1.5]])
      expect(() =>
        buildRecurrence({ ...form, kind: "weekly", weekdays }),
      ).toThrow("weekday");
    expect(buildRecurrence({ ...form, kind: "monthly" })).toEqual({
      kind: "monthly",
      timezone: "Europe/Berlin",
      local_time: "09:00",
      day_of_month: 31,
    });
    for (const dayOfMonth of [0, 32, 1.5, Number.NaN])
      expect(() =>
        buildRecurrence({ ...form, kind: "monthly", dayOfMonth }),
      ).toThrow("day of month");
    expect(recurrenceLabel(buildRecurrence({ ...form, kind: "weekly" }))).toBe(
      "Monday, Friday at 09:00 Europe/Berlin",
    );
  });
  it("renders interval, daily and monthly descriptions without implying automatic activation", () => {
    expect(recurrenceLabel(buildRecurrence(form))).toContain(
      "Every day at 09:00 Europe/Berlin",
    );
    expect(
      recurrenceLabel(buildRecurrence({ ...form, kind: "interval" })),
    ).toContain("anchored at 2026-11-19T12:00:00.000Z");
    expect(
      recurrenceLabel(buildRecurrence({ ...form, kind: "monthly" })),
    ).toContain("Day 31");
  });
});

describe("immutable collection source policies and enrollment", () => {
  it("preserves exact column names including commas and prototype-looking names", () => {
    expect(
      collectionColumns(" Net revenue \nregion,name\nconstructor\n__proto__\n"),
    ).toEqual([" Net revenue ", "region,name", "constructor", "__proto__"]);
    for (const text of ["region\nregion", "  ", "x".repeat(201)])
      expect(() => collectionColumns(text)).toThrow("distinct nonempty");
  });
  it("enforces format, source selection and whole-byte upload bounds", () => {
    expect(collectionPolicyValid("csv", "", 1, 100, 1000)).toBe(true);
    expect(collectionPolicyValid("xlsx", "Sales", 20, 100, 1000)).toBe(true);
    for (const values of [
      ["xlsx", "", 1, 100, 1000],
      ["xlsx", "Sales", 21, 100, 1000],
      ["csv", "", 1, 1001, 1000],
      ["csv", "", 1, 0, 1000],
      ["csv", "", 1, 1.5, 1000],
    ] as const)
      expect(
        collectionPolicyValid(
          values[0],
          values[1],
          values[2],
          values[3],
          values[4],
        ),
      ).toBe(false);
  });
  it("permits only a ready unexpired matching file with all declared columns", () => {
    expect(collectionCanEnroll(collection, artifact, preview, now)).toBe(true);
    for (const change of [
      { state: "SCAN_PENDING" },
      { media_type: XLSX_MEDIA_TYPE },
      { expires_at: new Date(now).toISOString() },
      { size_bytes: 26214401 },
      { size_bytes: 0 },
    ])
      expect(
        collectionCanEnroll(
          collection,
          { ...artifact, ...change },
          preview,
          now,
        ),
      ).toBe(false);
    expect(
      collectionCanEnroll(
        { ...collection, state: "PAUSED" },
        artifact,
        preview,
        now,
      ),
    ).toBe(false);
    expect(collectionCanEnroll(collection, artifact, undefined, now)).toBe(
      false,
    );
    expect(
      collectionCanEnroll(
        collection,
        artifact,
        { ...preview, columns: ["region"] },
        now,
      ),
    ).toBe(false);
    const workbook = {
      ...collection,
      source_format: "xlsx" as const,
      sheet_name: "Sales",
      header_row: 2,
    };
    const file = { ...artifact, media_type: XLSX_MEDIA_TYPE };
    const selected = {
      ...preview,
      source_format: "xlsx" as const,
      sheet_name: "Sales",
      header_row: 2,
    };
    expect(collectionCanEnroll(workbook, file, selected, now)).toBe(true);
    expect(
      collectionCanEnroll(workbook, file, { ...selected, header_row: 1 }, now),
    ).toBe(false);
    expect(
      collectionCanEnroll(
        workbook,
        file,
        { ...selected, sheet_name: "Other" },
        now,
      ),
    ).toBe(false);
  });
  it("requires a compatible published single-source input without guessing a changed header", () => {
    expect(collectionMatchesRevision(collection, revision)).toBe(true);
    expect(
      collectionMatchesRevision(
        { ...collection, required_columns: ["region"] },
        revision,
      ),
    ).toBe(false);
    expect(
      collectionMatchesRevision({ ...collection, state: "PAUSED" }, revision),
    ).toBe(false);
    const xlsx = structuredClone(revision);
    const definition = xlsx.definition as unknown as typeof fixture;
    definition.nodes[0].type = "file.read_xlsx";
    Object.assign(definition.nodes[0].config, {
      sheet_name: "Sales",
      header_row: 2,
    });
    const workbook = {
      ...collection,
      source_format: "xlsx" as const,
      sheet_name: "Sales",
      header_row: 2,
    };
    expect(collectionMatchesRevision(workbook, xlsx)).toBe(true);
    expect(
      collectionMatchesRevision({ ...workbook, sheet_name: "Other" }, xlsx),
    ).toBe(false);
    expect(
      collectionMatchesRevision({ ...workbook, header_row: 1 }, xlsx),
    ).toBe(false);
    expect(collectionMatchesRevision(collection, xlsx)).toBe(false);
    const literal = structuredClone(revision);
    (literal.definition.nodes as Record<string, unknown>[])[0].inputs = {
      artifact_id: { source: "literal", value: "private" },
    };
    expect(collectionMatchesRevision(collection, literal)).toBe(false);
  });
});

describe("explicit scoped activation and input recovery", () => {
  it("reviews the binding's pinned missed-run grace rather than a broader current global preview", () => {
    const bounded = pinnedOccurrencePreview(
      occurrencePreview,
      schedule.misfire_grace_seconds,
    )!;
    expect(bounded.misfire_grace_seconds).toBe(300);
    expect(occurrencePreview.misfire_grace_seconds).toBe(900);
    expect(bounded.occurrences).toEqual(occurrencePreview.occurrences);
    expect(render(<OccurrencePreview preview={bounded} />)).toContain(
      "within 5 minutes",
    );
    expect(activationReviewKey(schedule, '"1"', collection, bounded)).not.toBe(
      activationReviewKey(schedule, '"1"', collection, occurrencePreview),
    );
    for (const bound of [-1, 901, 1.5, Number.NaN])
      expect(pinnedOccurrencePreview(occurrencePreview, bound)).toBeUndefined();
    expect(
      pinnedOccurrencePreview(occurrencePreview, 0)?.misfire_grace_seconds,
    ).toBe(0);
  });
  it("restricts management roles while preserving disabled-feature recovery guidance", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(canManageRepeating(role)).toBe(true);
    for (const role of ["operator", "viewer", ""])
      expect(canManageRepeating(role)).toBe(false);
    const html = render(<RepeatingDisabled />);
    expect(html).toContain(
      "Pause and eligible input-release controls remain available",
    );
    expect(html).not.toContain("<button");
  });
  it("permits activation only from reviewed inactive states with matching owned collection authority", () => {
    for (const state of ["DRAFT", "PAUSED", "NEEDS_ATTENTION"])
      expect(scheduleCanActivate({ ...schedule, state }, collection)).toBe(
        true,
      );
    expect(
      scheduleCanActivate({ ...schedule, state: "ACTIVE" }, collection),
    ).toBe(false);
    expect(scheduleCanActivate(schedule, undefined)).toBe(false);
    for (const change of [
      { id: "other" },
      { workspace_id: "other" },
      { owner_user_id: "other" },
      { state: "PAUSED" },
      { policy_version: 2 },
      { policy_hash: "changed" },
    ])
      expect(scheduleCanActivate(schedule, { ...collection, ...change })).toBe(
        false,
      );
  });
  it("invalidates activation review on exact ETag, scope, collection state/version or occurrence-preview changes", () => {
    const key = activationReviewKey(
      schedule,
      '"1"',
      collection,
      occurrencePreview,
    );
    expect(
      activationReviewKey(
        structuredClone(schedule),
        '"1"',
        structuredClone(collection),
        structuredClone(occurrencePreview),
      ),
    ).toBe(key);
    expect(
      activationReviewKey(schedule, '"2"', collection, occurrencePreview),
    ).not.toBe(key);
    expect(
      activationReviewKey(
        { ...schedule, scope_hash: "changed" },
        '"1"',
        collection,
        occurrencePreview,
      ),
    ).not.toBe(key);
    expect(
      activationReviewKey(
        { ...schedule, state_version: 2 },
        '"1"',
        collection,
        occurrencePreview,
      ),
    ).not.toBe(key);
    for (const change of [
      { state: "PAUSED" },
      { state_version: 3 },
      { policy_version: 2 },
      { policy_hash: "changed" },
    ])
      expect(
        activationReviewKey(
          schedule,
          '"1"',
          { ...collection, ...change },
          occurrencePreview,
        ),
      ).not.toBe(key);
    expect(
      activationReviewKey(schedule, '"1"', collection, {
        ...occurrencePreview,
        occurrences: [],
      }),
    ).not.toBe(key);
  });
  it("binds release confirmation to the exact item version and former run assignment", () => {
    const key = inputReleaseKey(item);
    expect(inputReleaseKey({ ...item, state_version: 4 })).not.toBe(key);
    expect(inputReleaseKey({ ...item, reserved_run_id: "new-run" })).not.toBe(
      key,
    );
    const unconfirmed = render(
      <InputItemRow
        item={item}
        canRelease
        pending={false}
        confirmation=""
        onConfirm={() => {}}
        onRelease={() => {}}
      />,
    );
    expect(unconfirmed).toContain('disabled=""');
    expect(unconfirmed).toContain("server verifies those conditions");
    const confirmed = render(
      <InputItemRow
        item={item}
        canRelease
        pending={false}
        confirmation={key}
        onConfirm={() => {}}
        onRelease={() => {}}
      />,
    );
    expect(confirmed).toContain('checked=""');
    expect(confirmed).not.toContain('disabled=""');
    expect(confirmed).toContain("/app/runs/old-run");
    expect(confirmed).toContain("3 data rows");
    const consumed = render(
      <InputItemRow
        item={{ ...item, state: "CONSUMED", consumed_at: item.finalized_at }}
        canRelease
        pending={false}
        confirmation={key}
        onConfirm={() => {}}
        onRelease={() => {}}
      />,
    );
    expect(consumed).not.toContain("Release unconsumed input");
    expect(consumed).toContain("does not automatically put this file back");
  });
});

describe("recurrence and occurrence review rendering", () => {
  it.each(["ARCHIVED", "ACTIVE"])(
    "keeps the archived schedule pause reason historical when its workflow is %s",
    (state) => {
      const html = render(
        <>
          {state === "ARCHIVED" && <ArchivedWorkflowNotice />}
          <ArchivedSchedulePauseNotice />
        </>,
      );
      expect(html).toContain("Archiving paused this schedule");
      expect(html).toContain(
        "Restoring the workflow leaves this schedule paused",
      );
      expect(html).toContain("explicitly activate it");
      if (state === "ACTIVE") {
        expect(html).not.toContain("This workflow is archived");
        expect(html).not.toContain("Restore it before");
      } else {
        expect(html).toContain("This workflow is archived");
      }
    },
  );
  it("uses server occurrence instants/offsets and discloses DST/misfire/overlap policies", () => {
    const html = render(<OccurrencePreview preview={occurrencePreview} />);
    expect(html).toContain("2026-11-20 08:00:00 UTC");
    expect(html).toContain("2026-11-20T09:00:00+01:00");
    expect(html).toContain("Nonexistent local times are skipped");
    expect(html).toContain("earlier offset");
    expect(html).toContain("within 15 minutes");
    expect(html).toContain("One active run per workflow");
  });
  it("keeps all four cadence controls keyboard accessible and timezone choice empty until explicit entry", () => {
    const weekly = render(
      <RecurrenceEditor
        value={{ ...form, kind: "weekly", timezone: "", weekdays: [] }}
        disabled={false}
        onChange={() => {}}
      />,
    );
    expect(weekly).toContain('for="schedule-zone"');
    expect(weekly).toContain('id="schedule-zone" required=""');
    expect(weekly).toContain("Monday");
    expect(weekly).not.toContain('checked=""');
    const monthly = render(
      <RecurrenceEditor
        value={{ ...form, kind: "monthly" }}
        disabled={false}
        onChange={() => {}}
      />,
    );
    expect(monthly).toContain("Months without that day are skipped");
    const interval = render(
      <RecurrenceEditor
        value={{ ...form, kind: "interval" }}
        disabled
        onChange={() => {}}
      />,
    );
    expect(interval).toContain('<fieldset class="planning-form" disabled="">');
    expect(interval).toContain("Interval anchor (UTC)");
  });
  it("renders collection policy separately from uploaded samples and treats empty input as a skipped occurrence", () => {
    const scope = render(
      <CollectionScope
        collection={{ ...collection, name: "<script>file</script>" }}
      />,
    );
    expect(scope).toContain("oldest finalized first");
    expect(scope).toContain("never reuse the last file automatically");
    const skipped: ScheduleOccurrence = {
      id: "occurrence",
      workspace_id: "workspace",
      owner_user_id: "owner",
      binding_id: "schedule",
      binding_version: 1,
      scheduled_for: "2026-11-20T08:00:00Z",
      state: "SKIPPED",
      skipped_count: 1,
      error_code: "SCHEDULE_NO_INPUT",
      run_id: null,
      item_id: null,
      created_at: "2026-11-20T08:00:00Z",
    };
    const html = render(
      <OccurrenceHistory items={[skipped]} collectionId="collection" />,
    );
    expect(html).toContain("skipped without creating a run");
    expect(html).not.toContain("Open workflow run");
    const accepted = render(
      <OccurrenceHistory
        items={[
          {
            ...skipped,
            state: "ACCEPTED",
            error_code: null,
            run_id: "run",
            item_id: "item",
          },
        ]}
        collectionId="collection"
      />,
    );
    expect(accepted).toContain("/app/runs/run");
    expect(accepted).toContain("/app/inputs/collection#item-item");
    expect(
      render(<OccurrenceHistory items={[]} collectionId="collection" />),
    ).toContain("not a failed run");
  });
  it("maps state races and skipped outcomes to safe actionable messages", () => {
    expect(failureMessage("WORKFLOW_ARCHIVED")).toContain(
      "This workflow is archived. Restore it before changing it",
    );
    expect(failureMessage("SCHEDULE_STATE_CONFLICT")).toContain(
      "Refresh its current state",
    );
    expect(failureMessage("SCHEDULE_OVERLAP")).toContain(
      "overlapping occurrence was skipped",
    );
    expect(failureMessage("SCHEDULE_MISFIRE")).toContain("grace window");
  });
});
