import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  canViewUsage,
  usageAmount,
  usageUtc,
  type UsageMetric,
  type UsageView,
} from "./usage";
import { UsageAccessNotice, UsageMetricCard, UsageSummary } from "./UsagePage";
const metric: UsageMetric = {
  id: "planning_tokens",
  label: "Planning tokens",
  unit: "tokens",
  scope: "workspace",
  limit: 1000,
  reserved: 100,
  settled: 250,
  remaining: 650,
  enforced: true,
  known: true,
  enabled: true,
  note: "Daily workspace planning token allowance.",
};
const view: UsageView = {
  workspace_id: "workspace",
  generated_at: "2026-11-19T12:00:00Z",
  period_start: "2026-11-19T00:00:00Z",
  period_end: "2026-11-20T00:00:00Z",
  blocked: false,
  metrics: [metric],
  limits: {
    upload_max_bytes: 25 * 1024 * 1024,
    table_max_rows: 10000,
    run_artifact_max_bytes: 10 * 1024 * 1024,
    run_active_timeout_seconds: 1800,
  },
};

describe("usage access and numeric presentation", () => {
  it("permits only owner/admin/builder access and keeps read-only/operator usage unavailable", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(canViewUsage(role)).toBe(true);
    for (const role of ["operator", "viewer", "member", "", "constructor"])
      expect(canViewUsage(role)).toBe(false);
    const html = renderToStaticMarkup(<UsageAccessNotice />);
    expect(html).toContain("Usage access is restricted");
    expect(html).toContain("owner, admin or builder");
    expect(html).not.toContain("<button");
  });
  it("preserves exact integer microusd amounts without presenting unknown costs as zero", () => {
    expect(usageAmount(0, "microusd", false)).toBe("Not priced");
    expect(usageAmount(999, "microusd", false)).toBe("Not priced");
    expect(usageAmount(0, "microusd")).toBe("USD 0");
    expect(usageAmount(1, "microusd")).toBe("USD 0.000001");
    expect(usageAmount(1234567, "microusd")).toBe("USD 1.234567");
    expect(usageAmount(1500000, "microusd")).toBe("USD 1.5");
    expect(usageAmount(9_007_199_254_740_991, "microusd")).toBe(
      "USD 9,007,199,254.740991",
    );
    expect(usageAmount(9_007_198_999_999_999, "microusd")).toBe(
      "USD 9,007,198,999.999999",
    );
  });
  it("separates unknown, absent, zero and invalid measurements", () => {
    expect(usageAmount(0, "tokens")).toBe("0 tokens");
    expect(usageAmount(1, "runs")).toBe("1 run");
    expect(usageAmount(2, "notices")).toBe("2 notices");
    expect(usageAmount(1, "notices")).toBe("1 notice");
    expect(usageAmount(1, "tokens")).toBe("1 token");
    expect(usageAmount(null, "tokens")).toBe("Not set");
    expect(usageAmount(0, "tokens", false)).toBe("Not known");
    for (const value of [
      -1,
      1.5,
      Number.NaN,
      Number.POSITIVE_INFINITY,
      Number.MAX_SAFE_INTEGER + 1,
    ])
      expect(usageAmount(value, "tokens")).toBe("Not known");
    expect(usageAmount(1024, "bytes")).toContain("KiB");
  });
  it("shows server UTC instants without browser timezone reinterpretation", () => {
    expect(usageUtc("2026-11-19T12:00:00+02:00")).toBe(
      "2026-11-19 10:00:00 UTC",
    );
    expect(usageUtc("bad timestamp")).toBe("Unavailable");
  });
  it("distinguishes source requests and concurrent imports from model tokens", () => {
    expect(usageAmount(1, "requests")).toBe("1 request");
    expect(usageAmount(240, "requests")).toBe("240 requests");
    expect(usageAmount(0, "requests", false)).toBe("Not known");
    expect(usageAmount(1, "imports")).toBe("1 import");
    expect(usageAmount(3, "imports")).toBe("3 imports");
    const html = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          id: "source_requests:sales",
          label: "Sales source requests",
          unit: "requests",
          scope: "actor",
          settled: 240,
          note: "Conservative charged commands include unknown outcomes.",
        }}
      />,
    );
    expect(html).toContain("240 requests");
    expect(html).toContain("YOUR ACCOUNT IN THIS WORKSPACE");
    expect(html).toContain("unknown outcomes");
    expect(html).not.toContain("240 tokens");
    const active = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          id: "active_imports",
          unit: "imports",
          label: "Active source imports",
        }}
      />,
    );
    expect(active).toContain("Current reserved concurrency");
    expect(active).toContain("100 imports");
  });
});

