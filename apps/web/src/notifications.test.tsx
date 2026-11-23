import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  markNotificationsRead,
  notificationCategory,
  notificationsQuery,
  notificationTarget,
  selectedNotificationKeys,
  unreadNotifications,
  type Notification,
} from "./notifications";
import { NotificationBell, NotificationRow } from "./NotificationViews";
import { failureMessage } from "./api";

const id = "73b545b8-0861-4a48-a9d9-d74365ad815c";
const first: Notification = {
  event_key: "a".repeat(64),
  category: "run",
  title: "Run needs attention",
  state: "FAILED",
  error_code: "INPUT_EXPIRED",
  target: `/app/runs/${id}`,
  occurred_at: "2026-11-19T12:00:00Z",
  read_at: null,
};
const second: Notification = {
  ...first,
  event_key: "b".repeat(64),
  category: "delivery",
  target: `/app/deliveries/${id}`,
};
const read: Notification = {
  ...first,
  event_key: "c".repeat(64),
  read_at: "2026-11-19T12:01:00Z",
};
function render(node: ReactNode, path = "/"): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>,
  );
}
afterEach(() => vi.unstubAllGlobals());

describe("internal notification targets", () => {
  it.each([
    "runs",
    "plans",
    "deliveries",
    "schedules",
    "connections",
    "connection-imports",
    "inputs",
  ])("permits only a canonical UUID detail link for %s", (category) => {
    const target = `/app/${category}/${id}`;
    expect(notificationTarget(target)).toBe(target);
  });
  it("rejects provider URLs, protocol-relative URLs, queries, fragments and encoded path tricks", () => {
    for (const target of [
      `https://evil.example/app/runs/${id}`,
      `//evil.example/app/runs/${id}`,
      "javascript:alert(1)",
      `/app/runs/${id}?next=https://evil.example`,
      `/app/runs/${id}#review`,
      `/app/runs/${id}/`,
      `/app/runs/${id}/../anything`,
      `/app/runs/${id}\n`,
      `/app/runs/${id}\r\n`,
      `/app/runs/${id}%0a`,
      `/app/runs/${id.toUpperCase()}`,
      `/app/runs/%2f${id}`,
      `/app/workflows/${id}`,
      `/app/runs/not-a-uuid`,
      "/app/runs",
      "",
      null,
      {},
    ])
      expect(notificationTarget(target)).toBeNull();
  });
  it("renders invalid targets as unavailable text without an anchor", () => {
    const html = render(
      <NotificationRow
        notice={{ ...first, target: "https://provider.example/private" }}
        selected={false}
        pending={false}
        onSelect={() => undefined}
        onRead={() => undefined}
      />,
    );
    expect(html).toContain("Related item unavailable");
    expect(html).not.toContain("href=");
    expect(html).not.toContain("provider.example");
  });
});

