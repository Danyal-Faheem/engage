import { Ban, Check, CheckCircle2, Copy, Download, RotateCcw } from "lucide-react";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  useEventAttendances,
  useEventRegistrations,
  useManagerCheckIn,
  useUpdateAttendance,
} from "../../hooks/useEvents";
import { fetchAttendanceCsv } from "../../lib/api";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { copyToClipboard } from "../../lib/clipboard";
import { saveBlob } from "../../lib/download";
import type { Attendance, CampusEvent, Registration } from "../../types";
import { Alert } from "../common/Alert";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";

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
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const [actionInProgressId, setActionInProgressId] = useState<string | null>(null);
  const [isDownloadingCsv, setIsDownloadingCsv] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const isMountedRef = useRef(true);
  const copyTimerRef = useRef<number | null>(null);
  const eventId = event?.id ?? null;
  const prevEventIdRef = useRef<string | null>(eventId);

  const clearCopyTimer = useCallback(() => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      clearCopyTimer();
    };
  }, [clearCopyTimer]);

  useEffect(() => {
    if (!isOpen || prevEventIdRef.current !== eventId) {
      prevEventIdRef.current = eventId;
      clearCopyTimer();
      setCopied(false);
      setCopyFailed(false);
    }
  }, [isOpen, eventId, clearCopyTimer]);

  const { data: attendees, isLoading: isLoadingAttendees } = useEventRegistrations(
    event?.id ?? null,
  );
  const { data: attendances, isLoading: isLoadingAttendances } = useEventAttendances(
    event?.id ?? null,
  );

  const managerCheckInMutation = useManagerCheckIn();
  const updateAttendanceMutation = useUpdateAttendance();

  if (!event) return null;

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    clearCopyTimer();
    setCopyFailed(false);
    const ok = await copyToClipboard(event.checkin_pin);
    if (!isMountedRef.current) return;
    clearCopyTimer();
    if (ok) {
      setCopied(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 2000);
    } else {
      setCopied(false);
      setCopyFailed(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopyFailed(false);
      }, 4000);
    }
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

  const rows: RosterRow[] = (attendees ?? []).map((attendee) => ({
    attendee,
    attendance: attendanceMap.get(attendee.id) ?? attendanceMap.get(attendee.user.id),
    name: attendee.user.display_name || "Campus attendee",
  }));

  const columns: DataTableColumn<RosterRow>[] = [
    {
      key: "name",
      header: "Attendee",
      rowHeader: true,
      sortValue: (row) => row.name,
      cell: (row) => (
        <span className="inline-flex flex-wrap items-center gap-2">
          {row.name}
          {row.attendee.user.is_staff && (
            <Badge variant="admin" size="sm">
              Staff
            </Badge>
          )}
        </span>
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
          <StatusBadge status="checked_in" />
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
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-subheading text-text">
              Registered ({attendees?.length ?? event.active_registrations_count})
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
      </div>
    </Modal>
  );
};