describe("workspace usage summary", () => {
  it("renders server remaining verbatim and distinguishes workspace allowance from actor observation", () => {
    const html = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          limit: 10,
          reserved: 20,
          settled: 5,
          remaining: 99,
        }}
      />,
    );
    expect(html).toContain("99 tokens");
    expect(html).not.toContain("-15 tokens");
    expect(html).toContain("WORKSPACE");
    expect(html).toContain("Enforced allowance");
    const actor = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          id: "private_storage",
          label: "Private storage",
          unit: "bytes",
          scope: "actor",
          limit: null,
          remaining: null,
          enforced: false,
          note: "Observed private artifact bytes only.",
        }}
      />,
    );
    expect(actor).toContain("YOUR ACCOUNT IN THIS WORKSPACE");
    expect(actor).toContain("Observed usage");
    expect(actor).toContain("No enforced quota");
    expect(actor).toContain("Not applicable");
  });
  it("shows blocked budgets and the UTC reset window independently of per-operation limits", () => {
    const html = renderToStaticMarkup(
      <UsageSummary usage={{ ...view, blocked: true }} />,
    );
    expect(html).toContain('role="alert"');
    expect(html).toContain("blocked budget");
    expect(html).toContain("2026-11-20 00:00:00 UTC");
    expect(html).toContain("Active-run concurrency is a current count");
    expect(html).toContain("10,000");
    expect(html).toContain("1,800 seconds");
    expect(html).toContain("not establish a paid plan");
  });
  it("shows the known configured budget while keeping unpriced zero-valued usage unknown", () => {
    const html = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          id: "planning_cost",
          label: "Planning cost",
          unit: "microusd",
          reserved: 0,
          settled: 0,
          remaining: 0,
          limit: 1_000_000,
          known: false,
        }}
      />,
    );
    expect(html).toContain("Not priced");
    expect(html).toContain("<dt>Configured allowance</dt><dd>USD 1</dd>");
    expect(html.match(/Not priced/g)).toHaveLength(3);
    expect(html).not.toContain("USD 0");
    expect(html).not.toContain("$0");
    expect(html).toContain("Unknown cost is not zero");
    expect(html).toContain("not an invoice");
  });
  it("retains disabled feature accounting and handles an empty measurement list", () => {
    const disabled = renderToStaticMarkup(
      <UsageMetricCard metric={{ ...metric, enabled: false }} />,
    );
    expect(disabled).toContain("Disabled");
    expect(disabled).toContain("250 tokens");
    expect(disabled).toContain("disabled or unavailable");
    const empty = renderToStaticMarkup(
      <UsageSummary usage={{ ...view, metrics: [] }} />,
    );
    expect(empty).toContain("No usage metrics are available");
    expect(empty).toContain("Per-operation limits");
  });
  it("keeps current concurrency distinct from daily totals and escapes supplied notes", () => {
    const html = renderToStaticMarkup(
      <UsageMetricCard
        metric={{
          ...metric,
          id: "active_runs",
          unit: "runs",
          label: "Current active runs",
          note: "<script>private</script>",
        }}
      />,
    );
    expect(html).toContain("Current reserved concurrency");
    expect(html).toContain("Current accounted concurrency");
    expect(html).toContain("&lt;script&gt;private&lt;/script&gt;");
    expect(html).not.toContain("<script>");
  });
});