describe("recipient read selection and transport", () => {
  it("keys cached inbox data by both workspace and actor", () => {
    expect(notificationsQuery("workspace", "actor").queryKey).toEqual([
      "notifications",
      "workspace",
      "actor",
    ]);
    expect(notificationsQuery("workspace", "other").queryKey).not.toEqual(
      notificationsQuery("workspace", "actor").queryKey,
    );
    expect(notificationsQuery("other", "actor").queryKey).not.toEqual(
      notificationsQuery("workspace", "actor").queryKey,
    );
  });
  it("selects only current unread rows and excludes disappeared/read notices", () => {
    const rows = [first, second, read];
    expect(unreadNotifications(rows)).toEqual([first, second]);
    expect(
      selectedNotificationKeys(
        rows,
        new Set([first.event_key, read.event_key, "gone"]),
      ),
    ).toEqual([first.event_key]);
    expect(
      selectedNotificationKeys([second, read], new Set([first.event_key])),
    ).toEqual([]);
    expect(
      selectedNotificationKeys([first, first], new Set([first.event_key])),
    ).toEqual([first.event_key]);
  });
  it("sends an authenticated idempotent read receipt with only selected event keys", async () => {
    const fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ marked: 2 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetch);
    await markNotificationsRead(
      "workspace",
      [first.event_key, second.event_key],
      "csrf",
    );
    const [url, options] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/workspaces/workspace/notifications/read");
    expect(options.method).toBe("POST");
    expect(options.credentials).toBe("same-origin");
    expect(new Headers(options.headers).get("X-CSRF-Token")).toBe("csrf");
    expect(JSON.parse(String(options.body))).toEqual({
      event_keys: [first.event_key, second.event_key],
    });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("rejects empty, duplicate, excessive and malformed keys before any request", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    for (const keys of [
      [],
      [first.event_key, first.event_key],
      ["constructor"],
      [first.event_key + "\n"],
      Array.from({ length: 101 }, (_, index) =>
        index.toString(16).padStart(64, "0"),
      ),
    ])
      expect(() => markNotificationsRead("workspace", keys, "csrf")).toThrow(
        "distinct current notices",
      );
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("private inbox presentation", () => {
  it("escapes supplied titles and never turns untrusted markup into content", () => {
    const html = render(
      <NotificationRow
        notice={{
          ...first,
          title: "<script>private()</script>",
          category: "constructor",
        }}
        selected={true}
        pending={false}
        onSelect={() => undefined}
        onRead={() => undefined}
      />,
    );
    expect(html).toContain("&lt;script&gt;private()&lt;/script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("Workspace activity");
    expect(html).toContain(`href="/app/runs/${id}"`);
    expect(html).toContain("Mark read");
    expect(notificationCategory("__proto__")).toBe("Workspace activity");
  });
  it("keeps failed action status visible after a notice is marked read", () => {
    const html = render(
      <NotificationRow
        notice={read}
        selected={false}
        pending={false}
        onSelect={() => undefined}
        onRead={() => undefined}
      />,
    );
    expect(html).toContain("failed");
    expect(html).toContain("READ");
    expect(html).not.toContain("Mark read");
    expect(html).not.toContain('type="checkbox"');
  });
  it("disables read mutations while the current batch is pending", () => {
    const html = render(
      <NotificationRow
        notice={first}
        selected={true}
        pending={true}
        onSelect={() => undefined}
        onRead={() => undefined}
      />,
    );
    expect(html.match(/disabled=""/g)).toHaveLength(2);
    expect(html).toContain("Select notice:");
    expect(failureMessage("NOTIFICATION_NOT_FOUND")).toContain("Refresh");
  });
  it("shows an accessible bell linking to the inbox with the scoped unread count", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(notificationsQuery("workspace", "actor").queryKey, [
      first,
      second,
      read,
    ]);
    const html = render(
      <QueryClientProvider client={client}>
        <NotificationBell
          workspaceId="workspace"
          actorId="actor"
          enabled={true}
        />
      </QueryClientProvider>,
    );
    expect(html).toContain(
      'aria-label="Notifications, 2 unread among recent notices"',
    );
    expect(html).toContain('href="/app/notifications"');
    expect(html).toContain('<svg viewBox="0 0 24 24" aria-hidden="true">');
    expect(html).toContain(
      '<span class="notification-count" aria-hidden="true">2</span>',
    );
    expect(html).not.toContain("aria-current");
    client.clear();
  });

  it.each([
    { actorId: "actor", enabled: true, count: "0 unread among recent notices" },
    { actorId: "other", enabled: true, count: "unread count unavailable" },
    { actorId: "actor", enabled: false, count: "unread count unavailable" },
  ])(
    "omits the badge when the count is zero or unavailable (%j)",
    ({ actorId, enabled, count }) => {
      const client = new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: Infinity } },
      });
      client.setQueryData(
        notificationsQuery("workspace", "actor").queryKey,
        enabled ? [read] : [first, read],
      );
      const html = render(
        <QueryClientProvider client={client}>
          <NotificationBell
            workspaceId="workspace"
            actorId={actorId}
            enabled={enabled}
          />
        </QueryClientProvider>,
        "/app/notifications",
      );
      expect(html).toContain(`aria-label="Notifications, ${count}"`);
      expect(html).toContain('aria-current="page"');
      expect(html).not.toContain("notification-count");
      client.clear();
    },
  );
});
