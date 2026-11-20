import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { TemplateCard, TemplateReview } from "./TemplatesPage";
import {
  canCreateFromTemplate,
  groupTemplateVersions,
  instantiateTemplate,
  templateCatalog,
  templateIdentity,
  templateMatchesSearch,
  templateReadiness,
  templateReportReady,
  templateReviewChanged,
  type TemplateInstantiation,
  type TemplateVersion,
} from "./templates";

const current: TemplateVersion = {
  template_version_id: "10000000-0000-4000-8000-000000000002",
  template_id: "regional-sales",
  version: "1.1.0",
  name: "Regional sales report",
  description: "Exact revenue totals by region with a private PDF.",
  publisher: "ConceptFlow",
  visibility: "installation",
  is_latest: true,
  document_hash: "a".repeat(64),
  node_dependencies: [
    {
      type: "table.aggregate",
      type_version: "1.1.0",
      contract_digest: "b".repeat(64),
    },
  ],
  data_requirements: [
    {
      input_name: "sales_file",
      format: "csv",
      required_columns: ["region", "product", "revenue"],
      max_rows: 10000,
      sheet_name: null,
      header_row: null,
    },
  ],
  required_services: [],
  required_inputs: ["sales_file"],
  compatibility: "ready",
  ready_for_report_editor: true,
  warnings: ["Review and publish your own draft before running it."],
  issues: [],
};
const legacy: TemplateVersion = {
  ...current,
  template_version_id: "10000000-0000-4000-8000-000000000001",
  version: "1.0.0",
  is_latest: false,
  document_hash: "c".repeat(64),
  node_dependencies: [
    {
      type: "table.aggregate",
      type_version: "1.0.0",
      contract_digest: "d".repeat(64),
    },
  ],
};

const payload: TemplateInstantiation = {
  workspace_id: "20000000-0000-4000-8000-000000000001",
  name: "My regional report",
  reviewed_hash: current.document_hash,
};

