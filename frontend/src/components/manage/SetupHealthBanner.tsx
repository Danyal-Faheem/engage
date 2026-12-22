/**
 * Banner on the home page for campus staff: how many setup checks fail, with a link to the setup
 * page. It shows nothing while the checks load, when they cannot load, and for a week after the
 * staff member hides it.
 */

import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useSetupFailureCount } from "../../hooks/useSetupHealth";
import { BANNER_HIDDEN_MS, bannerHiddenKey } from "../../lib/setupHealth";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";

/**
 * Reads whether this user hid the banner in the last week. Storage can be blocked, so a failure
 * reads as not hidden.
 *
 * @param userId - The signed-in user's id.
 * @returns True while the banner should stay away.
 */
function readHidden(userId: string): boolean {
  try {
    const hiddenAt = Number(window.localStorage.getItem(bannerHiddenKey(userId)));
    return Date.now() - hiddenAt < BANNER_HIDDEN_MS;
  } catch {
    return false;
  }
}

/**
 * Remembers when this user hid the banner. A failed write only means that it shows again on the
 * next visit.
 *
 * @param userId - The signed-in user's id.
 */
function writeHidden(userId: string): void {
  try {
    window.localStorage.setItem(bannerHiddenKey(userId), String(Date.now()));
  } catch {
    // Storage is unavailable, so the banner comes back on the next visit.
  }
}

/**
 * Renders the banner. Render it only for campus staff, because the server refuses everyone else.
 *
 * @param props - The signed-in staff member's id.
 * @returns The banner, or nothing when no check fails or it is hidden.
 */
export const SetupHealthBanner: React.FC<{ userId: string }> = ({ userId }) => {
  const [hidden, setHidden] = useState(() => readHidden(userId));
  if (hidden) return null;
  return (
    <FailureBanner
      onHide={() => {
        writeHidden(userId);
        setHidden(true);
      }}
    />
  );
};

/**
 * The banner itself. It is a component of its own, so that a hidden banner runs no checks.
 *
 * @param props - What hiding it does.
 * @returns The banner, or nothing when no check is known to fail.
 */
const FailureBanner: React.FC<{ onHide: () => void }> = ({ onHide }) => {
  const { data: failures } = useSetupFailureCount();
  if (!failures) return null;

  return (
    <Alert
      variant="warning"
      title={
        failures === 1
          ? "1 setup problem needs attention"
          : `${failures} setup problems need attention`
      }
    >
      <div className="flex flex-wrap items-center gap-x-4">
        <Link
          to="/manage/setup"
          className="inline-flex min-h-11 items-center font-semibold underline underline-offset-4"
        >
          See what to fix
        </Link>
        <Button variant="outline" size="sm" onClick={onHide}>
          Hide for 7 days
        </Button>
      </div>
    </Alert>
  );
};
