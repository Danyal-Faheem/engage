import { Check, Clock, Copy, KeyRound, MapPin, Plus, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import { useCancelRsvpMutation, useRsvpMutation } from "../../hooks/useEvents";
import { eventCategoryLabel } from "../../lib/labels";
import { cardHover, microTapScale } from "../../lib/motion";
import type { CampusEvent } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";

export interface EventCardProps {
  event: CampusEvent;
  onOpenCheckIn: (event: CampusEvent) => void;
  onOpenOfficerRoster: (event: CampusEvent) => void;
  onClickDetails?: (event: CampusEvent) => void;
}

/**
 * Humanizes event date and start/end time into a clean Apple Calendar string.
 * Example: "Today · 2:00 PM – 4:00 PM" or "Tomorrow · 10:00 AM – 12:00 PM".
 */
function formatHumanEventSchedule(startsAt: string, endsAt: string): string {
  const start = new Date(startsAt);
  const end = new Date(endsAt);

  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const tomorrow = new Date(today);
  tomorrow.setDate(tomorrow.getDate() + 1);
  const eventDay = new Date(start.getFullYear(), start.getMonth(), start.getDate());

  let dayPrefix = "";
  if (eventDay.getTime() === today.getTime()) {
    dayPrefix = "Today";
  } else if (eventDay.getTime() === tomorrow.getTime()) {
    dayPrefix = "Tomorrow";
  } else {
    dayPrefix = start.toLocaleDateString("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
    });
  }

  const startTimeStr = start.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
  });
  const endTimeStr = end.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  });

  return `${dayPrefix} · ${startTimeStr} – ${endTimeStr}`;
}

/**
 * Event card displaying Apple Calendar date tile, humanized time,
 * direct on-card Officer PIN banner, and 1-tap attendee check-in/RSVP.
 */
