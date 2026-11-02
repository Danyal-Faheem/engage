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
        <div className="rounded-2xl bg-amber-500/10 dark:bg-amber-500/15 border border-amber-500/30 p-5 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <KeyRound className="w-4 h-4 text-amber-600 dark:text-amber-400" />
              <h4 className="text-xs font-bold text-amber-900 dark:text-amber-200">
                Self-Check-In PIN
              </h4>
            </div>
            <p className="text-xs text-stone-600 dark:text-stone-300 max-w-sm">
              Display this {CHECKIN_PIN_LENGTH}-digit code on the projector or whiteboard so
              attendees can self check-in.
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="px-4 py-2 rounded-xl bg-white dark:bg-stone-900 border border-amber-300 dark:border-amber-700/60 shadow-xs font-mono font-extrabold text-2xl tracking-widest text-stone-900 dark:text-stone-100">
              {event.checkin_pin || "----"}
            </div>
            {event.checkin_pin && (
              <Button
                variant="outline"
                size="sm"
                onClick={handleCopyPin}
                className="gap-1.5 text-xs bg-white dark:bg-stone-900 border-amber-500/40"
              >
                {copied ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-emerald-600" />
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
            <h4 className="text-xs font-semibold text-stone-700 dark:text-stone-300 flex items-center gap-1.5">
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
                className="text-xs h-7 gap-1.5 bg-white dark:bg-stone-900 border-stone-200 dark:border-stone-800 text-stone-700 dark:text-stone-300 hover:bg-stone-50 dark:hover:bg-stone-800"
              >
                <Download className="w-3.5 h-3.5 text-stone-600 dark:text-stone-400" />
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
              className="p-3 mb-3 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-xs text-rose-700 dark:text-rose-300 flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-2 min-w-0">
                <AlertCircle className="w-4 h-4 text-rose-600 dark:text-rose-400 flex-shrink-0" />
                <span>{downloadError}</span>
              </div>
              <button
                type="button"
                onClick={() => setDownloadError(null)}
                className="text-rose-600 hover:text-rose-800 dark:text-rose-300 dark:hover:text-rose-100 p-1 rounded transition-colors"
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
            <div className="divide-y divide-stone-100 dark:divide-stone-800/80 rounded-xl border border-stone-200/90 dark:border-stone-800 bg-stone-50/50 dark:bg-stone-900/50 overflow-hidden">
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
                    className="p-3.5 flex items-center justify-between gap-3 flex-wrap hover:bg-stone-100/50 dark:hover:bg-stone-800/40 transition-colors"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-8 h-8 rounded-full bg-stone-200 dark:bg-stone-700 text-stone-700 dark:text-stone-200 flex items-center justify-center font-bold text-xs flex-shrink-0">
                        {attendeeName.charAt(0).toUpperCase()}
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <p className="text-xs font-semibold text-stone-900 dark:text-stone-100 truncate">
                            {attendeeName}
                          </p>
                          {attendee.user.is_staff && (
                            <Badge variant="admin" size="sm">
                              Staff
                            </Badge>
                          )}
                        </div>
                        <p className="text-[11px] text-stone-500 dark:text-stone-400 font-normal">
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
                          className="text-xs h-7 gap-1 border-emerald-500/30 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-50 dark:hover:bg-emerald-950/40 bg-white dark:bg-stone-900"
                        >
                          <CheckCircle2 className="w-3 h-3" />
                          <span>Check In</span>
                          <span className="sr-only"> {attendeeName}</span>
                        </Button>
                      )}

                      {isCheckedIn && attendance && (
                        <div className="flex items-center gap-1.5">
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300 bg-emerald-50 dark:bg-emerald-950/60 px-2 py-0.5 rounded-full border border-emerald-200/60 dark:border-emerald-800/60">
                            <Check className="w-3 h-3 text-emerald-600 dark:text-emerald-400" />
                            <span>Checked In</span>
                          </span>
                          <Button
                            size="sm"
                            variant="ghost"
                            isLoading={isPending}
                            onClick={() => handleUpdateAttendance(attendee, attendance.id, "void")}
                            className="text-[11px] h-7 px-2 text-stone-500 hover:text-rose-600 dark:text-stone-400 dark:hover:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 rounded"
                            aria-label={`Void attendance for ${attendeeName}`}
                          >
                            <Ban className="w-3 h-3 mr-0.5" />
                            <span>Void</span>
                          </Button>
                        </div>
                      )}

                      {isVoided && attendance && (
                        <div className="flex items-center gap-1.5">
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-stone-500 dark:text-stone-400 bg-stone-100 dark:bg-stone-800 px-2 py-0.5 rounded-full border border-stone-200 dark:border-stone-700">
                            <span>Voided</span>
                          </span>
                          <Button
                            size="sm"
                            variant="outline"
                            isLoading={isPending}
                            onClick={() =>
                              handleUpdateAttendance(attendee, attendance.id, "restore")
                            }
                            className="text-[11px] h-7 px-2 text-emerald-600 dark:text-emerald-400 border-emerald-500/30 hover:bg-emerald-50 dark:hover:bg-emerald-950/40 rounded bg-white dark:bg-stone-900"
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
            <p className="text-xs text-stone-500 dark:text-stone-400 text-center py-6">
              No registered attendees yet for this event.
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
};
