import { mutate, request } from "./api";
import type { components, paths } from "./generated/api";

export type Notification = components["schemas"]["NotificationView"];
type ReadResult = components["schemas"]["NotificationsReadView"];
type ReadRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/notifications/read"]["post"]["requestBody"]
>["content"]["application/json"];

const relatedItem =
  /^\/app\/(?:runs|plans|deliveries|schedules|connections|connection-imports|inputs)\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export function notificationTarget(target: unknown): string | null {
  return typeof target === "string" && relatedItem.exec(target)?.[0] === target
    ? target
    : null;
}
export function notificationCategory(category: string): string {
  const labels = {
    run: "Report run",
    planning: "Workflow planning",
    delivery: "Report notice",
    schedule: "Recurring report",
    connection: "Source connection",
    import: "Source import",
    input: "Collection input",
  };
  return Object.hasOwn(labels, category)
    ? labels[category as keyof typeof labels]
    : "Workspace activity";
}
export function notificationsQuery(workspaceId: string, actorId: string) {
  return {
    queryKey: ["notifications", workspaceId, actorId] as const,
    queryFn: async () =>
      (
        await request<Notification[]>(
          `/api/v1/workspaces/${workspaceId}/notifications`,
        )
      ).value,
  };
}
export function unreadNotifications(
  rows: readonly Notification[],
): Notification[] {
  return rows.filter((row) => row.read_at === null);
}
export function selectedNotificationKeys(
  rows: readonly Notification[],
  selected: ReadonlySet<string>,
): string[] {
  return [
    ...new Set(
      unreadNotifications(rows)
        .filter((row) => selected.has(row.event_key))
        .map((row) => row.event_key),
    ),
  ];
}
export function markNotificationsRead(
  workspaceId: string,
  eventKeys: readonly string[],
  csrf: string,
) {
  if (
    !eventKeys.length ||
    eventKeys.length > 100 ||
    new Set(eventKeys).size !== eventKeys.length ||
    eventKeys.some((key) => key.length !== 64 || !/^[0-9a-f]{64}$/.test(key))
  )
    throw new Error(
      "Select from 1 to 100 distinct current notices before saving read status.",
    );
  const payload: ReadRequest = { event_keys: [...eventKeys] };
  return mutate<ReadResult>(
    `/api/v1/workspaces/${workspaceId}/notifications/read`,
    csrf,
    payload,
  );
}
