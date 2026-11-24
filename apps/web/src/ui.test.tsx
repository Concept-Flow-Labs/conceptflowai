import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { AppFooter, MobileMenuToggle, SidebarToggle, Status } from "./ui";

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
    expect(html).toContain("Third-party software licenses");
    expect(html).not.toContain('target="_blank"');
  });
});

function renderWorkspace(
  role = "owner",
  names = ["Local workspace"],
  route = "/app/workflows",
  templates: { template_version_id: string }[] = [],
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  client.setQueryData(["session"], {
    user_id: "member",
    csrf_token: "fixture",
  });
  client.setQueryData(["capabilities"], {
    features: { connections: false, ai_planning: false },
    model_providers: [],
  });
  client.setQueryData(
    ["workspaces", "member"],
    names.map((name, index) => ({ id: `w${index}`, name, role })),
  );
  client.setQueryData(["library", "w0", "member", "published"], {
    pages: [[]],
    pageParams: [undefined],
  });
  client.setQueryData(["workflow-picker", "w0", "member"], []);
  client.setQueryData(["templates", "member"], templates);
  const html = renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  client.clear();
  return html;
}

function renderSidebar(...args: Parameters<typeof renderWorkspace>) {
  return (
    renderWorkspace(...args).match(/<aside\b[^>]*>[\s\S]*?<\/aside>/)?.[0] ?? ""
  );
}

describe("workflow entry points", () => {
  it("offers blank workflows and imports when the template catalog is empty", () => {
    const library = renderWorkspace();
    expect(library).toMatch(
      /<a class="button" href="\/app\/builder"[^>]*>Start blank workflow<\/a>/,
    );
    expect(library).toContain("Import workflow");
    expect(library).not.toContain('href="/app/templates"');
    expect(library).toContain("No published workflows");
    expect(library).toContain("Draft Workflows</button>");
  });

  it("lets viewers browse a populated installation catalog", () => {
    const viewerLibrary = renderWorkspace("viewer", undefined, undefined, [
      { template_version_id: "curated-version" },
    ]);
    expect(viewerLibrary.match(/href="\/app\/templates"/g)).toHaveLength(2);
    expect(viewerLibrary).toContain("Browse templates</a>");
    expect(viewerLibrary).not.toContain("Start blank workflow");
    expect(viewerLibrary).not.toContain("Create a workflow</button>");
  });

  it("explains how runs appear regardless of their inputs or outputs", () => {
    const history = renderWorkspace("owner", ["Local"], "/app/runs");
    expect(history).toContain("No runs yet");
    expect(history).toContain("When a published workflow runs");
  });
});

describe("workspace sidebar", () => {
  it.each([
    [true, "Hide sidebar"],
    [false, "Show sidebar"],
  ])(
    "exposes the sidebar disclosure when expanded is %s",
    (expanded, label) => {
      const html = renderToStaticMarkup(
        <SidebarToggle expanded={expanded} onToggle={vi.fn()} />,
      );
      expect(html).toContain('type="button"');
      expect(html).toContain('aria-controls="workspace-sidebar"');
      expect(html).toContain(`aria-expanded="${expanded}"`);
      expect(html).toContain(`${label}</button>`);
    },
  );

  it("shows the desktop sidebar by default and connects its toggle", () => {
    const html = renderWorkspace();
    expect(html).toContain('<aside id="workspace-sidebar" class="sidebar">');
    expect(html).toContain(
      'aria-expanded="true" aria-controls="workspace-sidebar"',
    );
    expect(html).toContain("Hide sidebar</button>");
  });

  it("places the notifications bell in the workspace header only", () => {
    const html = renderWorkspace();
    const header = html.match(/<header class="topbar">.*?<\/header>/)?.[0];
    expect(header).toMatch(
      /class="notification-bell[^" ]*" href="\/app\/notifications"/,
    );
    expect(html.match(/href="\/app\/notifications"/g)).toHaveLength(1);
  });

  it("shows a single workspace as text and multiple workspaces in a labeled picker", () => {
    const single = renderSidebar();
    expect(single).toContain("<strong>Local workspace</strong>");
    expect(single).not.toContain("<select");
    const multiple = renderSidebar("admin", ["Team A", "Team B"]);
    expect(multiple).toContain('<label for="workspace">Workspace</label>');
    expect(multiple).toContain('<select id="workspace">');
    expect(multiple).toMatch(/<option[^>]*selected=""[^>]*>Team A<\/option>/);
    expect(multiple).toContain('<option value="w1">Team B</option>');
  });

  it("keeps workflow links visible and groups administration behind a native disclosure", () => {
    const sidebar = renderSidebar();
    const [mainLinks, tools] = sidebar.split(
      '<details class="workspace-tools">',
    );
    for (const route of ["workflows", "runs", "connectors"]) {
      expect(mainLinks).toContain(`href="/app/${route}"`);
    }
    expect(mainLinks).not.toContain('href="/app/usage"');
    expect(mainLinks).not.toContain('href="/app/inputs"');
    expect(mainLinks).not.toContain('href="/app/schedules"');
    expect(tools).toContain(
      '<summary class="nav-item">Workspace tools</summary>',
    );
    expect(tools).toMatch(/href="\/app\/usage"[^>]*>Usage<\/a>/);
    expect(tools).toMatch(
      /href="\/app\/connections"[^>]*>Mailbox connections<\/a>/,
    );
    expect(tools).toMatch(
      /href="\/app\/workspaces\/w0\/deletion"[^>]*>Workspace deletion<\/a>/,
    );
  });

  it.each(["admin", "builder"])(
    "preserves %s access to usage and existing mailbox grants",
    (role) => {
      const sidebar = renderSidebar(role);
      expect(sidebar).toContain("Mailbox connections");
      expect(sidebar).toContain('href="/app/usage"');
      expect(sidebar).not.toContain("Workspace deletion");
    },
  );

  it.each(["operator", "viewer"])(
    "omits an empty tools menu for %s",
    (role) => {
      const sidebar = renderSidebar(role);
      expect(sidebar).toContain('href="/app/connectors"');
      expect(sidebar).not.toContain("workspace-tools");
      expect(sidebar).not.toContain('href="/app/connections"');
      expect(sidebar).not.toContain('href="/app/usage"');
    },
  );

  it.each([
    "/app/usage",
    "/app/connections?replaces=w0",
    "/app/connections/grant",
    "/app/connection-imports/job",
  ])("opens the tools for direct navigation to %s", (route) => {
    const sidebar = renderSidebar("builder", ["Local"], route);
    expect(sidebar).toContain('<details class="workspace-tools" open="">');
    if (route === "/app/usage")
      expect(sidebar).toMatch(
        /<a aria-current="page" class="nav-item active" href="\/app\/usage"/,
      );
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
