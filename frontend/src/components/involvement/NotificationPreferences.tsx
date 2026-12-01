/**
 * Notification preferences on My settings: for each kind, whether Engage emails the learner and
 * whether it shows in the in-app inbox. Required emails are labelled and cannot be turned off.
 */

import { motion } from "motion/react";
import type React from "react";
import {
  useNotificationPreferences,
  useUpdateNotificationPreference,
} from "../../hooks/useNotificationPreferences";
import { fluidSpring } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { NotificationKind, NotificationPreference } from "../../types";
import { Alert } from "../common/Alert";
import { Skeleton } from "../common/Skeleton";

/** Props for {@link PreferenceSwitch}. */
interface PreferenceSwitchProps {
  /** Accessible name, including the notification title so each switch is unique. */
  label: string;
  checked: boolean;
  disabled: boolean;
  onChange: (next: boolean) => void;
}

/**
 * On/off switch for one channel of one kind. Meets the 44px touch target.
 *
 * @param props - Accessible label, state and change handler.
 * @returns A switch button with role "switch".
 */
const PreferenceSwitch: React.FC<PreferenceSwitchProps> = ({
  label,
  checked,
  disabled,
  onChange,
}) => (
  <button
    type="button"
    role="switch"
    aria-checked={checked}
    aria-label={label}
    disabled={disabled}
    onClick={() => onChange(!checked)}
    className="flex h-11 w-14 shrink-0 cursor-pointer items-center justify-center rounded-control disabled:cursor-not-allowed disabled:opacity-60"
  >
    <span
      className={cn(
        "relative inline-flex h-7 w-12 items-center rounded-full p-0.5 transition-colors",
        checked ? "bg-primary" : "bg-control",
      )}
    >
      <motion.span
        aria-hidden="true"
        className="block h-6 w-6 rounded-full bg-surface-raised shadow-sm"
        animate={{ x: checked ? 20 : 0 }}
        transition={fluidSpring}
      />
    </span>
  </button>
);

/** Props for {@link PreferenceRow}. */
interface PreferenceRowProps {
  row: NotificationPreference;
  pending: boolean;
  onChange: (kind: NotificationKind, channel: "email" | "in_app", next: boolean) => void;
}

/**
 * One notification kind: its plain title and its email and in-app switches. Transactional kinds
 * show "Always on" for email instead of a switch.
 *
 * @param props - The row, whether a save is in flight, and the change handler.
 * @returns A list item for the preferences list.
 */
const PreferenceRow: React.FC<PreferenceRowProps> = ({ row, pending, onChange }) => (
  <li className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between">
    <div className="min-w-0 space-y-1">
      <p className="text-body text-text">{row.title}</p>
      {row.transactional && (
        <p className="text-small text-muted">
          Sent by email whatever you choose, because it confirms something you did.
        </p>
      )}
    </div>
    <div className="flex items-center gap-6">
      <div className="flex items-center gap-2">
        <span className="text-small text-text">Email</span>
        {row.transactional ? (
          <span className="text-small text-muted">Always on</span>
        ) : (
          <PreferenceSwitch
            label={`Email for ${row.title}`}
            checked={row.email}
            disabled={pending}
            onChange={(next) => onChange(row.kind, "email", next)}
          />
        )}
      </div>
      <div className="flex items-center gap-2">
        <span className="text-small text-text">In app</span>
        <PreferenceSwitch
          label={`In app for ${row.title}`}
          checked={row.in_app}
          disabled={pending}
          onChange={(next) => onChange(row.kind, "in_app", next)}
        />
      </div>
    </div>
  </li>
);

/**
 * Notification settings section for My settings.
 *
 * @returns The preferences list, with loading, error and save-failure states.
 */
export const NotificationPreferences: React.FC = () => {
  const preferences = useNotificationPreferences();
  const update = useUpdateNotificationPreference();

  return (
    <section
      aria-labelledby="notification-settings-heading"
      className="space-y-4 rounded-card border border-border bg-surface p-5 sm:p-6"
    >
      <div className="space-y-1">
        <h2 id="notification-settings-heading" className="text-heading text-text">
          Notifications
        </h2>
        <p className="text-body text-muted">
          Choose what Engage tells you about, and whether it arrives by email, in the app, or both.
          Turning off an email leaves your in-app inbox unchanged.
        </p>
      </div>

      {update.isError && (
        <Alert variant="danger" title="Change not saved">
          Your setting was not changed. Try again.
        </Alert>
      )}

      {preferences.isPending && <Skeleton className="h-24 w-full" />}

      {preferences.isError && (
        <Alert variant="danger" title="Notification settings could not load">
          Refresh the page to try again.
        </Alert>
      )}

      {preferences.isSuccess && (
        <ul className="divide-y divide-border">
          {preferences.data.preferences.map((row) => (
            <PreferenceRow
              key={row.kind}
              row={row}
              pending={update.isPending}
              onChange={(kind, channel, next) =>
                update.mutate(channel === "email" ? { kind, email: next } : { kind, in_app: next })
              }
            />
          ))}
        </ul>
      )}
    </section>
  );
};
