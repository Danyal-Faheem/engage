import { Ban, Check, CheckCircle2, Copy, Download, RotateCcw, UserMinus } from "lucide-react";
import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import {
  useEventAttendances,
  useEventRegistrations,
  useManagerCheckIn,
  useRemoveRegistration,
  useUpdateAttendance,
} from "../../hooks/useEvents";
import { fetchAttendanceCsv, requestErrorMessage } from "../../lib/api";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { saveBlob } from "../../lib/download";
import { formatAnswerValue } from "../../lib/eventQuestions";
import { offerDeadlineText, ordinal } from "../../lib/waitlist";
import type { Attendance, CampusEvent, Registration, RegistrationAnswer } from "../../types";
import { Alert } from "../common/Alert";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";
import { attendanceStatusKind, StatusBadge } from "../common/StatusBadge";
import { Tabs, tabPanelProps } from "../common/Tabs";

/** Props for {@link RosterAnswers}. */
interface RosterAnswersProps {
  /** The answers the attendee gave, in question order. */
  answers: RegistrationAnswer[];
  /** The attendee's name, for the button's accessible name. */
  name: string;
}

/**
 * A compact disclosure under an attendee's name that lists their answers to the event's questions.
 * It is the only place answers are shown, and only to officers. The panel stays in the page when
 * closed, so the button's `aria-controls` always points at it.
 *
 * @param props - The answers and the attendee's name.
 * @returns The disclosure button and its panel.
 */
