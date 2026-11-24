import { afterEach, describe, expect, it, vi } from "vitest";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import { uploadCsv } from "./api";
import { functionProposalCurrent } from "./functionRuns";
import {
  planningActive,
  planningCanApply,
  planningQuestionsReady,
  type PlanningJob,
  type PlanningResult,
} from "./planning";

const now = Date.parse("2026-11-19T12:00:00Z");
const result: PlanningResult = {
  response_schema_version: "1.0",
  kind: "proposal",
  summary: "Summarize revenue by region.",
  questions: [],
  blockers: [],
  assumptions: ["Use exact decimal revenue totals."],
  capabilities_needed: ["artifact.read", "artifact.write"],
  proposal: {
    mode: "create",
    definition: structuredClone(golden),
    operations: [],
    definition_hash: "a".repeat(64),
    changes: [
      {
        kind: "add_step",
        label: "Calculate grouped totals",
        before: null,
        after: "Sum revenue as revenue_total",
      },
    ],
    draft_edit_token: null,
  },
};
export function planningJob(changes: Partial<PlanningJob> = {}): PlanningJob {
  return {
    id: "planning-job",
    workspace_id: "workspace",
    workflow_id: "reserved-workflow",
    target_workflow_id: null,
    parent_job_id: null,
    provider: "remote",
    model: "pinned-model",
    policy_version: "1.0",
    state: "SUCCEEDED",
    state_version: 2,
    attempts: 1,
    max_attempts: 3,
    result_kind: "proposal",
    result_hash: "b".repeat(64),
    result: structuredClone(result),
    error_code: null,
    created_at: "2026-11-19T11:00:00Z",
    started_at: "2026-11-19T11:00:01Z",
    finished_at: "2026-11-19T11:00:02Z",
    retain_until: "2026-12-19T11:00:00Z",
    applied_workflow_id: null,
    applied_draft_edit_token: null,
    charged_tokens: 200,
    reserved_tokens: 6000,
    charged_cost_microusd: null,
    reserved_cost_microusd: null,
    cost_mode: "token_only",
    usage_anomaly: false,
    ...changes,
  };
}
afterEach(() => vi.unstubAllGlobals());

describe("planning capability and application policies", () => {
  it("polls only active durable job states", () => {
    expect(planningActive("QUEUED")).toBe(true);
    expect(planningActive("RUNNING")).toBe(true);
    for (const state of ["SUCCEEDED", "FAILED", "CANCELLED"])
      expect(planningActive(state)).toBe(false);
  });
  it("permits only retained, validated, unapplied proposals without blockers", () => {
    expect(planningCanApply(planningJob(), now)).toBe(true);
    for (const state of ["QUEUED", "RUNNING", "FAILED", "CANCELLED"])
      expect(planningCanApply(planningJob({ state }), now)).toBe(false);
    expect(planningCanApply(planningJob({ result_hash: null }), now)).toBe(
      false,
    );
    expect(planningCanApply(planningJob({ result: null }), now)).toBe(false);
    expect(
      planningCanApply(planningJob({ applied_workflow_id: "saved" }), now),
    ).toBe(false);
    expect(
      planningCanApply(
        planningJob({ retain_until: "2026-11-18T12:00:00Z" }),
        now,
      ),
    ).toBe(false);
    expect(
      planningCanApply(
        planningJob({ result: { ...result, blockers: ["Missing setup"] } }),
        now,
      ),
    ).toBe(false);
    for (const kind of ["clarification", "unsupported", "explanation"] as const)
      expect(
        planningCanApply(planningJob({ result: { ...result, kind } }), now),
      ).toBe(false);
  });
  it("applies a function proposal only while its saved draft is current", () => {
    const job = planningJob({
      result: {
        ...result,
        proposal: {
          ...result.proposal!,
          mode: "patch",
          draft_edit_token: "saved",
        },
      },
    });
    expect(functionProposalCurrent(job, "saved", now)).toBe(true);
    expect(functionProposalCurrent(job, "newer", now)).toBe(false);
    expect(
      functionProposalCurrent(
        { ...job, applied_workflow_id: "workflow" },
        "saved",
        now,
      ),
    ).toBe(false);
  });
});

describe("context consent and questions", () => {
  it("does not preselect business answers and validates required answers and allowed choices", () => {
    const questions = [
      {
        id: "revenue",
        label: "Which revenue column?",
        choices: ["net_sales", "gross_sales"],
        required: true,
      },
      { id: "note", label: "Optional note", choices: [], required: false },
    ];
    expect(planningQuestionsReady(questions, {})).toBe(false);
    expect(planningQuestionsReady(questions, { revenue: "net_sales" })).toBe(
      true,
    );
    expect(planningQuestionsReady(questions, { revenue: "invented" })).toBe(
      false,
    );
    expect(
      planningQuestionsReady(questions, {
        revenue: "net_sales",
        note: "x".repeat(1001),
      }),
    ).toBe(false);
    expect(planningQuestionsReady([], {})).toBe(false);
    expect(planningQuestionsReady([{ ...questions[1] }], {})).toBe(false);
  });
});

describe("shared private CSV context upload", () => {
  it("uses the same bounded signed PUT flow without browser credentials or forbidden Content-Length", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            artifact: { id: "artifact", state: "UPLOADING" },
            upload_url: "http://localhost:9000/signed",
            upload_headers: {
              "Content-Length": "8",
              "Content-Type": "text/csv",
              "x-amz-checksum-sha256": "checksum",
            },
          }),
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: "artifact", state: "SCAN_PENDING" })),
      );
    vi.stubGlobal("fetch", fetcher);
    const file = new File(["a\n1\n"], "sales.csv", { type: "text/csv" });
    expect(
      await uploadCsv(file, "workspace", "csrf", "0".repeat(64), "same-intent"),
    ).toMatchObject({ id: "artifact", state: "SCAN_PENDING" });
    const reservation = new Headers(fetcher.mock.calls[0][1].headers);
    expect(reservation.get("Idempotency-Key")).toBe("same-intent");
    expect(reservation.get("X-CSRF-Token")).toBe("csrf");
    const sent = fetcher.mock.calls[1][1] as RequestInit;
    expect(sent.credentials).toBe("omit");
    expect(sent.referrerPolicy).toBe("no-referrer");
    expect(new Headers(sent.headers).has("Content-Length")).toBe(false);
    expect(sent.body).toBe(file);
    expect(fetcher.mock.calls[2][0]).toBe(
      "/api/v1/artifacts/artifact/complete",
    );
  });
  it("reuses an already completed idempotent reservation without uploading again", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          artifact: { id: "artifact", state: "READY" },
          upload_url: null,
          upload_headers: {},
        }),
      ),
    );
    vi.stubGlobal("fetch", fetcher);
    expect(
      await uploadCsv(
        new File(["a\n1\n"], "sales.csv"),
        "workspace",
        "csrf",
        "0".repeat(64),
        "same-intent",
      ),
    ).toMatchObject({ state: "READY" });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
