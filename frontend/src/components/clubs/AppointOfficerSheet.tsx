/**
 * Sheet for making a club member an officer: who, which position or title, and until when.
 */

import type React from "react";
import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useBrand } from "../../hooks/useBrand";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useAppointOfficer, useOfficerPositions } from "../../hooks/useOfficerPositions";
import { useOrganizationMembers } from "../../hooks/useOrganizations";
import { useTerms } from "../../hooks/useTerms";
import { requestErrorMessage } from "../../lib/api";
import { addDays, campusToday, formatDay } from "../../lib/reportRanges";
import { pluralize } from "../../lib/utils";
import type { OfficerPosition, Organization, PublicMember } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Input, SearchInput } from "../common/Input";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";
import { getMemberName } from "./memberName";

/** Longest officer title. Matches the API. */
const TITLE_MAX_LENGTH = 120;
/** The server ignores a shorter search, so the full list is shown until then. */
const SEARCH_MIN_LENGTH = 2;
const SEARCH_DELAY_MS = 250;
/** Most people listed at once. The search finds the rest. */
const MAX_LISTED = 20;
/** A term that ends within this many days gives a short seat, so the sheet points it out. */
const TERM_ENDS_SOON_DAYS = 14;
/** Select value for a seat with a title of its own instead of a club position. */
const OTHER_TITLE = "other";

/** What the sheet opens with: the vacant position, or the member, that the user started from. */
export interface AppointTarget {
  position?: OfficerPosition;
  member?: PublicMember;
}

/** What the user has changed since the sheet opened. A field that is absent keeps its default. */
interface AppointmentDraft {
  /** The chosen member, or null after "Change". */
  member?: PublicMember | null;
  position?: string;
  title?: string;
  term?: string;
  endsOn?: string;
}

/** Props for {@link AppointOfficerSheet}. */
export interface AppointOfficerSheetProps {
  organization: Organization;
  /** Where the user started from, or null while the sheet is closed. */
  target: AppointTarget | null;
  onClose: () => void;
  /** Called with a sentence that says what changed, after the member is appointed. */
  onAppointed: (message: string) => void;
}

/**
 * Appoints an active member to a club position, or to a seat with only a title. The seat ends with
 * its term unless the user sets another last day.
 *
 * The form waits for the club's positions and the terms. Without them a quick submit would give a
 * seat with no position or no last day. Closing the sheet with changes in it asks first, and the
 * question replaces the form in place.
 *
 * @param props - The club, what to start from, and the callbacks.
 * @returns The sheet, or nothing while it is closed.
 */
