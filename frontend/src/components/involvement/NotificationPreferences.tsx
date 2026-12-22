/**
 * Notification preferences on My settings: for each kind, whether Engage emails the learner, whether
 * it shows in the in-app inbox, and whether this device gets a push. Required emails are labelled and
 * cannot be turned off.
 */

import { motion } from "motion/react";
import type React from "react";
import {
  useNotificationPreferences,
  useUpdateNotificationPreference,
} from "../../hooks/useNotificationPreferences";
import { type DevicePush, useDevicePush } from "../../hooks/usePushNotifications";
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
  /** Whether this device is subscribed, which is when the push switch means anything. */
  showPush: boolean;
  onChange: (kind: NotificationKind, channel: "email" | "in_app" | "push", next: boolean) => void;
}

/**
 * One notification kind: its plain title and its email, in-app and push switches. Transactional
 * kinds show "Always on" for email instead of a switch.
 *
 * @param props - The row, whether a save is in flight, whether push applies here, and the handler.
 * @returns A list item for the preferences list.
 */
const PreferenceRow: React.FC<PreferenceRowProps> = ({ row, pending, showPush, onChange }) => (
  <li className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between">
    <div className="min-w-0 space-y-1">
      <p className="text-body text-text">{row.title}</p>
      {row.transactional && (
        <p className="text-small text-muted">
          Sent by email whatever you choose, because it confirms something you did.
        </p>
      )}
    </div>
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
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
      {showPush && (
        <div className="flex items-center gap-2">
          <span className="text-small text-text">Push</span>
          <PreferenceSwitch
            label={`Push for ${row.title}`}
            checked={row.push}
            disabled={pending}
            onChange={(next) => onChange(row.kind, "push", next)}
          />
        </div>
      )}
    </div>
  </li>
);

/** Props for {@link DevicePushPanel}. */
interface DevicePushPanelProps {
  devicePush: DevicePush;
}

/**
 * The "on this device" push control. Says what to do on iPhone and iPad, and why a browser cannot
 * push, instead of showing a switch that cannot work.
 *
 * @param props - The device push state and actions.
 * @returns The push explanation or switch, or nothing when the server has push turned off.
 */
const DevicePushPanel: React.FC<DevicePushPanelProps> = ({ devicePush }) => {
  if (!devicePush.serverEnabled) {
    return null;
  }
  if (devicePush.support === "needs-home-screen") {
    return (
      <p className="text-body text-muted">
        On iPhone and iPad, add Engage to your Home Screen first (iOS 16.4 or later). Then turn on
        push notifications here.
      </p>
    );
  }
  if (devicePush.support === "unsupported") {
    return (
      <p className="text-body text-muted">
        This browser cannot show push notifications. Engage still lists them in your inbox.
      </p>
    );
  }
  const on = devicePush.subscribed === true;
  return (
    <div className="flex items-start justify-between gap-4 rounded-control border border-border p-4">
      <div className="min-w-0 space-y-1">
        <p className="text-body text-text">Push notifications on this device</p>
        <p className="text-small text-muted">
          A short alert with the title only. Open Engage from it to see the details.
        </p>
      </div>
      <PreferenceSwitch
        label="Push notifications on this device"
        checked={on}
        disabled={devicePush.pending || devicePush.subscribed === undefined}
        onChange={(next) => (next ? devicePush.enable() : devicePush.disable())}
      />
    </div>
  );
};

/**
 * Notification settings section for My settings.
 *
 * @returns The device push control, the preferences list, and loading, error and save states.
 */
export const NotificationPreferences: React.FC = () => {
  const preferences = useNotificationPreferences();
  const update = useUpdateNotificationPreference();
  const devicePush = useDevicePush();
  const showPush = devicePush.subscribed === true;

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

      <DevicePushPanel devicePush={devicePush} />

      {devicePush.error === "denied" && (
        <Alert variant="danger" title="Notifications are blocked">
          Allow notifications for Engage in your browser or phone settings, then try again.
        </Alert>
      )}

      {devicePush.error === "limited" && (
        <Alert variant="danger" title="Push could not be changed">
          Too many attempts. Try again later.
        </Alert>
      )}

      {devicePush.error === "failed" && (
        <Alert variant="danger" title="Push could not be changed">
          Your device setting was not changed. Try again.
        </Alert>
      )}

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
              showPush={showPush}
              onChange={(kind, channel, next) =>
                update.mutate(
                  channel === "email"
                    ? { kind, email: next }
                    : channel === "push"
                      ? { kind, push: next }
                      : { kind, in_app: next },
                )
              }
            />
          ))}
        </ul>
      )}
    </section>
  );
};
