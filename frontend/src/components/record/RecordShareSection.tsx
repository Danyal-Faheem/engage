/**
 * The Share section of the record page. A share link opens the record, read-only, to anyone who
 * has it, without signing in, until it expires or the student revokes it. The token comes back once,
 * when the link is made. It is kept only in this component's state, so it is gone once the page is
 * left.
 */

import { Check, Copy } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import { useCreateRecordShare, useRecordShares, useRevokeRecordShare } from "../../hooks/useRecord";
import { requestErrorMessage } from "../../lib/api";
import {
  formatRecordDay,
  SHARE_EXPIRY_CHOICES,
  shareContentsLabel,
  shareExpiryLabel,
  shareUrlFor,
} from "../../lib/record";
import { cn } from "../../lib/utils";
import type { RecordShare, RecordShareExpiry } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";

/** Live share links one student may hold at once. The server enforces the same limit. */
const MAX_LIVE_SHARE_LINKS = 5;

/** A link made on this page. Its URL is the only place the token is kept. */
interface NewLink {
  id: string;
  url: string;
  expiresOn: string;
  includeUnlisted: boolean;
}

/** Props for {@link RecordShareSection}. */
export interface RecordShareSectionProps {
  /** Extra classes for the section, such as hiding it when printed. */
  className?: string;
}

/**
 * Makes share links, shows the one just made with a copy button, lists the live links with their
 * expiry, and revokes them after a confirmation.
 *
 * @param props - Optional classes for the section.
 * @returns The share section.
 */
