import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  markNotificationsRead,
  notificationsQuery,
  selectedNotificationKeys,
  unreadNotifications,
} from "./notifications";
import { NotificationRow } from "./NotificationViews";
import { useCommandScope } from "./useCommandScope";
import { Empty, ErrorNotice, Loading, PageHeading } from "./ui";

export function NotificationsPage() {
  const { workspace } = useWorkspace();
  return <Inbox key={workspace.id} />;
}
function Inbox() {
  const { workspace, session } = useWorkspace();
  const query = notificationsQuery(workspace.id, session.user_id);
  const inbox = useQuery(query);
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [saved, setSaved] = useState("");
  const unread = unreadNotifications(inbox.data ?? []);
  const selectedKeys = selectedNotificationKeys(inbox.data ?? [], selected);
  const markRead = useMutation({
    onMutate: () => setSaved(""),
    mutationFn: async (keys: string[]) => {
      const currentKeys = selectedNotificationKeys(
        inbox.data ?? [],
        new Set(keys),
      );
      if (currentKeys.length !== keys.length)
        throw new Error(
          "Refresh this inbox and select its current unread notices.",
        );
      const current = capture();
      const result = await markNotificationsRead(
        workspace.id,
        currentKeys,
        session.csrf_token,
      );
      return { current, result };
    },
    onSuccess: async ({ current, result }) => {
      await client.invalidateQueries({ queryKey: query.queryKey });
      if (current()) {
        setSelected(new Set());
        setSaved(
          `Read status saved for ${result.value.marked} ${result.value.marked === 1 ? "notice" : "notices"}.`,
        );
      }
    },
    onError: () => {
      void inbox.refetch();
    },
  });
  return (
    <>
      <PageHeading
        eyebrow="PRIVATE WORKSPACE ACTIVITY"
        title="Notifications"
        action={
          <button
            className="button button-secondary"
            onClick={() => void inbox.refetch()}
            disabled={inbox.isFetching}
          >
            Refresh
          </button>
        }
      >
        Your current failure and attention notices, with private read receipts.
      </PageHeading>
      <p className="field-help">
        Showing the latest 100 notices from the last 30 days. Resolved items may
        disappear. Marking a notice read records receipt; its underlying
        workflow or action still needs its own review.
      </p>
      <ErrorNotice error={inbox.error} onRetry={() => void inbox.refetch()} />
      <ErrorNotice error={markRead.error} />
      {saved && (
        <p className="notice" role="status">
          {saved}
        </p>
      )}
      {inbox.isPending ? (
        <Loading label="Loading private notices…" />
      ) : inbox.data?.length ? (
        <>
          <section className="panel">
            <h2>{unread.length} unread in this view</h2>
            <div className="button-row">
              <label className="consent">
                <input
                  type="checkbox"
                  checked={
                    unread.length > 0 && selectedKeys.length === unread.length
                  }
                  disabled={!unread.length || markRead.isPending}
                  onChange={(event) =>
                    setSelected(
                      event.target.checked
                        ? new Set(unread.map((notice) => notice.event_key))
                        : new Set(),
                    )
                  }
                />
                Select all unread in this view
              </label>
              <button
                className="button button-secondary"
                disabled={!selectedKeys.length || markRead.isPending}
                onClick={() => markRead.mutate(selectedKeys)}
              >
                {markRead.isPending
                  ? "Saving read status…"
                  : `Mark selected read (${selectedKeys.length})`}
              </button>
            </div>
          </section>
          {inbox.data.map((notice) => (
            <NotificationRow
              key={notice.event_key}
              notice={notice}
              selected={selected.has(notice.event_key)}
              pending={markRead.isPending}
              onSelect={(key, checked) =>
                setSelected((previous) => {
                  const next = new Set(previous);
                  if (checked) next.add(key);
                  else next.delete(key);
                  return next;
                })
              }
              onRead={(key) => markRead.mutate([key])}
            />
          ))}
        </>
      ) : inbox.isSuccess ? (
        <Empty title="No current attention notices">
          There are no notices for your account within this workspace's current
          30-day window.
        </Empty>
      ) : null}
    </>
  );
}
