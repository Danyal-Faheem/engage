/**
 * Header notifications bell. Shows the unread count as text ("3 new"), not only as a dot, and
 * opens the inbox sheet.
 */

import { Bell } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { unreadLabel, useUnreadNotificationCount } from "../../hooks/useNotifications";
import { cn } from "../../lib/utils";
import { NotificationsSheet } from "./NotificationsSheet";

/**
 * Bell button in the header, with the unread count as visible text beside the icon.
 *
 * The count polls every minute and refetches on focus (see `useUnreadNotificationCount`). While
 * the count is unknown, or zero, only the icon shows.
 *
 * @returns The bell button and the inbox sheet it opens.
 */
export const NotificationBell: React.FC = () => {
  const [isOpen, setIsOpen] = useState(false);
  const unread = useUnreadNotificationCount();
  const count = unread.data ?? 0;
  const label = unreadLabel(count);

  return (
    <>
      <button
        type="button"
        onClick={() => setIsOpen(true)}
        aria-haspopup="dialog"
        aria-label={label ? `Notifications, ${label}` : "Notifications"}
        data-testid="notification-bell"
        className={cn(
          "flex min-h-11 cursor-pointer select-none items-center gap-2 rounded-control px-2 text-text transition-colors hover:bg-surface-subtle sm:px-3",
          isOpen && "bg-surface-subtle",
        )}
      >
        <Bell className="size-5" aria-hidden="true" />
        {label && (
          <span aria-hidden="true" className="text-small font-semibold text-text">
            {label}
          </span>
        )}
      </button>
      <NotificationsSheet isOpen={isOpen} onClose={() => setIsOpen(false)} />
    </>
  );
};