export const AppointOfficerSheet: React.FC<AppointOfficerSheetProps> = ({
  organization,
  target,
  onClose,
  onAppointed,
}) => {
  const [draft, setDraft] = useState<AppointmentDraft>({});
  const [search, setSearch] = useState("");
  const [isMemberMissing, setIsMemberMissing] = useState(false);
  const [isAskingToDiscard, setIsAskingToDiscard] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);
  const changeRef = useRef<HTMLButtonElement>(null);
  const keepEditingRef = useRef<HTMLButtonElement>(null);

  const searchText = useDebouncedValue(search.trim(), SEARCH_DELAY_MS);
  const members = useOrganizationMembers(
    target ? organization.slug : null,
    undefined,
    searchText.length >= SEARCH_MIN_LENGTH ? searchText : undefined,
  );
  const positionsQuery = useOfficerPositions(organization.id);
  const termsQuery = useTerms();
  const appointMutation = useAppointOfficer(organization.id);

  const isReady = Boolean(positionsQuery.data && termsQuery.data);
  const hasFailed = !isReady && (positionsQuery.isError || termsQuery.isError);
  const positions = positionsQuery.data ?? [];
  const today = campusToday(useBrand().campus_timezone, new Date());
  const openPositions = positions.filter((position) => position.can_appoint);
  // The server refuses to move someone out of a seat the viewer may not fill, so leave them out.
  const lockedIds = new Set(
    positions
      .filter((position) => !position.can_appoint)
      .flatMap((position) => position.holders.map((holder) => holder.membership_id)),
  );
  const candidates = members.data?.filter((candidate) => !lockedIds.has(candidate.id)) ?? [];
  const openTerms = termsQuery.data?.filter((term) => term.ends_on >= today) ?? [];

  const member = draft.member === undefined ? (target?.member ?? null) : draft.member;
  const chosenPosition =
    draft.position ?? target?.position?.id ?? (openPositions.length > 0 ? "" : OTHER_TITLE);
  // Undefined for "Other title", and for a position deleted while the sheet was open.
  const position = openPositions.find((option) => option.id === chosenPosition);
  const positionValue = position?.id ?? (chosenPosition === OTHER_TITLE ? OTHER_TITLE : "");
  const title = draft.title ?? "";
  const term =
    draft.term === undefined
      ? openTerms.find((option) => option.is_current)
      : openTerms.find((option) => option.id === draft.term);
  const endsOn = draft.endsOn ?? term?.ends_on ?? "";

  const change = (changes: AppointmentDraft): void => {
    setDraft((current) => ({ ...current, ...changes }));
  };

  // The list and the chosen person replace each other, so focus moves to what took their place.
  const chooseMember = (chosen: PublicMember | null): void => {
    flushSync(() => {
      change({ member: chosen });
      setIsMemberMissing(false);
    });
    (chosen ? changeRef : searchRef).current?.focus();
  };

  const close = (): void => {
    appointMutation.reset();
    setDraft({});
    setSearch("");
    setIsMemberMissing(false);
    setIsAskingToDiscard(false);
    onClose();
  };

  // Close, Escape, the scrim, a drag and Cancel all come here.
  const requestClose = (): void => {
    if (isAskingToDiscard) {
      setIsAskingToDiscard(false);
    } else if (Object.keys(draft).length > 0) {
      flushSync(() => setIsAskingToDiscard(true));
      keepEditingRef.current?.focus();
    } else {
      close();
    }
  };

  const submit = (event: React.FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (!member) {
      flushSync(() => setIsMemberMissing(true));
      searchRef.current?.focus();
      return;
    }
    const seatTitle = position ? position.title : title.trim();
    appointMutation.mutate(
      {
        membershipId: member.id,
        positionId: position?.id ?? null,
        title: seatTitle,
        termId: term?.id ?? null,
        // A seat without its own last day follows the term, even if staff move the term's end.
        endsOn: endsOn && endsOn !== term?.ends_on ? endsOn : null,
      },
      {
        onSuccess: () => {
          onAppointed(`${getMemberName(member)} is now ${seatTitle || "an officer"}.`);
          close();
        },
      },
    );
  };

  const holderNames = position?.holders
    .filter((holder) => holder.membership_id !== member?.id)
    .map((holder) => holder.display_name || "a member with no name");

  return (
    <Modal
      isOpen={target !== null}
      onClose={requestClose}
      title="Appoint an officer"
      subtitle={[position?.title, organization.name].filter(Boolean).join(" · ")}
    >
      {isAskingToDiscard ? (
        <div className="space-y-4">
          <p className="text-body text-text">Discard your changes?</p>
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button ref={keepEditingRef} variant="outline" onClick={requestClose}>
              Keep editing
            </Button>
            <Button variant="danger" onClick={close}>
              Discard
            </Button>
          </div>
        </div>
      ) : hasFailed ? (
        <LoadFailure
          message="The positions and terms did not load."
          onRetry={() => {
            positionsQuery.refetch();
            termsQuery.refetch();
          }}
        />
      ) : !isReady ? (
        <div role="status" aria-busy="true" className="space-y-3">
          <span className="sr-only">Loading positions and terms</span>
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-full" />
        </div>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          {member ? (
            <div className="space-y-1">
              <p className="text-body font-semibold text-text">Member</p>
              <div className="flex items-center justify-between gap-3 rounded-control border border-border px-3 py-1">
                <MemberLines member={member} />
                <Button
                  ref={changeRef}
                  type="button"
                  size="sm"
                  variant="tertiary"
                  onClick={() => chooseMember(null)}
                  aria-label={`Change ${getMemberName(member)}`}
                >
                  Change
                </Button>
              </div>
              {member.role === "officer" && (
                <p className="text-small text-muted">
                  Already an officer. This moves them to the new seat.
                </p>
              )}
            </div>
          ) : (
            <div className="space-y-2">
              <FormField
                id="appoint-member-search"
                label="Member"
                error={isMemberMissing ? "Choose a member from the list." : undefined}
              >
                {(a11y) => (
                  <SearchInput
                    {...a11y}
                    ref={searchRef}
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                    onClear={() => setSearch("")}
                    // Enter in the search box would submit the form before anyone is chosen.
                    onKeyDown={(event) => {
                      if (event.key === "Enter") event.preventDefault();
                    }}
                    placeholder="Search by name or email"
                    autoComplete="off"
                    enterKeyHint="search"
                  />
                )}
              </FormField>
              {members.isError ? (
                <LoadFailure message="Members did not load." onRetry={() => members.refetch()} />
              ) : (
                <p role="status" className="text-small text-muted">
                  {memberListStatus(members.isLoading, candidates.length, searchText)}
                </p>
              )}
              {candidates.length > 0 && (
                <ul aria-label="Members to choose from" className="border-t border-border">
                  {candidates.slice(0, MAX_LISTED).map((candidate) => (
                    <li key={candidate.id} className="border-b border-border">
                      <button
                        type="button"
                        onClick={() => chooseMember(candidate)}
                        className="flex min-h-11 w-full items-center rounded-control px-3 py-1 text-left hover:bg-surface-subtle transition-colors"
                      >
                        <MemberLines member={candidate} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <FormField
            id="appoint-position"
            label="Position"
            hint={
              holderNames && holderNames.length > 0
                ? `Held by ${holderNames.join(", ")}. Appointing someone else does not end that seat.`
                : undefined
            }
          >
            {(a11y) => (
              <select
                {...a11y}
                required
                value={positionValue}
                onChange={(event) => change({ position: event.target.value })}
                className={controlClassName}
              >
                <option value="" disabled>
                  Choose a position
                </option>
                {openPositions.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.holders.length > 0 ? `${option.title} (held)` : option.title}
                  </option>
                ))}
                <option value={OTHER_TITLE}>Other title</option>
              </select>
            )}
          </FormField>

          {positionValue === OTHER_TITLE && (
            <FormField
              id="appoint-title"
              label="Title"
              optional
              hint="For example, Webmaster. Leave empty for an officer with no title."
            >
              {(a11y) => (
                <Input
                  {...a11y}
                  value={title}
                  maxLength={TITLE_MAX_LENGTH}
                  onChange={(event) => change({ title: event.target.value })}
                />
              )}
            </FormField>
          )}

          <FormField
            id="appoint-term"
            label="Term"
            hint={
              term && term.ends_on <= addDays(today, TERM_ENDS_SOON_DAYS) ? (
                <span className="font-semibold text-text">
                  This term ends soon, on {formatDay(term.ends_on)}. For a longer seat, choose a
                  later term or last day.
                </span>
              ) : undefined
            }
          >
            {(a11y) => (
              <select
                {...a11y}
                value={term?.id ?? ""}
                // The last day follows the new term, so a date set for the old one is dropped.
                onChange={(event) => change({ term: event.target.value, endsOn: undefined })}
                className={controlClassName}
              >
                <option value="">No term</option>
                {openTerms.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.name}
                  </option>
                ))}
              </select>
            )}
          </FormField>

          <FormField
            id="appoint-ends-on"
            label="Last day"
            optional
            hint={
              term
                ? `Leave empty to end the seat with the term, on ${formatDay(term.ends_on)}.`
                : "Leave empty for a seat with no end."
            }
          >
            {(a11y) => (
              <Input
                {...a11y}
                type="date"
                className="scheme-light-dark"
                min={today}
                value={endsOn}
                onChange={(event) => change({ endsOn: event.target.value })}
              />
            )}
          </FormField>

          {appointMutation.isError && (
            <Alert variant="danger">
              {requestErrorMessage(
                appointMutation.error,
                "The appointment was not saved. Try again.",
              )}
            </Alert>
          )}

          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button type="button" variant="outline" onClick={requestClose}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" isLoading={appointMutation.isPending}>
              Appoint
            </Button>
          </div>
        </form>
      )}
    </Modal>
  );
};