function reviewHtml(
  template = current,
  options: {
    allowed?: boolean;
    name?: string;
    pending?: boolean;
    retry?: boolean;
    locked?: boolean;
  } = {},
) {
  return renderToStaticMarkup(
    <TemplateReview
      template={template}
      name={options.name ?? payload.name}
      allowed={options.allowed ?? true}
      locked={options.locked ?? false}
      pending={options.pending ?? false}
      retry={options.retry ?? false}
      onName={vi.fn()}
      onSubmit={vi.fn()}
      onClear={vi.fn()}
    />,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("version selection and current readiness", () => {
  it("groups immutable versions without changing server order or treating latest as an upgrade", () => {
    const second = {
      ...current,
      template_id: "whole-file",
      name: "File totals",
    };
    const source = [legacy, second, current];
    expect(groupTemplateVersions(source)).toEqual([
      { id: "regional-sales", name: legacy.name, versions: [legacy, current] },
      { id: "whole-file", name: second.name, versions: [second] },
    ]);
    expect(source).toEqual([legacy, second, current]);
    expect(groupTemplateVersions([])).toEqual([]);
  });

  it("requires an explicit version selection before review", () => {
    const html = renderToStaticMarkup(
      <TemplateCard
        group={groupTemplateVersions([legacy, current])[0]}
        locked={false}
        onReview={vi.fn()}
      />,
    );
    expect(html).toContain('value="" selected=""');
    expect(html).toContain("Choose a version");
    expect(html).toContain("1.0.0");
    expect(html).toContain("1.1.0 · Latest");
    expect(html).toContain('type="button" disabled=""');
    expect(html).not.toContain("Create editable draft");
  });

  it("only grants create controls to current builder roles", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(canCreateFromTemplate(role)).toBe(true);
    for (const role of ["viewer", "operator", "member", "", "constructor"])
      expect(canCreateFromTemplate(role)).toBe(false);
    const html = reviewHtml(current, { allowed: false });
    expect(html).toContain("Your source data");
    expect(html).toContain("Template step versions");
    expect(html).toContain("owner, admin or builder");
    expect(html).not.toContain("<form");
    expect(html).not.toContain("Create editable draft");
  });

  it("fails closed when compatibility or ordinary editor readiness is absent", () => {
    expect(templateReportReady(current)).toBe(true);
    expect(templateReadiness(current)).toBe("Ready");
    const setup = { ...current, ready_for_report_editor: false };
    expect(templateReportReady(setup)).toBe(false);
    expect(templateReadiness(setup)).toBe("Setup required");
    for (const compatibility of [
      "incompatible",
      "connection_required",
    ] as const) {
      const version = { ...current, compatibility };
      expect(templateReportReady(version)).toBe(false);
      expect(templateReadiness(version)).toBe(
        compatibility === "incompatible"
          ? "Incompatible installed steps"
          : "Connection required",
      );
      expect(reviewHtml(version)).toContain("Create setup draft");
    }
    expect(
      templateReportReady({
        ...current,
        ready_for_report_editor: undefined,
      } as unknown as TemplateVersion),
    ).toBe(false);
  });

  it.each(["regional", "REVENUE", "csv", "1.1.0", "regional-sales", "   "])(
    "searches catalog metadata for %s",
    (search) => {
      expect(templateMatchesSearch(current, search)).toBe(true);
    },
  );
  it("searches explicit service requirements and does not invent matches", () => {
    expect(
      templateMatchesSearch(
        { ...current, required_services: ["Reviewed mailbox"] },
        "mailbox",
      ),
    ).toBe(true);
    expect(templateMatchesSearch(current, "cloud account")).toBe(false);
  });
});

describe("review content and safe draft creation", () => {
  it("shows exact selected version, file prerequisites, pinned steps and draft-only effects", () => {
    const html = reviewHtml(legacy);
    expect(html).toContain("Version 1.0.0");
    expect(html).toContain("table.aggregate · 1.0.0");
    expect(html).not.toContain("Version 1.1.0");
    expect(html).toContain("region, product, revenue");
    expect(html).toContain("10,000");
    expect(html).toContain("No external service connection required");
    expect(html).toContain("Choose your own source file");
    expect(html).toContain("private, unpublished draft");
    expect(html).toContain("not copied or activated");
    expect(html).toContain("Create editable draft");
    expect(html).not.toContain('<input type="checkbox"');
    expect(html).not.toContain(current.document_hash);
  });

  it("keeps incompatible prerequisites visible while allowing only a setup copy", () => {
    const html = reviewHtml({
      ...current,
      compatibility: "incompatible",
      ready_for_report_editor: false,
      required_services: ["Operator-configured source"],
      issues: [
        {
          code: "NODE_UNAVAILABLE",
          path: "/nodes/0",
          message: "This step is unavailable in this installation.",
        },
      ],
      data_requirements: [
        {
          ...current.data_requirements[0],
          format: "xlsx",
          sheet_name: "Sales data",
          header_row: 3,
        },
      ],
    });
    expect(html).toContain("This version needs setup");
    expect(html).toContain("Operator-configured source");
    expect(html).toContain("This step is unavailable");
    expect(html).toContain("Sales data · header row 3");
    expect(html).toContain("Create setup draft");
    expect(html).not.toContain("Create editable draft");
  });

  it("shows curated exact-decimal and Count nonempty prerequisites, including zero policy", () => {
    const notes = [
      "Revenue values must be valid exact decimals; empty input and mixed currencies are rejected.",
      "Count nonempty skips empty and whitespace-only product cells and counts zero.",
    ];
    const html = reviewHtml({
      ...current,
      data_requirements: [{ ...current.data_requirements[0], notes }],
    });
    for (const note of notes) expect(html).toContain(note);
    expect(reviewHtml(current)).toContain("Your source data");
  });

  it("escapes catalog strings and avoids treating publisher data as markup", () => {
    const html = reviewHtml({
      ...current,
      name: "<img src=x onerror=alert(1)>",
      required_services: ["<script>bad()</script>"],
    });
    expect(html).toContain("&lt;img");
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("<img");
  });

  it("disables empty/whitespace names and duplicate submits while preserving retry controls", () => {
    expect(reviewHtml(current, { name: "   " })).toContain(
      'class="button" disabled=""',
    );
    expect(reviewHtml(current, { pending: true, locked: true })).toContain(
      "Creating draft…",
    );
    const retry = reviewHtml(current, { retry: true, locked: true });
    expect(retry).toContain("Retry draft creation");
    expect(retry).toContain("Start another review");
    expect(retry).toContain('id="template-workflow-name"');
    expect(retry).toContain('disabled=""');
    expect(retry).not.toContain('class="button" disabled=""');
  });

  it("reads catalog only from the same-origin authenticated application route", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify([current, legacy])));
    vi.stubGlobal("fetch", fetcher);
    expect(await templateCatalog()).toEqual([current, legacy]);
    expect(fetcher).toHaveBeenCalledWith("/api/v1/templates", {
      credentials: "same-origin",
      cache: "no-store",
    });
  });

  it("reuses the exact reviewed body/key after an uncertain response", async () => {
    const fetcher = vi
      .fn()
      .mockRejectedValueOnce(new Error("private network diagnostic"))
      .mockResolvedValue(
        new Response(JSON.stringify({ workflow: { id: "new-draft" } })),
      );
    vi.stubGlobal("fetch", fetcher);
    const first = templateIdentity(
      null,
      "actor",
      current.template_version_id,
      payload,
    );
    await expect(
      instantiateTemplate(
        current.template_version_id,
        "csrf",
        payload,
        first.key,
      ),
    ).rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
    const retry = templateIdentity(
      first,
      "actor",
      current.template_version_id,
      payload,
    );
    expect(retry).toBe(first);
    await instantiateTemplate(
      current.template_version_id,
      "csrf",
      payload,
      retry.key,
    );
    const attempts = fetcher.mock.calls;
    expect(attempts[0][0]).toBe(
      `/api/v1/templates/${current.template_version_id}/instantiate`,
    );
    expect(attempts[1][0]).toBe(attempts[0][0]);
    const initial = attempts[0][1] as RequestInit;
    const repeated = attempts[1][1] as RequestInit;
    expect(repeated.body).toBe(initial.body);
    expect(JSON.parse(initial.body as string)).toEqual(payload);
    expect((initial.headers as Headers).get("Idempotency-Key")).toBe(first.key);
    expect((repeated.headers as Headers).get("Idempotency-Key")).toBe(
      first.key,
    );
    expect((initial.headers as Headers).get("X-CSRF-Token")).toBe("csrf");
    expect(initial.credentials).toBe("same-origin");
    expect(initial.method).toBe("POST");
    expect(initial.body).not.toContain("activation");
    expect(initial.body).not.toContain("package_json");
  });

  it("scopes a creation identity to actor, workspace, selected immutable version, hash and name", () => {
    const first = templateIdentity(
      null,
      "actor",
      current.template_version_id,
      payload,
    );
    for (const [actor, version, request] of [
      ["other-actor", current.template_version_id, payload],
      ["actor", legacy.template_version_id, payload],
      [
        "actor",
        current.template_version_id,
        { ...payload, workspace_id: "other-workspace" },
      ],
      [
        "actor",
        current.template_version_id,
        { ...payload, reviewed_hash: legacy.document_hash },
      ],
      [
        "actor",
        current.template_version_id,
        { ...payload, name: "Another copy" },
      ],
    ] as const)
      expect(templateIdentity(first, actor, version, request).key).not.toBe(
        first.key,
      );
  });

  it("recognizes only the server review-change code and discards private diagnostics", async () => {
    expect(
      templateReviewChanged(new ApiError(409, "TEMPLATE_REVIEW_CHANGED")),
    ).toBe(true);
    expect(templateReviewChanged(new ApiError(409, "WORKFLOW_CONFLICT"))).toBe(
      false,
    );
    expect(templateReviewChanged(new Error("TEMPLATE_REVIEW_CHANGED"))).toBe(
      false,
    );
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            error: {
              code: "TEMPLATE_REVIEW_CHANGED",
              message: "private operator file path",
            },
          }),
          { status: 409 },
        ),
      ),
    );
    await expect(
      instantiateTemplate(current.template_version_id, "csrf", payload, "key"),
    ).rejects.toMatchObject({ code: "TEMPLATE_REVIEW_CHANGED" });
    try {
      await instantiateTemplate(
        current.template_version_id,
        "csrf",
        payload,
        "key",
      );
    } catch (error) {
      expect((error as Error).message).not.toContain(
        "private operator file path",
      );
    }
  });
});