const RosterAnswers: React.FC<RosterAnswersProps> = ({ answers, name }) => {
  const [isOpen, setIsOpen] = useState(false);
  const panelId = useId();
  return (
    <div className="mt-1">
      <Button
        size="sm"
        variant="tertiary"
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={() => setIsOpen((open) => !open)}
      >
        Answers
        <span className="sr-only"> from {name}</span>
      </Button>
      <dl id={panelId} hidden={!isOpen} className="mt-1 space-y-1 text-small">
        {answers.map((answer) => (
          <div key={answer.question} className="flex flex-wrap gap-x-2">
            <dt className="text-muted">{answer.label}</dt>
            <dd className="min-w-0 break-words text-text">
              {formatAnswerValue(answer.kind, answer.value)}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
};

export interface OfficerRosterModalProps {
  event: CampusEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/** One roster line: a registration joined with its attendance record, if any. */
interface RosterRow {
  attendee: Registration;
  attendance: Attendance | undefined;
  name: string;
}

/** The roster's two tabs: people with a seat, and the waitlist in queue order. */
type RosterTab = "registered" | "waitlist";

/**
 * Officer roster dialog: the check-in code, a CSV download, and a compact sortable table of
 * registered attendees with manual check-in, void and restore actions.
 *
 * @param props - The event, open state and close handler.
 * @returns The dialog, or null without an event.
 */
export const OfficerRosterModal: React.FC<OfficerRosterModalProps> = ({
  event,
  isOpen,
  onClose,
}) => {
  const { copied, copyFailed, copy, reset: resetCopyFeedback } = useCopyFeedback();
  const [actionInProgressId, setActionInProgressId] = useState<string | null>(null);
  const [isDownloadingCsv, setIsDownloadingCsv] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [rosterTab, setRosterTab] = useState<RosterTab>("registered");
  const [waitlistActionId, setWaitlistActionId] = useState<string | null>(null);
  const [waitlistError, setWaitlistError] = useState<string | null>(null);
  const eventId = event?.id ?? null;
  const prevEventIdRef = useRef<string | null>(eventId);

  useEffect(() => {
    if (!isOpen || prevEventIdRef.current !== eventId) {
      prevEventIdRef.current = eventId;
      resetCopyFeedback();
    }
  }, [isOpen, eventId, resetCopyFeedback]);

  const { data: attendees, isLoading: isLoadingAttendees } = useEventRegistrations(
    event?.id ?? null,
  );
  const { data: attendances, isLoading: isLoadingAttendances } = useEventAttendances(
    event?.id ?? null,
  );
  // The waitlist is only fetched while the roster is open; the registrations above are not.
  const { data: waitlisted, isLoading: isLoadingQueue } = useEventRegistrations(
    isOpen ? (event?.id ?? null) : null,
    "waitlisted",
  );
  const { data: offered, isLoading: isLoadingOffers } = useEventRegistrations(
    isOpen ? (event?.id ?? null) : null,
    "offered",
  );
  const isLoadingWaitlist = isLoadingQueue || isLoadingOffers;

  const managerCheckInMutation = useManagerCheckIn();
  const removeRegistrationMutation = useRemoveRegistration();
  const updateAttendanceMutation = useUpdateAttendance();

  if (!event) return null;

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    await copy(event.checkin_pin);
  };

  // Downloads only after the file is fetched, so a refused or failed request keeps the dialog open
  // and shows why.
  const handleDownloadCsv = async () => {
    setIsDownloadingCsv(true);
    setDownloadError(null);
    try {
      const { blob, filename } = await fetchAttendanceCsv(event.id);
      saveBlob(blob, filename);
    } catch (error) {
      setDownloadError(
        error instanceof Error ? error.message : "Attendance download failed. Try again.",
      );
    } finally {
      setIsDownloadingCsv(false);
    }
  };

  // Build lookup index from registration ID and user ID to Attendance record
  const attendanceMap = new Map<string, Attendance>();
  for (const att of attendances ?? []) {
    if (att.registration?.id) {
      attendanceMap.set(att.registration.id, att);
    }
    if (att.registration?.user?.id) {
      attendanceMap.set(att.registration.user.id, att);
    }
  }

  const handleManualCheckIn = (attendee: Registration) => {
    setActionInProgressId(attendee.id);
    managerCheckInMutation.mutate(
      {
        eventId: event.id,
        userId: attendee.user.id,
        registrationId: attendee.id,
      },
      {
        onSettled: () => setActionInProgressId(null),
      },
    );
  };

  const handleWaitlistCheckIn = (attendee: Registration) => {
    setWaitlistError(null);
    setWaitlistActionId(attendee.id);
    managerCheckInMutation.mutate(
      {
        eventId: event.id,
        userId: attendee.user.id,
        registrationId: attendee.id,
      },
      {
        onError: (error) => setWaitlistError(requestErrorMessage(error)),
        onSettled: () => setWaitlistActionId(null),
      },
    );
  };

  const handleRemoveFromWaitlist = (attendee: Registration) => {
    setWaitlistError(null);
    setWaitlistActionId(attendee.id);
    removeRegistrationMutation.mutate(
      { eventId: event.id, registrationId: attendee.id },
      {
        onError: (error) => setWaitlistError(requestErrorMessage(error)),
        onSettled: () => setWaitlistActionId(null),
      },
    );
  };

  const handleUpdateAttendance = (
    attendee: Registration,
    attendanceId: string,
    action: "void" | "restore",
  ) => {
    setActionInProgressId(attendee.id);
    updateAttendanceMutation.mutate(
      {
        eventId: event.id,
        attendanceId,
        registrationId: attendee.id,
        userId: attendee.user.id,
        action,
      },
      {
        onSettled: () => setActionInProgressId(null),
      },
    );
  };

  const isLoading = isLoadingAttendees || isLoadingAttendances;

  // The API returns every registration when no status is given. People waiting for a seat or
  // holding an open offer are listed on the Waitlist tab instead, so they are not counted here.
  const registeredAttendees = (attendees ?? []).filter(
    (attendee) => attendee.status !== "waitlisted" && attendee.status !== "offered",
  );
  // The queue in order, then anyone holding an offer until it lapses.
  const waitlistRows = [...(waitlisted ?? []), ...(offered ?? [])];
  const rows: RosterRow[] = registeredAttendees.map((attendee) => ({
    attendee,
    attendance: attendanceMap.get(attendee.id) ?? attendanceMap.get(attendee.user.id),
    name: attendee.user.display_name || "Campus attendee",
  }));

  const waitlistColumns: DataTableColumn<Registration>[] = [
    {
      key: "place",
      header: "Place or offer",
      cell: (row) => {
        if (row.status === "offered") {
          return (
            <span className="tabular-nums">
              {row.offer_expires_at
                ? `Offer until ${offerDeadlineText(row.offer_expires_at, event.timezone)}`
                : "Offered"}
            </span>
          );
        }
        return (
          <span className="tabular-nums">
            {row.waitlist_position === null ? "-" : ordinal(row.waitlist_position)}
          </span>
        );
      },
    },
    {
      key: "name",
      header: "Attendee",
      rowHeader: true,
      cell: (row) => {
        const name = row.user.display_name || "Campus attendee";
        return (
          <div className="min-w-0">
            <span>{name}</span>
            {row.answers && row.answers.length > 0 && (
              <RosterAnswers answers={row.answers} name={name} />
            )}
          </div>
        );
      },
    },
    {
      key: "joined",
      header: "Joined",
      cell: (row) =>
        row.waitlisted_at
          ? new Date(row.waitlisted_at).toLocaleString(undefined, {
              dateStyle: "medium",
              timeStyle: "short",
            })
          : "-",
    },
    {
      key: "actions",
      header: "Actions",
      isAction: true,
      cell: (row) => {
        const name = row.user.display_name || "Campus attendee";
        return (
          <div className="flex justify-end gap-2">
            <Button
              size="sm"
              variant="outline"
              isLoading={managerCheckInMutation.isPending && waitlistActionId === row.id}
              onClick={() => handleWaitlistCheckIn(row)}
              aria-label={`Check in ${name}`}
            >
              <CheckCircle2 className="size-4" aria-hidden="true" />
              Check in
            </Button>
            <Button
              size="sm"
              variant="ghost"
              isLoading={removeRegistrationMutation.isPending && waitlistActionId === row.id}
              onClick={() => handleRemoveFromWaitlist(row)}
              aria-label={`Remove ${name} from the waitlist`}
            >
              <UserMinus className="size-4" aria-hidden="true" />
              Remove
            </Button>
          </div>
        );
      },
    },
  ];

  const columns: DataTableColumn<RosterRow>[] = [
    {
      key: "name",
      header: "Attendee",
      rowHeader: true,
      sortValue: (row) => row.name,
      cell: (row) => (
        <div className="min-w-0">
          <span className="inline-flex flex-wrap items-center gap-2">
            {row.name}
            {row.attendee.user.is_staff && (
              <Badge variant="admin" size="sm">
                Staff
              </Badge>
            )}
          </span>
          {row.attendee.answers && row.attendee.answers.length > 0 && (
            <RosterAnswers answers={row.attendee.answers} name={row.name} />
          )}
        </div>
      ),
    },
    {
      key: "registered",
      header: "Registered",
      sortValue: (row) => new Date(row.attendee.registered_at).getTime(),
      cell: (row) => new Date(row.attendee.registered_at).toLocaleDateString(),
    },
    {
      key: "status",
      header: "Attendance",
      sortValue: (row) => (row.attendance ? (row.attendance.is_voided ? 1 : 2) : 0),
      cell: ({ attendance }) =>
        !attendance ? (
          <span className="text-muted">Not checked in</span>
        ) : attendance.is_voided ? (
          <span className="inline-flex items-center gap-1 text-muted">
            <Ban className="size-4" aria-hidden="true" />
            Voided
          </span>
        ) : (
          <StatusBadge status={attendanceStatusKind(attendance.source)} />
        ),
    },
    {
      key: "actions",
      header: "Actions",
      isAction: true,
      cell: ({ attendee, attendance, name }) => {
        const isPending =
          (managerCheckInMutation.isPending || updateAttendanceMutation.isPending) &&
          actionInProgressId === attendee.id;
        if (!attendance) {
          return (
            <Button
              size="sm"
              variant="outline"
              isLoading={isPending}
              onClick={() => handleManualCheckIn(attendee)}
              aria-label={`Check in ${name}`}
            >
              <CheckCircle2 className="size-4" aria-hidden="true" />
              Check in
            </Button>
          );
        }
        if (attendance.is_voided) {
          return (
            <Button
              size="sm"
              variant="outline"
              isLoading={isPending}
              onClick={() => handleUpdateAttendance(attendee, attendance.id, "restore")}
              aria-label={`Restore attendance for ${name}`}
            >
              <RotateCcw className="size-4" aria-hidden="true" />
              Restore
            </Button>
          );
        }
        return (
          <Button
            size="sm"
            variant="tertiary"
            isLoading={isPending}
            onClick={() => handleUpdateAttendance(attendee, attendance.id, "void")}
            aria-label={`Void attendance for ${name}`}
          >
            <Ban className="size-4" aria-hidden="true" />
            Void
          </Button>
        );
      },
    },
  ];

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Roster and attendance"
      subtitle={event.title}
      maxWidth="2xl"
    >
      <div className="space-y-6">
        <div className="space-y-2">
          <div className="flex flex-col gap-3 rounded-card border border-border bg-surface-subtle p-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h4 className="text-subheading text-text">Check-in code</h4>
              <p className="max-w-sm text-small text-muted">
                Show this {CHECKIN_PIN_LENGTH}-digit code on the projector or whiteboard so
                attendees can check in themselves.
              </p>
            </div>
            <div className="flex items-center gap-3">
              <span className="rounded-control border border-border bg-surface px-3 py-1.5 font-mono text-title font-semibold tabular-nums tracking-widest text-text">
                {event.checkin_pin || "----"}
              </span>
              {event.checkin_pin && (
                <Button variant="outline" size="sm" onClick={() => void handleCopyPin()}>
                  {copied ? (
                    <>
                      <Check className="size-4 text-success-text" aria-hidden="true" />
                      Copied
                    </>
                  ) : (
                    <>
                      <Copy className="size-4" aria-hidden="true" />
                      Copy
                    </>
                  )}
                  <span className="sr-only"> check-in code</span>
                </Button>
              )}
            </div>
          </div>
          {copyFailed && (
            <p role="alert" className="text-small text-danger-text">
              Could not copy to clipboard.
            </p>
          )}
        </div>

        <div className="space-y-3">
          <Tabs
            label="Roster"
            idPrefix="roster"
            tabs={[
              { id: "registered", label: "Registered" },
              {
                id: "waitlist",
                label: `Waitlist (${
                  waitlisted && offered ? waitlisted.length + offered.length : event.waitlist_count
                })`,
              },
            ]}
            value={rosterTab}
            onChange={(id) => setRosterTab(id as RosterTab)}
          />

          {rosterTab === "registered" ? (
            <div {...tabPanelProps("roster", "registered")} className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-subheading text-text">
                  Registered (
                  {attendees ? registeredAttendees.length : event.active_registrations_count})
                </h4>
                <Button
                  variant="outline"
                  size="sm"
                  isLoading={isDownloadingCsv}
                  onClick={handleDownloadCsv}
                >
                  <Download className="size-4" aria-hidden="true" />
                  Download attendance (CSV)
                </Button>
              </div>

              {downloadError && (
                <Alert
                  variant="danger"
                  action={
                    <Button
                      variant="tertiary"
                      size="sm"
                      onClick={() => setDownloadError(null)}
                      aria-label="Dismiss download error"
                    >
                      Dismiss
                    </Button>
                  }
                >
                  {downloadError}
                </Alert>
              )}

              {updateAttendanceMutation.isError && (
                <Alert
                  variant="danger"
                  title="Attendance not changed"
                  action={
                    <Button
                      variant="tertiary"
                      size="sm"
                      onClick={() => updateAttendanceMutation.reset()}
                      aria-label="Dismiss attendance error"
                    >
                      Dismiss
                    </Button>
                  }
                >
                  {requestErrorMessage(updateAttendanceMutation.error)}
                </Alert>
              )}

              {isLoading ? (
                <div className="space-y-2">
                  <Skeleton className="h-11 w-full" />
                  <Skeleton className="h-11 w-full" />
                  <Skeleton className="h-11 w-full" />
                </div>
              ) : (
                <DataTable
                  caption={`Registered attendees for ${event.title}`}
                  hideCaption
                  columns={columns}
                  rows={rows}
                  rowKey={(row) => row.attendee.id}
                  empty="No one has registered for this event yet."
                />
              )}
            </div>
          ) : (
            <div {...tabPanelProps("roster", "waitlist")} className="space-y-3">
              <p className="text-small text-muted">
                People with a place are listed in the order they joined. An offered spot is held
                until its deadline. Check in seats someone when a spot is free.
              </p>
              {waitlistError && (
                <Alert
                  variant="danger"
                  action={
                    <Button
                      variant="tertiary"
                      size="sm"
                      onClick={() => setWaitlistError(null)}
                      aria-label="Dismiss check-in error"
                    >
                      Dismiss
                    </Button>
                  }
                >
                  {waitlistError}
                </Alert>
              )}
              {isLoadingWaitlist ? (
                <div className="space-y-2">
                  <Skeleton className="h-11 w-full" />
                  <Skeleton className="h-11 w-full" />
                </div>
              ) : (
                <DataTable
                  caption={`Waitlist for ${event.title}`}
                  hideCaption
                  columns={waitlistColumns}
                  rows={waitlistRows}
                  rowKey={(row) => row.id}
                  empty="Nobody is on the waitlist."
                />
              )}
            </div>
          )}
        </div>
      </div>
    </Modal>
  );
};
