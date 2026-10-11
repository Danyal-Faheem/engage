import { Check, Copy, KeyRound, ShieldCheck, UserCheck, Users } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { useEventRegistrations } from "../../hooks/useEvents";
import type { CampusEvent } from "../../types";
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
 * and displaying the attendee self-check-in PIN code.
 */
export const OfficerRosterModal: React.FC<OfficerRosterModalProps> = ({
  event,
  isOpen,
  onClose,
}) => {
  const [copied, setCopied] = useState(false);
  const { data: attendees, isLoading } = useEventRegistrations(event?.id ?? null);

  if (!event) return null;

  const handleCopyPin = () => {
    if (event.checkin_pin) {
      navigator.clipboard.writeText(event.checkin_pin);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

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
        <div className="rounded-2xl bg-gradient-to-br from-amber-500/10 via-amber-500/5 to-transparent dark:from-amber-500/20 dark:via-stone-900 dark:to-stone-900 border border-amber-500/30 dark:border-amber-500/30 p-5 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <KeyRound className="w-4 h-4 text-amber-600 dark:text-amber-400" />
              <h4 className="text-xs font-bold uppercase tracking-wider text-amber-800 dark:text-amber-300">
                Self-Check-In PIN
              </h4>
            </div>
            <p className="text-xs text-stone-600 dark:text-stone-400 max-w-sm">
              Display this 4-digit code on the projector or whiteboard so attendees can self
              check-in.
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="px-4 py-2 rounded-xl bg-white dark:bg-stone-900 border border-amber-300 dark:border-amber-700/60 shadow-xs font-mono font-extrabold text-2xl tracking-widest text-stone-900 dark:text-stone-100">
              {event.checkin_pin || "----"}
            </div>
            <Button
              variant="outline"
              size="sm"
              onClick={handleCopyPin}
              className="gap-1.5 text-xs bg-white dark:bg-stone-900"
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
            </Button>
          </div>
        </div>

        {/* Attendee Roster List */}
        <div>
          <div className="flex items-center justify-between mb-3">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-stone-500 dark:text-stone-400 flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" />
              <span>
                Registered Attendees ({attendees?.length ?? event.active_registrations_count})
              </span>
            </h4>
            <Badge variant="success" size="sm">
              <ShieldCheck className="w-3 h-3" />
              <span>Live Attendance Active</span>
            </Badge>
          </div>

          {isLoading ? (
            <div className="space-y-2">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : attendees && attendees.length > 0 ? (
            <div className="divide-y divide-stone-100 dark:divide-stone-800/80 rounded-xl border border-stone-200/80 dark:border-stone-800 bg-stone-50/50 dark:bg-stone-900/50 overflow-hidden">
              {attendees.map((attendee) => (
                <div
                  key={attendee.id}
                  className="p-3.5 flex items-center justify-between gap-3 hover:bg-stone-100/50 dark:hover:bg-stone-800/40 transition-colors"
                >
                  <div className="flex items-center gap-3">
                    <div className="w-8 h-8 rounded-full bg-stone-200 dark:bg-stone-700 text-stone-700 dark:text-stone-200 flex items-center justify-center font-bold text-xs">
                      {attendee.display_name.charAt(0)}
                    </div>
                    <div>
                      <p className="text-xs font-semibold text-stone-900 dark:text-stone-100">
                        {attendee.display_name}
                      </p>
                      <p className="text-[11px] text-stone-400 font-mono">
                        Registered {new Date(attendee.created_at).toLocaleDateString()}
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <Badge variant={attendee.role === "officer" ? "officer" : "default"} size="sm">
                      {attendee.role}
                    </Badge>
                    <span className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/60 px-2 py-0.5 rounded-full border border-emerald-200/50 dark:border-emerald-800/50">
                      <UserCheck className="w-3 h-3" />
                      <span>Verified</span>
                    </span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-stone-400 text-center py-6">
              No registered attendees yet for this event.
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
};
