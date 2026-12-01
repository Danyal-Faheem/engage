/**
 * Calendar section of "My activity". Shows the student's feed link when the server can show it,
 * offers copy and subscribe links, and lets them reset the link or turn it off. The link is a
 * bearer credential, so it is shown only to its owner and never cached.
 */

import { Calendar, Check, Copy, ExternalLink, RotateCw } from "lucide-react";
import type React from "react";
import { useState } from "react";
import {
  useCalendarToken,
  useRevokeCalendarToken,
  useRotateCalendarToken,
} from "../../hooks/useCalendarToken";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import { requestErrorMessage } from "../../lib/api";
import { calendarFeedUrl, calendarSubscribeLinks } from "../../lib/calendarLinks";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";

const linkButton =
  "inline-flex min-h-(--control-height-touch) items-center justify-center gap-1.5 rounded-control border border-primary bg-surface px-4 font-semibold text-link hover:bg-surface-tint";

const textLink =
  "inline-flex min-h-(--control-height-touch) items-center gap-1 font-semibold text-link underline underline-offset-2";

/**
 * The calendar panel on My activity: create, show, copy, subscribe to, reset and turn off the
 * student's calendar feed link.
 *
 * @returns The calendar section.
 */
export const CalendarFeedSection: React.FC = () => {
  const { data: link, isLoading, isError, refetch } = useCalendarToken();
  const rotate = useRotateCalendarToken();
  const revoke = useRevokeCalendarToken();
  const { copied, copyFailed, copy } = useCopyFeedback();
  const [isRevokeOpen, setIsRevokeOpen] = useState(false);

  const feedPath = link?.feed_path ?? null;
  const feedUrl =
    feedPath && typeof window !== "undefined"
      ? calendarFeedUrl(feedPath, window.location.origin)
      : null;
  const links = feedUrl ? calendarSubscribeLinks(feedUrl) : null;

  const createLink = () => rotate.mutate(undefined);

  const closeRevoke = () => {
    revoke.reset();
    setIsRevokeOpen(false);
  };

  const mutationError = rotate.isError ? rotate.error : null;

  const turnOffButton = (
    <Button variant="tertiary" onClick={() => setIsRevokeOpen(true)}>
      Turn off link
    </Button>
  );

  let body: React.ReactNode;
  if (isLoading) {
    body = <Skeleton className="h-10 w-full rounded-control" />;
  } else if (isError) {
    body = (
      <Alert
        variant="danger"
        aria-live="assertive"
        title="Could not load your calendar link"
        action={
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            Try again
          </Button>
        }
      />
    );
  } else if (!link?.active) {
    body = (
      <Button variant="secondary" onClick={createLink} isLoading={rotate.isPending}>
        <Calendar className="mr-1.5 size-4" aria-hidden="true" />
        <span>Subscribe to calendar</span>
      </Button>
    );
  } else if (feedUrl && links) {
    body = (
      <div className="space-y-3">
        <div className="select-all truncate rounded-control border border-border bg-surface-subtle p-2.5 font-mono text-small text-text">
          {feedUrl}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" onClick={() => void copy(feedUrl)}>
            {copied ? (
              <>
                <Check className="mr-1.5 size-4 text-success-text" aria-hidden="true" />
                <span>Copied</span>
              </>
            ) : (
              <>
                <Copy className="mr-1.5 size-4" aria-hidden="true" />
                <span>Copy link</span>
              </>
            )}
            <span className="sr-only"> to the calendar feed</span>
          </Button>
          <a href={links.webcal} className={linkButton}>
            <ExternalLink className="size-4" aria-hidden="true" />
            <span>Open in calendar app</span>
          </a>
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <a href={links.google} target="_blank" rel="noopener noreferrer" className={textLink}>
            Add to Google Calendar
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
          <a href={links.outlook} target="_blank" rel="noopener noreferrer" className={textLink}>
            Add to Outlook
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
          <Button variant="tertiary" onClick={createLink} isLoading={rotate.isPending}>
            <RotateCw className="mr-1.5 size-4" aria-hidden="true" />
            <span>Reset link</span>
            <span className="sr-only"> for the calendar feed</span>
          </Button>
          {turnOffButton}
        </div>
        <p className="text-small text-muted">
          Anyone with this link can see your RSVPs. Reset it or turn it off to stop the old link
          working.
        </p>
      </div>
    );
  } else {
    body = (
      <div className="space-y-3">
        <p className="text-body text-text">Create a new link to see it again.</p>
        <p className="text-small text-muted">
          The link you already added keeps working until you reset or turn it off.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" onClick={createLink} isLoading={rotate.isPending}>
            <RotateCw className="mr-1.5 size-4" aria-hidden="true" />
            <span>Create new link</span>
          </Button>
          {turnOffButton}
        </div>
      </div>
    );
  }

  return (
    <section aria-labelledby="calendar-heading" className="space-y-3">
      <h2 id="calendar-heading" className="text-heading text-text">
        Calendar
      </h2>
      <p className="text-body text-muted">
        Add your RSVPs to Apple Calendar, Google Calendar or Outlook.
      </p>
      {mutationError && (
        <Alert variant="danger" aria-live="assertive">
          {requestErrorMessage(mutationError, "Your calendar link did not change. Try again.")}
        </Alert>
      )}
      {copyFailed && (
        <p role="alert" className="text-small text-danger-text">
          Could not copy to clipboard.
        </p>
      )}
      {body}
      <Modal
        isOpen={isRevokeOpen}
        onClose={closeRevoke}
        title="Turn off calendar link?"
        maxWidth="sm"
      >
        <div className="space-y-4">
          {revoke.isError && (
            <Alert variant="danger" aria-live="assertive">
              {requestErrorMessage(revoke.error, "The link is still on. Try again.")}
            </Alert>
          )}
          <p className="text-body text-text">
            Calendar apps that use this link will stop getting your RSVPs. You can create a new link
            later.
          </p>
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={closeRevoke}>
              Cancel
            </Button>
            <Button
              variant="danger"
              isLoading={revoke.isPending}
              onClick={() => revoke.mutate(undefined, { onSuccess: closeRevoke })}
            >
              Turn off link
            </Button>
          </div>
        </div>
      </Modal>
    </section>
  );
};
