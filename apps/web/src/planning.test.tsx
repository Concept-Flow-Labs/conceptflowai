import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import { uploadCsv } from "./api";
import { functionProposalCurrent } from "./functionRuns";
import {
  planningActive,
  planningAvailable,
  planningCanApply,
  planningConsentRequired,
  planningContextKey,
  planningQuestionsReady,
  planningResultExpired,
  planningUsage,
  proposalSteps,
  type PlanningJob,
  type PlanningProvider,
  type PlanningResult,
} from "./planning";
import {
  ClarificationForm,
  PlanningConsent,
  PlanningHistory,
  PlanningJobFacts,
  PlanningResultReview,
} from "./PlanningViews";

const now = Date.parse("2026-11-19T12:00:00Z");
const provider: PlanningProvider = {
  id: "remote",
  label: "Configured provider",
  models: [{ id: "pinned-model", label: "Pinned model" }],
  external_processing: true,
  structured_output: true,
  streaming: true,
};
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
function render(node: ReactNode) {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}
afterEach(() => vi.unstubAllGlobals());

describe("planning capability and application policies", () => {
  it("requires both a configured provider and the enabled deployment capability", () => {
    expect(
      planningAvailable({
        features: { ai_planning: false },
        model_providers: ["remote"],
      }),
    ).toBe(false);
    expect(
      planningAvailable({
        features: { ai_planning: true },
        model_providers: [],
      }),
    ).toBe(false);
    expect(
      planningAvailable({
        features: { ai_planning: true },
        model_providers: ["remote"],
      }),
    ).toBe(true);
  });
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
  it("recognizes purged successful results as expired review rather than provider failure", () => {
    expect(
      planningResultExpired(
        planningJob({ result: null, retain_until: "2026-11-18T12:00:00Z" }),
        now,
      ),
    ).toBe(true);
    expect(planningResultExpired(planningJob({ result: null }), now)).toBe(
      false,
    );
    expect(
      planningResultExpired(
        planningJob({
          state: "FAILED",
          result: null,
          retain_until: "2026-11-18T12:00:00Z",
        }),
        now,
      ),
    ).toBe(false);
  });
  it("orders review steps by the canonical control path rather than model array order", () => {
    const reversed = structuredClone(result);
    reversed.proposal!.definition.nodes = [...golden.nodes].reverse();
    expect(proposalSteps(reversed)).toEqual(
      golden.nodes.map((node) => node.label),
    );
  });
  it("keeps unknown usage distinct from zero and rejects invalid counters", () => {
    expect(planningUsage(null)).toBe("Not reported");
    expect(planningUsage(undefined)).toBe("Not reported");
    expect(planningUsage(-1)).toBe("Not reported");
    expect(planningUsage(Number.POSITIVE_INFINITY)).toBe("Not reported");
    expect(planningUsage(0)).toBe("0");
  });
});

describe("context consent and questions", () => {
  it("invalidates consent when any disclosed context or destination changes", () => {
    const context = {
      provider: "remote",
      model: "pinned",
      prompt: "Sum revenue",
      workflowId: "workflow",
      draftEditToken: "token",
      artifactId: "csv",
      columns: ["region", "revenue"],
    };
    const key = planningContextKey(context);
    expect(
      planningContextKey({ ...context, columns: [...context.columns] }),
    ).toBe(key);
    for (const change of [
      { provider: "local" },
      { model: "another" },
      { prompt: "Sum private revenue" },
      { workflowId: "another" },
      { draftEditToken: "new" },
      { artifactId: null },
      { columns: ["product", "revenue"] },
    ])
      expect(planningContextKey({ ...context, ...change })).not.toBe(key);
  });
  it("requires explicit external consent while respecting configured local processing", () => {
    expect(planningConsentRequired(provider)).toBe(true);
    expect(
      planningConsentRequired({ ...provider, external_processing: false }),
    ).toBe(false);
    const html = render(
      <PlanningConsent
        provider={provider}
        model="pinned-model"
        checked={false}
        disabled={false}
        onChange={vi.fn()}
        workflowName="Sales"
        columns={["region", "<script>stolen</script>"]}
      />,
    );
    expect(html).toContain('type="checkbox"');
    expect(html).not.toContain('checked=""');
    expect(html).toContain("Configured provider using pinned-model");
    expect(html).toContain(
      "CSV rows, XLSX data rows, file bytes, filenames, storage links and credentials are excluded",
    );
    expect(html).toContain("&lt;script&gt;stolen&lt;/script&gt;");
    expect(html).not.toContain("<script>");
    const local = render(
      <PlanningConsent
        provider={{ ...provider, external_processing: false }}
        model="local-model"
        checked={false}
        disabled={false}
        onChange={vi.fn()}
        columns={[]}
      />,
    );
    expect(local).not.toContain('type="checkbox"');
    expect(local).toContain("local processing");
  });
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
    const html = render(
      <ClarificationForm
        questions={questions}
        answers={{}}
        disabled={false}
        ready={false}
        onChange={vi.fn()}
        onSubmit={vi.fn()}
        provider="Configured provider"
        model="pinned-model"
      />,
    );
    expect(html).toContain('for="planning-question-revenue"');
    expect(html).toContain(
      '<option value="" selected="">Choose an answer</option>',
    );
    expect(html).toContain('disabled=""');
    expect(html).toContain("Your answers will be processed");
  });
});