/**
 * Error for data the sheet needs, with a button that asks for it again.
 *
 * @param props - What failed, and the handler that loads it again.
 * @returns The alert.
 */
const LoadFailure: React.FC<{ message: string; onRetry: () => void }> = ({ message, onRetry }) => (
  <Alert
    variant="danger"
    action={
      <Button type="button" size="sm" variant="outline" onClick={onRetry}>
        Try again
      </Button>
    }
  >
    {message}
  </Alert>
);

/**
 * A member's name, with their email address and any officer title below it.
 *
 * @param props - The member to show.
 * @returns The two lines of text.
 */
const MemberLines: React.FC<{ member: PublicMember }> = ({ member }) => {
  const name = getMemberName(member);
  const email = member.user?.email;
  const seat = member.role === "officer" ? member.officer_title || "Officer" : null;
  const details = [email === name ? null : email, seat].filter(Boolean).join(" · ");
  return (
    <span className="min-w-0">
      <span className="block break-words text-body text-text">{name}</span>
      {details && <span className="block break-words text-small text-muted">{details}</span>}
    </span>
  );
};

/**
 * Says what the member list shows, for sighted users and screen readers alike.
 *
 * @param isLoading - Whether the first list is still loading.
 * @param count - How many members can be chosen.
 * @param searchText - The search the list answers.
 * @returns One sentence.
 */
function memberListStatus(isLoading: boolean, count: number, searchText: string): string {
  if (isLoading) return "Loading members.";
  if (count > MAX_LISTED)
    return `Showing ${MAX_LISTED} of ${count} members. Search to find others.`;
  if (count > 0) return `${count} ${pluralize(count, "member")}.`;
  return searchText.length >= SEARCH_MIN_LENGTH
    ? `No members match "${searchText}".`
    : "No members to choose yet. People who join the club appear here.";
}