export const RecordShareSection: React.FC<RecordShareSectionProps> = ({ className }) => {
  const { data: shares, isLoading, isError, refetch } = useRecordShares();
  const create = useCreateRecordShare();
  const revoke = useRevokeRecordShare();
  const { copied, copyFailed, copy } = useCopyFeedback();
  const [expiresInDays, setExpiresInDays] = useState<RecordShareExpiry>(30);
  const [includeUnlisted, setIncludeUnlisted] = useState(false);
  const [newLink, setNewLink] = useState<NewLink | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<RecordShare | null>(null);

  const liveCount = shares?.length ?? 0;
  const atLimit = liveCount >= MAX_LIVE_SHARE_LINKS;

  const onCreate = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    create.mutate(
      { expires_in_days: expiresInDays, include_unlisted: includeUnlisted },
      {
        onSuccess: (link) =>
          setNewLink({
            id: link.id,
            url: shareUrlFor(link.path, window.location.origin),
            expiresOn: link.expires_on,
            includeUnlisted: link.include_unlisted,
          }),
      },
    );
  };

  const closeRevoke = () => {
    revoke.reset();
    setRevokeTarget(null);
  };

  const confirmRevoke = () => {
    if (!revokeTarget) return;
    const target = revokeTarget;
    revoke.mutate(target.id, {
      onSuccess: () => {
        if (newLink?.id === target.id) setNewLink(null);
        closeRevoke();
      },
    });
  };

  return (
    <section
      aria-labelledby="record-share-heading"
      className={cn("space-y-5 border-t border-border pt-6", className)}
    >
      <div className="space-y-1">
        <h2 id="record-share-heading" className="text-heading text-text">
          Share your record
        </h2>
        <p className="text-body text-muted">
          Make a link that anyone can open without signing in. You choose whether it shows your
          whole record. You can have up to {MAX_LIVE_SHARE_LINKS} live links at once.
        </p>
      </div>

      {create.isError && (
        <Alert variant="danger" aria-live="assertive">
          {requestErrorMessage(create.error, "Your link was not made. Try again.")}
        </Alert>
      )}

      {newLink && (
        <div className="space-y-3 rounded-card border border-border bg-surface p-4">
          <p className="text-body font-semibold text-text">Your new link</p>
          <p className="text-small text-muted">
            Copy it now. For your privacy it is not shown again after you leave this page. Open it
            to check what it shows before you send it.
          </p>
          <p className="select-all break-all rounded-control border border-border bg-surface-subtle p-2.5 font-mono text-small text-text">
            {newLink.url}
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" onClick={() => void copy(newLink.url)}>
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
            </Button>
            <a
              href={newLink.url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-11 items-center text-link hover:underline"
            >
              Open link
              <span className="sr-only"> (opens in a new tab)</span>
            </a>
            <span className="text-small text-muted">{shareExpiryLabel(newLink.expiresOn)}</span>
          </div>
          <p className="text-small text-muted">{shareContentsLabel(newLink.includeUnlisted)}</p>
          {copyFailed && (
            <p role="alert" className="text-small text-danger-text">
              Could not copy to clipboard.
            </p>
          )}
        </div>
      )}

      <form onSubmit={onCreate} className="space-y-3">
        <FormField
          id="record-share-expiry"
          label="Link lasts"
          hint="The link stops working after this long, or sooner if you turn it off."
        >
          {(a11y) => (
            <select
              id={a11y.id}
              value={String(expiresInDays)}
              onChange={(event) => {
                const choice = SHARE_EXPIRY_CHOICES.find(
                  (option) => String(option.days) === event.target.value,
                );
                if (choice) setExpiresInDays(choice.days);
              }}
              aria-describedby={a11y["aria-describedby"]}
              disabled={create.isPending || atLimit}
              className={controlClassName}
            >
              {SHARE_EXPIRY_CHOICES.map((choice) => (
                <option key={choice.days} value={String(choice.days)}>
                  {choice.label}
                </option>
              ))}
            </select>
          )}
        </FormField>
        <label className="flex min-h-11 cursor-pointer items-start gap-3">
          <input
            type="checkbox"
            checked={includeUnlisted}
            onChange={(event) => setIncludeUnlisted(event.target.checked)}
            aria-labelledby="record-share-unlisted-label"
            aria-describedby="record-share-unlisted-hint"
            disabled={create.isPending || atLimit}
            className="mt-1 size-4 shrink-0 accent-primary"
          />
          <span className="min-w-0 space-y-0.5">
            <span id="record-share-unlisted-label" className="block text-body text-text">
              Include unlisted clubs and members-only events
            </span>
            <span id="record-share-unlisted-hint" className="block text-small text-muted">
              Only members can see an unlisted club. While this is off, the link leaves out those
              clubs, your roles and events in them, every members-only event, and any badge you
              could not earn without them.
            </span>
          </span>
        </label>
        {atLimit && (
          <p className="text-small text-muted">
            You have {MAX_LIVE_SHARE_LINKS} live links. Turn one off to make another.
          </p>
        )}
        <Button type="submit" variant="secondary" isLoading={create.isPending} disabled={atLimit}>
          Make link
        </Button>
      </form>

      <div className="space-y-2">
        <h3 className="text-small font-semibold text-text">Live links</h3>
        {isLoading ? (
          <Skeleton className="h-12 w-full rounded-control" />
        ) : isError ? (
          <Alert
            variant="danger"
            aria-live="assertive"
            title="Could not load your links"
            action={
              <Button variant="outline" size="sm" onClick={() => void refetch()}>
                Try again
              </Button>
            }
          />
        ) : liveCount === 0 ? (
          <p className="text-body text-muted">You have no live links.</p>
        ) : (
          <ul className="divide-y divide-border border-y border-border">
            {shares?.map((share) => (
              <li key={share.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="space-y-0.5">
                  <p className="text-body text-text">{shareExpiryLabel(share.expires_on)}</p>
                  <p className="text-small text-muted">Made {formatRecordDay(share.created_on)}</p>
                  <p className="text-small text-muted">
                    {shareContentsLabel(share.include_unlisted)}
                  </p>
                </div>
                <Button variant="tertiary" onClick={() => setRevokeTarget(share)}>
                  Revoke link
                  <span className="sr-only"> made {formatRecordDay(share.created_on)}</span>
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <Modal
        isOpen={revokeTarget !== null}
        onClose={closeRevoke}
        title="Turn off this link?"
        maxWidth="sm"
      >
        <div className="space-y-4">
          {revoke.isError && (
            <Alert variant="danger" aria-live="assertive">
              {requestErrorMessage(revoke.error, "The link is still on. Try again.")}
            </Alert>
          )}
          <p className="text-body text-text">
            Anyone with this link will see a message that it is not available. You can make a new
            link at any time.
          </p>
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={closeRevoke}>
              Cancel
            </Button>
            <Button variant="danger" isLoading={revoke.isPending} onClick={confirmRevoke}>
              Turn off link
            </Button>
          </div>
        </div>
      </Modal>
    </section>
  );
};