describe("reviewed draft application", () => {
  it("shows server-derived changes and assumptions with an explicit draft-only action", () => {
    const html = render(
      <PlanningResultReview
        result={result}
        appliedWorkflowId={null}
        canApply
        pending={false}
        onApply={vi.fn()}
      />,
    );
    expect(html).toContain("Calculate grouped totals");
    expect(html).toContain("Sum revenue as revenue_total");
    expect(html).toContain("Assumptions to review");
    expect(html).toContain("Create this draft");
    expect(html).toContain("Review and publish it separately");
    expect(html).not.toContain("payload_json");
    expect(html).not.toContain("Prepare a report and run");
  });
  it("cannot offer applying an unsupported or blocked result as a working action", () => {
    const unsupported = render(
      <PlanningResultReview
        result={{
          ...result,
          kind: "unsupported",
          proposal: null,
          blockers: ["Email is unavailable."],
        }}
        appliedWorkflowId={null}
        canApply={false}
        pending={false}
        onApply={vi.fn()}
      />,
    );
    expect(unsupported).toContain("Email is unavailable");
    expect(unsupported).not.toContain("Create this draft");
    const blocked = render(
      <PlanningResultReview
        result={{ ...result, blockers: ["Missing setup"] }}
        appliedWorkflowId={null}
        canApply={false}
        pending={false}
        onApply={vi.fn()}
      />,
    );
    expect(blocked).toContain('disabled=""');
    expect(blocked).toContain('role="alert"');
  });
  it("reopens the saved draft after application instead of offering to apply twice", () => {
    const html = render(
      <PlanningResultReview
        result={result}
        appliedWorkflowId="saved"
        canApply={false}
        pending={false}
        onApply={vi.fn()}
      />,
    );
    expect(html).toContain("/app/workflows/saved/build");
    expect(html).toContain("Open saved draft");
    expect(html).not.toContain("Create this draft");
  });
  it("does not link the reserved future workflow as an existing workflow", () => {
    const html = render(<PlanningJobFacts job={planningJob()} />);
    expect(html).not.toContain("/app/workflows/reserved-workflow");
    expect(html).not.toContain("Input tokens");
    expect(html).toContain("Accounted tokens");
    expect(html).toContain("configured monetary estimate");
    const edit = render(
      <PlanningJobFacts
        job={planningJob({
          target_workflow_id: "existing",
          parent_job_id: "prior",
          usage_anomaly: true,
        })}
      />,
    );
    expect(edit).toContain("/app/workflows/existing");
    expect(edit).toContain("/app/plans/prior");
    expect(edit).toContain("Provider usage was incomplete");
  });
  it("keeps request history resumable without exposing private retained prompt payloads", () => {
    const html = render(
      <PlanningHistory
        jobs={[
          planningJob(),
          planningJob({ id: "queued", state: "QUEUED", result: null }),
        ]}
      />,
    );
    expect(html).toContain("/app/plans/planning-job");
    expect(html).toContain("Summarize revenue");
    expect(html).toContain("New workflow request");
    expect(html).not.toContain("payload_json");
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
