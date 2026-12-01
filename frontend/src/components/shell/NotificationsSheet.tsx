/**
 * Inbox sheet: the learner's recent notifications, grouped Today and Earlier. Each row links to
 * the place it is about and is marked read when opened.
 */

import type React from "react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import {
  groupNotificationsByDay,
  useMarkNotificationsRead,
  useNotificationList,
} from "../../hooks/useNotifications";
import type { AppNotification } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";

/** Props for {@link NotificationsSheet}. */
export interface NotificationsSheetProps {
  /** Whether the sheet is open. The inbox is fetched only while it is open. */
  isOpen: boolean;
  /** Closes the sheet. */
  onClose: () => void;
}

/**
 * Formats a notification time for the learner's locale, for example "1 Dec, 09:30".
 *
 * @param iso - ISO 8601 timestamp from the server.
 * @returns A short local date and time.
 */
function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * One inbox row. Unread rows carry the visible word "New", so status is not shown by colour alone.
 *
 * @param props - The notification and the actions to run when it is opened.
 * @returns A list item containing a link to the notification's page.
 */
const NotificationRow: React.FC<{
  item: AppNotification;
  onOpen: (item: AppNotification) => void;
}> = ({ item, onOpen }) => {
  const unread = item.read_at === null;
  return (
    <li>
      <Link
        to={item.url || "/"}
        onClick={() => onOpen(item)}
        className="block min-h-11 rounded-control px-3 py-3 hover:bg-surface-subtle"
      >
        <span className="flex items-start justify-between gap-3">
          <span className="min-w-0 text-body font-semibold text-text">{item.title}</span>
          {unread && (
            <span className="shrink-0 rounded-control bg-primary px-2 py-0.5 text-caption font-semibold text-on-primary">
              New
            </span>
          )}
        </span>
        {item.body && <span className="mt-1 block text-small text-muted">{item.body}</span>}
        <time dateTime={item.created_at} className="mt-1 block text-caption text-muted">
          {formatWhen(item.created_at)}
        </time>
      </Link>
    </li>
  );
};

/**
 * Inbox sheet, with a Mark all as read action and Today / Earlier groups.
 *
 * @param props - Open state and the close handler.
 * @returns A modal sheet on phones and a dialog on wider screens.
 */
export const NotificationsSheet: React.FC<NotificationsSheetProps> = ({ isOpen, onClose }) => {
  const inbox = useNotificationList(isOpen);
  const markRead = useMarkNotificationsRead();
  const items = useMemo(() => inbox.data?.results ?? [], [inbox.data]);
  const groups = useMemo(() => groupNotificationsByDay(items, new Date()), [items]);
  const hasUnread = items.some((item) => item.read_at === null);

  const openItem = (item: AppNotification) => {
    if (item.read_at === null) {
      markRead.mutate({ ids: [item.id] });
    }
    onClose();
  };

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="Notifications" maxWidth="md">
      {inbox.isPending && (
        <div className="space-y-3" aria-live="polite">
          <p className="sr-only">Loading notifications</p>
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
        </div>
      )}

      {inbox.isError && (
        <Alert variant="danger" title="Notifications could not load">
          Close this and try again in a moment.
        </Alert>
      )}

      {inbox.isSuccess && items.length === 0 && (
        <EmptyState
          title="No notifications yet"
          description="Club news, event changes and reminders for your events appear here."
        />
      )}

      {inbox.isSuccess && items.length > 0 && (
        <div className="space-y-4">
          {hasUnread && (
            <div className="flex justify-end">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                isLoading={markRead.isPending}
                onClick={() => markRead.mutate("all")}
              >
                Mark all as read
              </Button>
            </div>
          )}

          {groups.today.length > 0 && (
            <section aria-labelledby="notifications-today">
              <h3 id="notifications-today" className="px-3 text-small font-semibold text-muted">
                Today
              </h3>
              <ul className="mt-1 divide-y divide-border">
                {groups.today.map((item) => (
                  <NotificationRow key={item.id} item={item} onOpen={openItem} />
                ))}
              </ul>
            </section>
          )}

          {groups.earlier.length > 0 && (
            <section aria-labelledby="notifications-earlier">
              <h3 id="notifications-earlier" className="px-3 text-small font-semibold text-muted">
                Earlier
              </h3>
              <ul className="mt-1 divide-y divide-border">
                {groups.earlier.map((item) => (
                  <NotificationRow key={item.id} item={item} onOpen={openItem} />
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </Modal>
  );
};
