/**
 * Standalone Event Detail View for /events/:id and /c/:contextId/events/:id.
 */

import {
  AlertCircle,
  Ban,
  Calendar,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  KeyRound,
  MapPin,
  MoveLeft,
  Radio,
  RotateCw,
  Share2,
  Users,
} from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import {
  useCancelEvent,
  useCancelRsvpEvent,
  useEvent,
  usePublishEvent,
  useRotatePin,
  useRsvpEvent,
} from "../../hooks/useEvents";
import { eventCategoryLabel } from "../../lib/labels";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";
import { CheckInModal } from "./CheckInModal";
import { OfficerRosterModal } from "./OfficerRosterModal";

/**
 * Formats ISO timestamps into human-readable event schedules with explicit timezone.
 */
function formatHumanEventSchedule(startsAt: string, endsAt: string): string {
  const start = new Date(startsAt);
  const end = new Date(endsAt);

  const dayStr = start.toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
  });

  const startTime = start.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
  });

  const endTime = end.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  });

  return `${dayStr} • ${startTime} – ${endTime}`;
}

export const EventDetailView: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const contextId = useCourseContext() ?? undefined;
  const { user } = useAuth();

  const [copiedPin, setCopiedPin] = useState(false);
  const [copiedShare, setCopiedShare] = useState(false);
  const [isCheckInOpen, setIsCheckInOpen] = useState(false);
  const [isRosterOpen, setIsRosterOpen] = useState(false);
  const [isCancelModalOpen, setIsCancelModalOpen] = useState(false);

  const { data: event, isLoading, isError } = useEvent(id, contextId);

  const rsvpMutation = useRsvpEvent();
  const cancelRsvpMutation = useCancelRsvpEvent();
  const rotatePinMutation = useRotatePin();
  const publishMutation = usePublishEvent();
  const cancelMutation = useCancelEvent();

  const isRegistered = Boolean(event?.is_registered);
  const isOfficerOrAdmin = Boolean(user?.is_staff || event?.can_manage);
  const isPending = rsvpMutation.isPending || cancelRsvpMutation.isPending;

  const backPath = contextId ? `/c/${contextId}/events` : "/events";

  const handleToggleRsvp = () => {
    if (!event) return;
    if (isRegistered) {
      cancelRsvpMutation.mutate(event.id);
    } else {
      rsvpMutation.mutate(event.id);
    }
  };

  const handleCopyPin = () => {
    if (event?.checkin_pin) {
      navigator.clipboard
        .writeText(event.checkin_pin)
        .then(() => {
          setCopiedPin(true);
          setTimeout(() => setCopiedPin(false), 2000);
        })
        .catch(() => {});
    }
  };

  const handleCopyShare = () => {
    navigator.clipboard
      .writeText(window.location.href)
      .then(() => {
        setCopiedShare(true);
        setTimeout(() => setCopiedShare(false), 2000);
      })
      .catch(() => {});
  };

  const handleRotatePin = () => {
    if (!event) return;
    rotatePinMutation.mutate(event.id);
  };

  if (isLoading) {
    return (
      <div className="space-y-6 max-w-3xl mx-auto">
        <Skeleton className="w-32 h-8 rounded-lg" />
        <Skeleton className="w-full h-48 rounded-3xl" />
        <div className="space-y-3">
          <Skeleton className="w-2/3 h-8 rounded-lg" />
          <Skeleton className="w-full h-24 rounded-2xl" />
        </div>
      </div>
    );
  }

  if (isError || !event) {
    return (
      <div className="max-w-md mx-auto pt-12">
        <EmptyState
          icon={<Calendar className="w-8 h-8 text-stone-500 dark:text-stone-400" />}
          title="Event not found"
          description="The event you are looking for does not exist or may have been cancelled."
          action={
            <Link to={backPath}>
              <Button variant="primary" size="sm">
                <MoveLeft className="w-4 h-4 mr-1.5" />
                Return to Events
              </Button>
            </Link>
          }
        />
      </div>
    );
  }

  const scheduleText = formatHumanEventSchedule(event.starts_at, event.ends_at);

  return (
    <div className="space-y-6 max-w-3xl mx-auto">
      {/* Back Navigation */}
      <div className="flex items-center justify-between">
        <Link
          to={backPath}
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-500 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-100 transition-colors"
        >
          <MoveLeft className="w-4 h-4" />
          <span>Back to Events</span>
        </Link>

        <Button
          variant="outline"
          size="sm"
          onClick={handleCopyShare}
          className="text-xs gap-1.5"
          aria-label="Share event link"
        >
          <Share2 className="w-3.5 h-3.5" />
          <span>{copiedShare ? "Link Copied!" : "Share Event"}</span>
        </Button>
      </div>

      {/* Main Event Card */}
      <div className="rounded-3xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 shadow-md p-6 sm:p-8 space-y-6">
        {/* Organization Emblem & Category Pill */}
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <Link
            to={
              contextId
                ? `/c/${contextId}/clubs/${event.organization.slug}`
                : `/clubs/${event.organization.slug}`
            }
            className="flex items-center gap-2.5 group"
          >
            <div className="w-9 h-9 rounded-xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200 dark:border-stone-700 flex-shrink-0">
              <img
                src={event.organization.logo_url}
                alt={event.organization.name}
                className="w-full h-full object-cover"
              />
            </div>
            <div>
              <p className="text-xs font-bold text-stone-900 dark:text-stone-100 group-hover:text-amber-600 dark:group-hover:text-amber-400 transition-colors">
                {event.organization.name}
              </p>
              <p className="text-[11px] text-stone-500 dark:text-stone-400">Hosting Organization</p>
            </div>
          </Link>

          <div className="flex items-center gap-2 flex-wrap">
            <Badge variant={event.category}>{eventCategoryLabel(event.category)}</Badge>
            {isOfficerOrAdmin && <Badge variant="officer">Officer Access</Badge>}
            {event.status === "draft" && <Badge variant="default">Draft</Badge>}
            {event.status === "cancelled" && <Badge variant="danger">Cancelled</Badge>}
          </div>
        </div>

        {/* Title */}
        <div className="space-y-2">
          <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
            {event.title}
          </h1>
        </div>

        {/* Schedule & Location Pills */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-4 rounded-2xl bg-stone-50 dark:bg-stone-800/60 border border-stone-200/60 dark:border-stone-700/60">
          <div className="flex items-start gap-3">
            <Clock className="w-4 h-4 text-stone-500 mt-0.5 flex-shrink-0" />
            <div className="min-w-0">
              <p className="text-xs font-semibold text-stone-900 dark:text-stone-100">Schedule</p>
              <p className="text-xs text-stone-500 dark:text-stone-400 mt-0.5">{scheduleText}</p>
            </div>
          </div>

          <div className="flex items-start gap-3">
            <MapPin className="w-4 h-4 text-stone-500 mt-0.5 flex-shrink-0" />
            <div className="min-w-0">
              <p className="text-xs font-semibold text-stone-900 dark:text-stone-100">Location</p>
              <p className="text-xs text-stone-500 dark:text-stone-400 mt-0.5">{event.location}</p>
            </div>
          </div>
        </div>

        {/* Attendee Actions Bar */}
        <div className="flex items-center justify-between gap-4 pt-2 border-t border-stone-100 dark:border-stone-800 flex-wrap">
          <div className="flex items-center gap-3 text-xs text-stone-500 dark:text-stone-400">
            <div className="flex items-center gap-1.5 font-medium">
              <Users className="w-4 h-4" />
              <span>
                {event.active_registrations_count}{" "}
                {event.capacity ? `/ ${event.capacity} registered` : "registered"}
              </span>
            </div>
            {event.spots_left !== null && event.spots_left !== undefined && (
              <span className="text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                ({event.spots_left} spots left)
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {isRegistered && event.status === "published" && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setIsCheckInOpen(true)}
                className="gap-1.5 text-xs text-emerald-600 dark:text-emerald-400 border-emerald-500/30"
              >
                <CheckCircle2 className="w-3.5 h-3.5" />
                <span>Check In</span>
              </Button>
            )}

            {event.status === "published" && (
              <Button
                size="sm"
                variant={isRegistered ? "secondary" : "primary"}
                isLoading={isPending}
                onClick={handleToggleRsvp}
                className="gap-1.5 text-xs"
              >
                {isRegistered ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                    <span>RSVP'd</span>
                  </>
                ) : (
                  <span>RSVP to Attend</span>
                )}
              </Button>
            )}
          </div>
        </div>

        {/* Officer Management Section */}
        {isOfficerOrAdmin && (
          <div className="p-5 rounded-2xl bg-amber-500/10 dark:bg-amber-500/15 border border-amber-500/30 space-y-4">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <div className="flex items-center gap-2">
                <KeyRound className="w-4 h-4 text-amber-700 dark:text-amber-300" />
                <h3 className="text-xs font-bold text-amber-900 dark:text-amber-100 uppercase tracking-wider">
                  Officer Event & Attendance Controls
                </h3>
              </div>

              <div className="flex items-center gap-2 flex-wrap">
                {event.status === "draft" && (
                  <Button
                    size="sm"
                    variant="primary"
                    isLoading={publishMutation.isPending}
                    onClick={() => publishMutation.mutate(event.id)}
                    className="gap-1.5 text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
                    aria-label="Publish Event"
                  >
                    <Radio className="w-3.5 h-3.5" />
                    <span>Publish Event</span>
                  </Button>
                )}

                {event.status === "published" && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setIsCancelModalOpen(true)}
                    className="gap-1.5 text-xs text-rose-600 dark:text-rose-400 border-rose-300 dark:border-rose-900/60 hover:bg-rose-50 dark:hover:bg-rose-950/40 bg-white dark:bg-stone-900"
                    aria-label="Cancel Event"
                  >
                    <Ban className="w-3.5 h-3.5" />
                    <span>Cancel Event</span>
                  </Button>
                )}

                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setIsRosterOpen(true)}
                  className="text-xs bg-white dark:bg-stone-900"
                  aria-label="View Full Roster"
                >
                  <Users className="w-3.5 h-3.5 mr-1" />
                  View Full Roster
                </Button>
              </div>
            </div>

            {/* Check-In PIN Card */}
            <div className="flex items-center justify-between gap-4 p-3 rounded-xl bg-white dark:bg-stone-900 border border-amber-500/30">
              <div>
                <p className="text-[11px] font-semibold text-stone-500 dark:text-stone-400">
                  Self Check-In PIN Code
                </p>
                <p className="text-xl font-mono font-extrabold text-stone-900 dark:text-stone-100 tracking-widest mt-0.5">
                  {event.checkin_pin || "----"}
                </p>
              </div>
              <div className="flex items-center gap-1.5">
                {event.checkin_pin && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={handleCopyPin}
                    className="text-xs gap-1"
                    aria-label="Copy PIN code"
                  >
                    <Copy className="w-3 h-3" />
                    <span>{copiedPin ? "Copied" : "Copy"}</span>
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleRotatePin}
                  isLoading={rotatePinMutation.isPending}
                  className="text-xs gap-1"
                  aria-label={event.checkin_pin ? "Rotate PIN code" : "Generate PIN code"}
                  title={event.checkin_pin ? "Generate new PIN code" : "Generate PIN code"}
                >
                  <RotateCw className="w-3 h-3" />
                  <span>{event.checkin_pin ? "Rotate PIN" : "Generate PIN"}</span>
                </Button>
              </div>
            </div>
          </div>
        )}

        {/* Description */}
        <div className="pt-6 border-t border-stone-100 dark:border-stone-800 space-y-2">
          <h2 className="text-xs font-bold uppercase tracking-wider text-stone-500 dark:text-stone-400">
            About This Event
          </h2>
          <p className="text-sm text-stone-700 dark:text-stone-300 leading-relaxed whitespace-pre-line">
            {event.description}
          </p>
        </div>
      </div>

      {/* Check-In Keypad Modal */}
      <CheckInModal event={event} isOpen={isCheckInOpen} onClose={() => setIsCheckInOpen(false)} />

      {/* Officer Roster & PIN Modal */}
      <OfficerRosterModal
        event={event}
        isOpen={isRosterOpen}
        onClose={() => setIsRosterOpen(false)}
      />

      {/* Cancel Event Confirmation Modal */}
      <Modal
        isOpen={isCancelModalOpen}
        onClose={() => {
          cancelMutation.reset();
          setIsCancelModalOpen(false);
        }}
        title="Cancel Campus Event"
        subtitle={event.title}
        maxWidth="sm"
      >
        <div className="space-y-4">
          {cancelMutation.isError && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-xs text-rose-700 dark:text-rose-300 flex items-center gap-2"
            >
              <AlertCircle className="w-4 h-4 text-rose-600 dark:text-rose-400 flex-shrink-0" />
              <span>{cancelMutation.error.message}</span>
            </div>
          )}
          <p className="text-xs text-stone-600 dark:text-stone-300 leading-relaxed">
            Are you sure you want to cancel <strong>{event.title}</strong>? All registered attendees
            will see the event marked as cancelled.
          </p>
          <div className="flex items-center justify-end gap-2 pt-2 border-t border-stone-100 dark:border-stone-800">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                cancelMutation.reset();
                setIsCancelModalOpen(false);
              }}
              className="text-xs"
            >
              Keep Event
            </Button>
            <Button
              variant="primary"
              size="sm"
              isLoading={cancelMutation.isPending}
              onClick={() => {
                cancelMutation.mutate(event.id, {
                  onSuccess: () => setIsCancelModalOpen(false),
                });
              }}
              className="text-xs bg-rose-600 hover:bg-rose-700 text-white"
            >
              Yes, Cancel Event
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
};
