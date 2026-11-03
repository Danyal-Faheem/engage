import {
  AlertCircle,
  Ban,
  Check,
  CheckCircle2,
  Copy,
  Download,
  KeyRound,
  RotateCcw,
  ShieldCheck,
  Users,
  X,
} from "lucide-react";
import type React from "react";
import { useState } from "react";
import {
  useEventAttendances,
  useEventRegistrations,
  useManagerCheckIn,
  useUpdateAttendance,
} from "../../hooks/useEvents";
import { fetchAttendanceCsv } from "../../lib/api";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { saveBlob } from "../../lib/download";
import type { Attendance, CampusEvent, Registration } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";

export interface OfficerRosterModalProps {
  event: CampusEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Officer tools modal for managing event registrations, viewing live attendee check-ins,
 * manually checking in attendees, voiding/restoring attendance, and displaying the self-check-in PIN.
 */
export const OfficerRosterModal: React.FC<OfficerRosterModalProps> = ({
  event,
  isOpen,
  onClose,
}) => {
  const [copied, setCopied] = useState(false);
  const [actionInProgressId, setActionInProgressId] = useState<string | null>(null);
  const [isDownloadingCsv, setIsDownloadingCsv] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const { data: attendees, isLoading: isLoadingAttendees } = useEventRegistrations(
    event?.id ?? null,
  );
  const { data: attendances, isLoading: isLoadingAttendances } = useEventAttendances(
    event?.id ?? null,
  );

  const managerCheckInMutation = useManagerCheckIn();
  const updateAttendanceMutation = useUpdateAttendance();

  if (!event) return null;

  const handleCopyPin = () => {
    if (event.checkin_pin) {
      navigator.clipboard
        .writeText(event.checkin_pin)
        .then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        })
        .catch(() => {});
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

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Officer Attendance Management"
      subtitle={`Live Roster: ${event.title}`}
      maxWidth="lg"
    >
      <div className="space-y-6">
        {/* Check-In PIN Card */}
        <div className="rounded-card bg-warning-bg border border-warning/30 p-5 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <KeyRound className="w-4 h-4 text-warning-text" />
              <h4 className="text-xs font-bold text-warning-text">Self-Check-In PIN</h4>
            </div>
            <p className="text-xs text-muted max-w-sm">
              Display this {CHECKIN_PIN_LENGTH}-digit code on the projector or whiteboard so
              attendees can self check-in.
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="px-4 py-2 rounded-xl bg-surface-raised border border-warning/30 shadow-xs font-mono font-extrabold text-2xl tracking-widest text-text">
              {event.checkin_pin || "----"}
            </div>
            {event.checkin_pin && (
              <Button
                variant="outline"
                size="sm"
                onClick={handleCopyPin}
                className="gap-1.5 text-xs bg-surface-raised border-warning/30"
              >
                {copied ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-success-text" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5" />
                    <span>Copy</span>
                  </>
                )}
                <span className="sr-only"> self-check-in PIN</span>
              </Button>
            )}
          </div>
        </div>

        {/* Attendee Roster List */}
        <div>
          <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
            <h4 className="text-xs font-semibold text-text flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" />
              <span>
                Registered Attendees ({attendees?.length ?? event.active_registrations_count})
              </span>
            </h4>
            <div className="flex items-center gap-2 flex-wrap">
              <Button
                variant="outline"
                size="sm"
                isLoading={isDownloadingCsv}
                onClick={handleDownloadCsv}
                className="text-xs h-7 gap-1.5 bg-surface-raised border-border text-text hover:bg-surface-subtle"
              >
                <Download className="w-3.5 h-3.5 text-muted" />
                <span>Download attendance (CSV)</span>
              </Button>
              <Badge variant="success" size="sm">
                <ShieldCheck className="w-3 h-3" />
                <span>Live Attendance Active</span>
              </Badge>
            </div>
          </div>