export const EventCard: React.FC<EventCardProps> = ({
  event,
  onOpenCheckIn,
  onOpenOfficerRoster,
  onClickDetails,
}) => {
  const { user } = useAuth();
  const [copied, setCopied] = useState(false);
  const rsvpMutation = useRsvpMutation();
  const cancelRsvpMutation = useCancelRsvpMutation();

  const isRegistered = Boolean(event.is_registered);
  const isPending = rsvpMutation.isPending || cancelRsvpMutation.isPending;

  // Determine officer/admin management rights for this event
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);

  const eventDate = new Date(event.starts_at);
  const monthName = eventDate.toLocaleString("en-US", { month: "short" }).toUpperCase();
  const dayNumber = eventDate.getDate();
  const humanSchedule = formatHumanEventSchedule(event.starts_at, event.ends_at);

  const handleCopyPin = (e: React.MouseEvent) => {
    e.stopPropagation();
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

  const handleToggleRsvp = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (isRegistered) {
      cancelRsvpMutation.mutate(event.id);
    } else {
      rsvpMutation.mutate(event.id);
    }
  };

  return (
    <motion.article
      whileHover={cardHover}
      onClick={(e) => {
        if ((e.target as HTMLElement).closest("button, a, input, select, textarea")) {
          return;
        }
        onClickDetails?.(event);
      }}
      className="group rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-5 flex flex-col justify-between transition-colors cursor-pointer"
    >
      <div>
        {/* Header: Apple Calendar Date Tile & Host Org */}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="flex items-center gap-3">
            {/* Apple Calendar date tile */}
            <div className="w-12 h-14 rounded-xl overflow-hidden border border-stone-200/90 dark:border-stone-800 bg-white dark:bg-stone-900 flex flex-col items-center justify-between text-center flex-shrink-0">
              <div className="w-full bg-rose-600 dark:bg-rose-700 py-0.5 text-[10px] font-bold text-white uppercase tracking-wider leading-none">
                {monthName}
              </div>
              <div className="flex-1 flex items-center justify-center font-extrabold text-base text-stone-900 dark:text-stone-50 leading-none">
                {dayNumber}
              </div>
            </div>

            <div className="flex items-center gap-2">
              <img
                src={event.organization.logo_url}
                alt=""
                className="w-5 h-5 rounded-md object-cover border border-stone-200/60"
              />
              <span className="text-xs font-semibold text-stone-600 dark:text-stone-400 line-clamp-1">
                {event.organization.name}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            {event.status === "draft" && <Badge variant="default">Draft</Badge>}
            {event.status === "cancelled" && <Badge variant="danger">Cancelled</Badge>}
            <Badge variant={event.category}>{eventCategoryLabel(event.category)}</Badge>
          </div>
        </div>

        {/* Title & Description */}
        <h3 className="text-base font-bold text-stone-900 dark:text-stone-100 tracking-tight line-clamp-2">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onClickDetails?.(event);
            }}
            className="text-left font-bold text-stone-900 dark:text-stone-100 group-hover:text-stone-600 dark:group-hover:text-stone-300 transition-colors focus-visible:outline-none focus-visible:underline"
          >
            {event.title}
          </button>
        </h3>
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-1 line-clamp-2 leading-relaxed">
          {event.description}
        </p>

        {/* Direct Officer PIN Display Banner */}
        {isOfficerOrAdmin && (
          <div className="my-3.5 p-3 rounded-xl bg-amber-500/10 dark:bg-amber-500/15 border border-amber-500/30 flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-amber-900 dark:text-amber-200">
                Event PIN:
              </span>
              <span className="font-mono font-bold text-sm tracking-widest px-2.5 py-0.5 rounded-lg bg-white dark:bg-stone-900 border border-amber-500/40 text-stone-900 dark:text-stone-100">
                {event.checkin_pin ?? "----"}
              </span>
            </div>

            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="outline"
                onClick={handleCopyPin}
                className="text-xs h-7 px-2.5 bg-white dark:bg-stone-900 border-amber-500/40 text-stone-800 dark:text-stone-200 hover:bg-stone-50 dark:hover:bg-stone-800"
              >
                {copied ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5 text-stone-500" />
                    <span>Copy PIN</span>
                  </>
                )}
              </Button>

              <Button
                size="sm"
                variant="ghost"
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenOfficerRoster(event);
                }}
                className="text-xs h-7 px-2 text-stone-700 dark:text-stone-300 hover:bg-stone-100 dark:hover:bg-stone-800"
              >
                <Users className="w-3.5 h-3.5" />
                <span>Roster</span>
              </Button>
            </div>
          </div>
        )}

        {/* Event Logistics Metadata */}
        <div className="mt-4 space-y-1.5 text-xs text-stone-500 dark:text-stone-400">
          <div className="flex items-center gap-2">
            <Clock className="w-3.5 h-3.5 text-stone-500 dark:text-stone-400 flex-shrink-0" />
            <span>{humanSchedule}</span>
          </div>
          <div className="flex items-center gap-2">
            <MapPin className="w-3.5 h-3.5 text-stone-500 dark:text-stone-400 flex-shrink-0" />
            <span className="line-clamp-1">{event.location}</span>
          </div>
          <div className="flex items-center gap-2">
            <Users className="w-3.5 h-3.5 text-stone-500 dark:text-stone-400 flex-shrink-0" />
            <span>
              <strong className="text-stone-700 dark:text-stone-300">
                {event.active_registrations_count}
              </strong>
              {event.capacity ? ` / ${event.capacity} capacity` : " attending"}
            </span>
          </div>
        </div>
      </div>

      {/* Footer Actions: RSVP and check-in only apply to published events */}
      {event.status === "published" && (
        <div className="mt-5 pt-4 border-t border-stone-100 dark:border-stone-800/80 flex items-center justify-between gap-2">
          {/* Check-In Keypad Button */}
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant="outline"
              onClick={(e) => {
                e.stopPropagation();
                onOpenCheckIn(event);
              }}
              className="text-xs px-3 py-1.5 rounded-lg gap-1.5"
              aria-label={`Open check-in keypad for ${event.title}`}
            >
              <KeyRound className="w-3.5 h-3.5 text-amber-500" />
              <span>Check In</span>
            </Button>
          </motion.div>

          {/* RSVP Primary Button */}
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant={isRegistered ? "secondary" : "primary"}
              isLoading={isPending}
              onClick={handleToggleRsvp}
              className="text-xs px-3.5 py-1.5 rounded-lg"
              aria-label={
                isRegistered ? `Cancel RSVP for ${event.title}` : `RSVP to attend ${event.title}`
              }
            >
              {isRegistered ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                  <span>RSVP'd</span>
                </>
              ) : (
                <>
                  <Plus className="w-3.5 h-3.5" />
                  <span>RSVP</span>
                </>
              )}
            </Button>
          </motion.div>
        </div>
      )}
    </motion.article>
  );
};
