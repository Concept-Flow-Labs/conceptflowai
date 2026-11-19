import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { AppFooter, MobileMenuToggle, Status } from "./ui";

describe("compact navigation controls", () => {
  it("names the controlled navigation and exposes each expanded state", () => {
    const closed = renderToStaticMarkup(
      <MobileMenuToggle expanded={false} onToggle={vi.fn()} />,
    );
    const opened = renderToStaticMarkup(
      <MobileMenuToggle expanded onToggle={vi.fn()} />,
    );
    expect(closed).toContain('type="button"');
    expect(closed).toContain('aria-controls="main-navigation"');
    expect(closed).toContain('aria-expanded="false"');
    expect(closed).toContain("Menu</button>");
    expect(opened).toContain('aria-expanded="true"');
    expect(opened).toContain("Close menu</button>");
    expect(opened).toContain('aria-hidden="true"');
  });

  it("links the packaged license notices from the shared footer", () => {
    const html = renderToStaticMarkup(<AppFooter />);
    expect(html).toContain("<footer");
    expect(html).toContain('href="/app/assets/THIRD_PARTY_NOTICES.txt"');
    expect(html).toContain("Open-source notices");
    expect(html).not.toContain('target="_blank"');
  });
});

describe("status meaning is retained in text", () => {
  it.each([
    ["AWAITING_APPROVAL", "warning", "awaiting approval"],
    ["INDETERMINATE", "warning", "indeterminate"],
    ["DELETING", "warning", "deleting"],
    ["AWAITING_OPERATOR", "warning", "awaiting operator"],
    ["NOT_ACCEPTED", "danger", "not accepted"],
    ["DISPATCHING", "progress", "dispatching"],
    ["SUCCEEDED", "success", "succeeded"],
    ["UNRECOGNIZED_STATE", "neutral", "unrecognized state"],
  ])("keeps %s distinct without relying on color", (state, kind, label) => {
    const html = renderToStaticMarkup(<Status state={state} />);
    expect(html).toContain(`class="status status-${kind}"`);
    expect(html).toContain(`>${label}</span>`);
  });
});
