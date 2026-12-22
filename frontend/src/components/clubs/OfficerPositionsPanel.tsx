/**
 * Officer positions on the Members tab, with who holds each one. Campus staff add, rename, mark the
 * primary contact and delete positions. Officers read every position and edit the handover notes of
 * the seat they hold. Whoever may appoint officers fills vacant positions and ends seats here.
 */

import { Trash2 } from "lucide-react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import {
  useCreateOfficerPosition,
  useDeleteOfficerPosition,
  useOfficerPositions,
  useUpdateOfficerPosition,
} from "../../hooks/useOfficerPositions";
import { requestErrorMessage } from "../../lib/api";
import { canEditHandoverNotes } from "../../lib/officerPositions";
import { formatDay } from "../../lib/reportRanges";
import type { OfficerPosition, Organization, PublicMember } from "../../types";
import { Alert } from "../common/Alert";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { controlClassName, FormField } from "../common/FormField";
import { Input } from "../common/Input";
import { Skeleton } from "../common/Skeleton";
import { AppointOfficerSheet } from "./AppointOfficerSheet";
import { EndOfficerSeatModal, type OfficerSeat } from "./EndOfficerSeatModal";
import { getMemberName } from "./memberName";

/** Longest title a position may have. Matches the API. */
const TITLE_MAX_LENGTH = 120;
/** Longest handover note. Matches the API. */
const NOTES_MAX_LENGTH = 5000;

/** Props for {@link OfficerPositionsPanel}. */
export interface OfficerPositionsPanelProps {
  /** The club whose positions are shown. */
  organization: Organization;
  /** Whether the viewer is campus staff. Staff manage positions; officers only read them. */
  isStaff: boolean;
  /** Whether the viewer may appoint officers and end seats here. */
  canAppoint: boolean;
  /** The club's active officers, to list those who hold no position. */
  officers: PublicMember[];
  /** A member picked for a seat elsewhere on the page, which opens the appoint sheet. */
  nominee: PublicMember | null;
  /** Called when the sheet that `nominee` opened closes. */
  onNomineeDone: () => void;
}

/**
 * Lists a club's officer positions with their holders and handover notes, and the controls each
 * viewer has.
 *
 * @param props - The club, its officers, and what the viewer may do.
 * @returns The officer positions section, rendered in the Members tab.
 */