          {downloadError && (
            <div
              role="alert"
              className="p-3 mb-3 rounded-xl bg-danger-bg border border-danger/30 text-xs text-danger-text flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-2 min-w-0">
                <AlertCircle className="w-4 h-4 text-danger-text flex-shrink-0" />
                <span>{downloadError}</span>
              </div>
              <button
                type="button"
                onClick={() => setDownloadError(null)}
                className="text-danger-text hover:text-danger-text p-1 rounded transition-colors"
                aria-label="Dismiss download error"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {isLoading ? (
            <div className="space-y-2">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : attendees && attendees.length > 0 ? (
            <div className="divide-y divide-border rounded-xl border border-border bg-surface-subtle overflow-hidden">
              {attendees.map((attendee) => {
                const attendance =
                  attendanceMap.get(attendee.id) ?? attendanceMap.get(attendee.user.id);
                const isCheckedIn = Boolean(attendance && !attendance.is_voided);
                const isVoided = Boolean(attendance?.is_voided);
                const isPending =
                  (managerCheckInMutation.isPending || updateAttendanceMutation.isPending) &&
                  actionInProgressId === attendee.id;
                const attendeeName = attendee.user.display_name || "Campus Attendee";

                return (
                  <div
                    key={attendee.id}
                    className="p-3.5 flex items-center justify-between gap-3 flex-wrap hover:bg-surface-subtle transition-colors"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-8 h-8 rounded-full bg-border text-text flex items-center justify-center font-bold text-xs flex-shrink-0">
                        {attendeeName.charAt(0).toUpperCase()}
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <p className="text-xs font-semibold text-text truncate">{attendeeName}</p>
                          {attendee.user.is_staff && (
                            <Badge variant="admin" size="sm">
                              Staff
                            </Badge>
                          )}
                        </div>
                        <p className="text-[11px] text-muted font-normal">
                          Registered {new Date(attendee.registered_at).toLocaleDateString()}
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center gap-2 flex-wrap">
                      {/* Attendance status indicators & actions */}
                      {!attendance && (
                        <Button
                          size="sm"
                          variant="outline"
                          isLoading={isPending}
                          onClick={() => handleManualCheckIn(attendee)}
                          className="text-xs h-7 gap-1 border-success/30 text-success-text hover:bg-success-bg bg-surface-raised"
                        >
                          <CheckCircle2 className="w-3 h-3" />
                          <span>Check In</span>
                          <span className="sr-only"> {attendeeName}</span>
                        </Button>
                      )}

                      {isCheckedIn && attendance && (
                        <div className="flex items-center gap-1.5">
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-success-text bg-success-bg px-2 py-0.5 rounded-full border border-success/30">
                            <Check className="w-3 h-3 text-success-text" />
                            <span>Checked In</span>
                          </span>
                          <Button
                            size="sm"
                            variant="ghost"
                            isLoading={isPending}
                            onClick={() => handleUpdateAttendance(attendee, attendance.id, "void")}
                            className="text-[11px] h-7 px-2 text-muted hover:text-danger-text hover:bg-danger-bg rounded"
                            aria-label={`Void attendance for ${attendeeName}`}
                          >
                            <Ban className="w-3 h-3 mr-0.5" />
                            <span>Void</span>
                          </Button>
                        </div>
                      )}

                      {isVoided && attendance && (
                        <div className="flex items-center gap-1.5">
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-muted bg-surface-subtle px-2 py-0.5 rounded-full border border-border">
                            <span>Voided</span>
                          </span>
                          <Button
                            size="sm"
                            variant="outline"
                            isLoading={isPending}
                            onClick={() =>
                              handleUpdateAttendance(attendee, attendance.id, "restore")
                            }
                            className="text-[11px] h-7 px-2 text-success-text border-success/30 hover:bg-success-bg rounded bg-surface-raised"
                            aria-label={`Restore attendance for ${attendeeName}`}
                          >
                            <RotateCcw className="w-3 h-3 mr-0.5" />
                            <span>Restore</span>
                          </Button>
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="text-xs text-muted text-center py-6">
              No registered attendees yet for this event.
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
};
