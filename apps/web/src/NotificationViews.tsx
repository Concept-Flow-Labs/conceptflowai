import { Link, NavLink } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { failureMessage } from "./api";
import {
  notificationCategory,
  notificationsQuery,
  notificationTarget,
  unreadNotifications,
  type Notification,
} from "./notifications";
import { Status, shortDate } from "./ui";

export function NotificationsNav({
  workspaceId,
  actorId,
  enabled,
}: {
  workspaceId: string;
  actorId: string;
  enabled: boolean;
}) {
  const inbox = useQuery({
    ...notificationsQuery(workspaceId, actorId),
    enabled,
    refetchInterval: enabled ? 30000 : false,
  });
  const count =
    enabled && inbox.data && !inbox.error
      ? unreadNotifications(inbox.data).length
      : undefined;
  const countLabel =
    count === undefined
      ? "unread count unavailable"
      : `${count} unread among recent notices`;
  return (
    <NavLink
      to="/app/notifications"
      aria-label={`Notifications, ${countLabel}`}
      title="Your latest 100 private notices from the last 30 days"
      className={({ isActive }) => (isActive ? "nav-item active" : "nav-item")}
    >
      <span aria-hidden="true">!</span>Notifications
      {count !== undefined && count > 0 && (
        <span className="status status-neutral" aria-hidden="true">
          {count}
        </span>
      )}
    </NavLink>
  );
}

export function NotificationRow({
  notice,
  selected,
  pending,
  onSelect,
  onRead,
}: {
  notice: Notification;
  selected: boolean;
  pending: boolean;
  onSelect: (key: string, checked: boolean) => void;
  onRead: (key: string) => void;
}) {
  const target = notificationTarget(notice.target);
  const unread = notice.read_at === null;
  return (
    <article
      className={`panel notification-row${unread ? " is-unread" : ""}`}
      aria-label={`${notice.title}, ${unread ? "unread" : "read"}`}
    >
      <div className="section-heading">
        <div>
          <p className="eyebrow">
            {notificationCategory(notice.category)} ·{" "}
            {unread ? "UNREAD" : "READ"}
          </p>
          <h2>{notice.title}</h2>
        </div>
        <Status state={notice.state} />
      </div>
      <p className="notification-time">{shortDate(notice.occurred_at)}</p>
      {notice.error_code && (
        <p>
          {failureMessage(notice.error_code)}{" "}
          <span className="error-code">{notice.error_code}</span>
        </p>
      )}
      <div className="button-row">
        {target ? (
          <Link className="text-link" to={target}>
            Review related item
          </Link>
        ) : (
          <span className="muted">Related item unavailable</span>
        )}
        {unread ? (
          <>
            <label className="consent">
              <input
                type="checkbox"
                checked={selected}
                disabled={pending}
                onChange={(event) =>
                  onSelect(notice.event_key, event.target.checked)
                }
                aria-label={`Select notice: ${notice.title}, ${shortDate(notice.occurred_at)}`}
              />
              Select
            </label>
            <button
              className="button button-small button-secondary"
              disabled={pending}
              onClick={() => onRead(notice.event_key)}
            >
              Mark read
            </button>
          </>
        ) : (
          <span className="muted">Read {shortDate(notice.read_at!)}</span>
        )}
      </div>
    </article>
  );
}