export const OfficerPositionsPanel: React.FC<OfficerPositionsPanelProps> = ({
  organization,
  isStaff,
  canAppoint,
  officers,
  nominee,
  onNomineeDone,
}) => {
  const orgId = organization.id;
  const { data: positions, isLoading, isError } = useOfficerPositions(orgId);
  const createMutation = useCreateOfficerPosition(orgId);
  const updateMutation = useUpdateOfficerPosition(orgId);
  const deleteMutation = useDeleteOfficerPosition(orgId);

  const [newTitle, setNewTitle] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [titleDraft, setTitleDraft] = useState("");
  const [renameError, setRenameError] = useState<string | null>(null);
  const [notesDrafts, setNotesDrafts] = useState<Record<string, string>>({});
  const [notesSavedId, setNotesSavedId] = useState<string | null>(null);
  const [notesError, setNotesError] = useState<{ id: string; message: string } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [vacancy, setVacancy] = useState<OfficerPosition | null>(null);
  const [endingSeat, setEndingSeat] = useState<OfficerSeat | null>(null);
  const [seatNotice, setSeatNotice] = useState<{ text: string } | null>(null);
  const seatNoticeRef = useRef<HTMLDivElement>(null);

  // The button that opened the dialog goes away with the change, so focus moves to the result.
  useEffect(() => {
    if (seatNotice) seatNoticeRef.current?.focus();
  }, [seatNotice]);

  const seatedIds = new Set(
    positions?.flatMap((position) => position.holders.map((holder) => holder.membership_id)),
  );
  const officersWithoutPosition = officers.filter((officer) => !seatedIds.has(officer.id));

  const submitNewPosition = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const title = newTitle.trim();
    if (!title) return;
    setCreateError(null);
    createMutation.mutate(
      { title, sort: 0, is_primary_contact: false, handover_notes: "" },
      {
        onSuccess: () => setNewTitle(""),
        onError: (error) =>
          setCreateError(requestErrorMessage(error, "The position was not added. Try again.")),
      },
    );
  };

  const startRename = (position: OfficerPosition) => {
    setRenameError(null);
    setTitleDraft(position.title);
    setEditingId(position.id);
  };

  const saveRename = (position: OfficerPosition) => {
    const title = titleDraft.trim();
    if (!title) {
      setRenameError("Enter a title for the position.");
      return;
    }
    setRenameError(null);
    updateMutation.mutate(
      { id: position.id, title },
      {
        onSuccess: () => setEditingId(null),
        onError: (error) =>
          setRenameError(requestErrorMessage(error, "The title was not saved. Try again.")),
      },
    );
  };

  const togglePrimary = (position: OfficerPosition) => {
    setActionError(null);
    updateMutation.mutate(
      { id: position.id, is_primary_contact: !position.is_primary_contact },
      {
        onError: (error) =>
          setActionError(requestErrorMessage(error, "The primary contact was not changed.")),
      },
    );
  };

  const saveNotes = (position: OfficerPosition) => {
    const notes = notesDrafts[position.id] ?? position.handover_notes;
    setNotesError(null);
    setNotesSavedId(null);
    updateMutation.mutate(
      { id: position.id, handover_notes: notes },
      {
        onSuccess: () => {
          setNotesDrafts((drafts) => {
            const next = { ...drafts };
            delete next[position.id];
            return next;
          });
          setNotesSavedId(position.id);
        },
        onError: (error) =>
          setNotesError({
            id: position.id,
            message: requestErrorMessage(error, "The notes were not saved. Try again."),
          }),
      },
    );
  };

  const confirmDelete = (position: OfficerPosition) => {
    setActionError(null);
    deleteMutation.mutate(position.id, {
      onSuccess: () => setConfirmDeleteId(null),
      onError: (error) => {
        setConfirmDeleteId(null);
        setActionError(requestErrorMessage(error, "The position was not deleted. Try again."));
      },
    });
  };

  const introCopy = isStaff
    ? "Positions are the seats officers hold, such as President. Each one keeps handover notes for whoever takes the seat next."
    : "Positions are the seats officers hold. Your own seat has a box for handover notes.";

  return (
    <section aria-labelledby="officer-positions-heading" data-density="compact">
      <h2 id="officer-positions-heading" className="text-heading text-text">
        Officer positions
      </h2>
      <p className="mt-1 max-w-prose text-small text-muted">{introCopy}</p>

      {organization.needs_primary_contact && (
        <Alert className="mt-3">
          Only staff can appoint officers until the primary contact seat is filled.
        </Alert>
      )}

      {seatNotice && (
        <div ref={seatNoticeRef} tabIndex={-1} className="mt-3 rounded-card">
          <Alert variant="success">{seatNotice.text}</Alert>
        </div>
      )}

      {actionError && (
        <Alert variant="danger" className="mt-3">
          {actionError}
        </Alert>
      )}

      {isLoading ? (
        <div role="status" aria-busy="true" className="mt-3 space-y-2">
          <span className="sr-only">Loading officer positions</span>
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-full" />
        </div>
      ) : isError ? (
        <Alert variant="danger" className="mt-3">
          Positions did not load. Refresh the page to try again.
        </Alert>
      ) : (
        <>
          {positions && positions.length > 0 ? (
            <ul className="mt-2 border-t border-border">
              {positions.map((position) => {
                const canEditNotes = canEditHandoverNotes(position, { isStaff });
                const notesDraft = notesDrafts[position.id] ?? position.handover_notes;
                const isSavingNotes =
                  updateMutation.isPending &&
                  updateMutation.variables?.id === position.id &&
                  "handover_notes" in (updateMutation.variables ?? {});
                const isEditing = editingId === position.id;
                const confirming = confirmDeleteId === position.id;
                return (
                  <li key={position.id} className="border-b border-border py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-subheading text-text">{position.title}</h3>
                      {position.is_primary_contact && <Badge>Primary contact</Badge>}
                      {position.held_by_me && <Badge>Your seat</Badge>}
                    </div>

                    {position.holders.length > 0 ? (
                      position.holders.map((holder) => (
                        <SeatLine
                          key={holder.membership_id}
                          text={`Held by ${holder.display_name || "a member with no name"}${untilDay(holder.ends_on)}`}
                        >
                          {canAppoint && position.can_appoint && (
                            <EndSeatButton
                              seat={{
                                membershipId: holder.membership_id,
                                name: holder.display_name,
                                title: position.title,
                              }}
                              onEnd={setEndingSeat}
                            />
                          )}
                        </SeatLine>
                      ))
                    ) : (
                      <SeatLine text="Vacant">
                        {canAppoint && position.can_appoint && (
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => setVacancy(position)}
                            aria-label={`Appoint to ${position.title}`}
                          >
                            Appoint
                          </Button>
                        )}
                      </SeatLine>
                    )}

                    {isStaff && !isEditing && !confirming && (
                      <div className="mt-2 flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          variant="tertiary"
                          onClick={() => startRename(position)}
                          aria-label={`Rename ${position.title}`}
                        >
                          Rename
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          isLoading={
                            updateMutation.isPending &&
                            updateMutation.variables?.id === position.id &&
                            "is_primary_contact" in (updateMutation.variables ?? {})
                          }
                          onClick={() => togglePrimary(position)}
                        >
                          {position.is_primary_contact
                            ? "Clear primary contact"
                            : "Set as primary contact"}
                        </Button>
                        <Button
                          size="sm"
                          variant="tertiary"
                          onClick={() => setConfirmDeleteId(position.id)}
                          aria-label={`Delete ${position.title}`}
                        >
                          <Trash2 className="size-4" aria-hidden="true" />
                          <span>Delete</span>
                        </Button>
                      </div>
                    )}

                    {isStaff && isEditing && (
                      <form
                        className="mt-2 flex flex-wrap items-end gap-2"
                        onSubmit={(event) => {
                          event.preventDefault();
                          saveRename(position);
                        }}
                      >
                        <FormField
                          id={`rename-${position.id}`}
                          label="Position title"
                          error={renameError ?? undefined}
                          className="min-w-0 flex-1"
                        >
                          {(a11y) => (
                            <Input
                              {...a11y}
                              value={titleDraft}
                              maxLength={TITLE_MAX_LENGTH}
                              onChange={(event) => setTitleDraft(event.target.value)}
                            />
                          )}
                        </FormField>
                        <Button
                          type="submit"
                          size="sm"
                          variant="primary"
                          isLoading={
                            updateMutation.isPending &&
                            updateMutation.variables?.id === position.id &&
                            "title" in (updateMutation.variables ?? {})
                          }
                        >
                          Save title
                        </Button>
                        <Button size="sm" variant="tertiary" onClick={() => setEditingId(null)}>
                          Cancel
                        </Button>
                      </form>
                    )}

                    {isStaff && confirming && (
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <span className="text-small text-text">
                          Delete {position.title}? Officers cannot be seated in it afterwards.
                        </span>
                        <Button
                          size="sm"
                          variant="danger"
                          isLoading={
                            deleteMutation.isPending && deleteMutation.variables === position.id
                          }
                          onClick={() => confirmDelete(position)}
                        >
                          Delete position
                        </Button>
                        <Button
                          size="sm"
                          variant="tertiary"
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          Keep it
                        </Button>
                      </div>
                    )}

                    {canEditNotes ? (
                      <form
                        className="mt-3"
                        onSubmit={(event) => {
                          event.preventDefault();
                          saveNotes(position);
                        }}
                      >
                        <FormField
                          id={`notes-${position.id}`}
                          label="Handover notes"
                          hint="Plain text. What the next officer in this seat needs to know."
                        >
                          {(a11y) => (
                            <textarea
                              {...a11y}
                              value={notesDraft}
                              maxLength={NOTES_MAX_LENGTH}
                              rows={4}
                              className={controlClassName}
                              onChange={(event) =>
                                setNotesDrafts((drafts) => ({
                                  ...drafts,
                                  [position.id]: event.target.value,
                                }))
                              }
                            />
                          )}
                        </FormField>
                        <div className="mt-2 flex flex-wrap items-center gap-3">
                          <Button
                            type="submit"
                            size="sm"
                            variant="secondary"
                            isLoading={isSavingNotes}
                          >
                            Save notes
                          </Button>
                          {notesSavedId === position.id && !isSavingNotes && (
                            <span role="status" className="text-small text-muted">
                              Saved
                            </span>
                          )}
                          {notesError?.id === position.id && (
                            <span role="alert" className="text-small text-danger-text">
                              {notesError.message}
                            </span>
                          )}
                        </div>
                      </form>
                    ) : (
                      <div className="mt-2">
                        <h4 className="text-small font-semibold text-text">Handover notes</h4>
                        {position.handover_notes ? (
                          <p className="mt-1 whitespace-pre-line text-body text-text">
                            {position.handover_notes}
                          </p>
                        ) : (
                          <p className="mt-1 text-body text-muted">No handover notes yet.</p>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <EmptyState
              variant="inline"
              title="No positions yet."
              description={
                isStaff
                  ? "Add the seats officers hold, such as President or Treasurer."
                  : "Campus staff add positions here."
              }
            />
          )}

          {canAppoint && officersWithoutPosition.length > 0 && (
            <div className="mt-4">
              <h3 id="officers-without-position-heading" className="text-subheading text-text">
                Officers without a position
              </h3>
              <ul
                aria-labelledby="officers-without-position-heading"
                className="mt-1 border-t border-border"
              >
                {officersWithoutPosition.map((officer) => {
                  const name = getMemberName(officer);
                  const title = officer.officer_title ?? "";
                  const hasName = Boolean(officer.user?.display_name || officer.user?.email);
                  return (
                    <li key={officer.id} className="border-b border-border py-1">
                      <SeatLine
                        text={`${[name, title].filter(Boolean).join(", ")}${untilDay(officer.term_ends_on)}`}
                      >
                        <EndSeatButton
                          seat={{ membershipId: officer.id, name: hasName ? name : "", title }}
                          onEnd={setEndingSeat}
                        />
                      </SeatLine>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          {isStaff && (
            <form className="mt-4 flex flex-wrap items-end gap-2" onSubmit={submitNewPosition}>
              <FormField
                id="new-position-title"
                label="Position title"
                hint="For example, Treasurer. Each title is used once in the club."
                error={createError ?? undefined}
                className="min-w-0 flex-1"
              >
                {(a11y) => (
                  <Input
                    {...a11y}
                    value={newTitle}
                    maxLength={TITLE_MAX_LENGTH}
                    placeholder="Position title"
                    onChange={(event) => setNewTitle(event.target.value)}
                  />
                )}
              </FormField>
              <Button
                type="submit"
                variant="primary"
                size="sm"
                isLoading={createMutation.isPending}
                disabled={!newTitle.trim()}
              >
                Add position
              </Button>
            </form>
          )}
        </>
      )}

      {canAppoint && (
        <>
          <AppointOfficerSheet
            organization={organization}
            target={vacancy ? { position: vacancy } : nominee ? { member: nominee } : null}
            onClose={() => {
              setVacancy(null);
              onNomineeDone();
            }}
            onAppointed={(text) => setSeatNotice({ text })}
          />
          <EndOfficerSeatModal
            orgId={orgId}
            seat={endingSeat}
            onClose={() => setEndingSeat(null)}
            onEnded={(text) => setSeatNotice({ text })}
          />
        </>
      )}
    </section>
  );
};

/**
 * Says until when a seat runs, to follow the officer's name.
 *
 * @param day - The seat's last day as YYYY-MM-DD, or null or undefined for a seat with no end.
 * @returns For example " until 31 May 2027", or an empty string.
 */
function untilDay(day: string | null | undefined): string {
  return day ? ` until ${formatDay(day)}` : "";
}

/**
 * One line about a seat, with its control at the end of the line.
 *
 * @param props - The text, and the control if the viewer has one.
 * @returns The line.
 */
const SeatLine: React.FC<{ text: string; children?: React.ReactNode }> = ({ text, children }) => (
  <div className="mt-1 flex items-center justify-between gap-3">
    <p className="min-w-0 break-words text-body text-text">{text}</p>
    {children && <div className="shrink-0">{children}</div>}
  </div>
);

/**
 * Button that asks to end a seat. Its accessible name says whose seat, since a club has several.
 *
 * @param props - The seat, and the handler that opens the confirmation.
 * @returns The button.
 */
const EndSeatButton: React.FC<{ seat: OfficerSeat; onEnd: (seat: OfficerSeat) => void }> = ({
  seat,
  onEnd,
}) => (
  <Button
    size="sm"
    variant="tertiary"
    onClick={() => onEnd(seat)}
    aria-label={`End seat of ${seat.name || "a member with no name"}${seat.title ? `, ${seat.title}` : ""}`}
  >
    End seat
  </Button>
);
