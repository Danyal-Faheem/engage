import { Check, Clock, KeyRound, MapPin, Plus, Shield, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useAuth } from "../../hooks/useAuth";
import { useCancelRsvpMutation, useRsvpMutation } from "../../hooks/useEvents";
import { cardHover, microTapScale } from "../../lib/motion";
import type { CampusEvent } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";

export interface EventCardProps {
  event: CampusEvent;
  onOpenCheckIn: (event: CampusEvent) => void;
  onOpenOfficerRoster: (event: CampusEvent) => void;
}

/**
 * Event card displaying date badges, host organization, RSVP action,
 * student check-in keypad trigger, and officer roster management tools.
 */
export const EventCard: React.FC<EventCardProps> = ({
  event,
  onOpenCheckIn,
  onOpenOfficerRoster,
}) => {
  const { persona } = useAuth();
  const rsvpMutation = useRsvpMutation();
  const cancelRsvpMutation = useCancelRsvpMutation();

  const isRegistered = Boolean(event.is_registered);
  const isPending = rsvpMutation.isPending || cancelRsvpMutation.isPending;

  // Determine officer rights for this event
  const isOfficerOrAdmin =
    persona.role === "admin" ||
    (persona.role === "officer" && persona.officer_org_slug === event.organization.slug);

  const eventDate = new Date(event.starts_at);
  const monthName = eventDate.toLocaleString("default", { month: "short" }).toUpperCase();
  const dayNumber = eventDate.getDate();
  const timeString = eventDate.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });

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
      className="group rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 shadow-xs hover:shadow-md transition-shadow flex flex-col justify-between"
    >
      <div>
        {/* Header: Date Badge & Host Org */}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="flex items-center gap-3">
            <div className="w-12 h-13 rounded-xl bg-stone-100 dark:bg-stone-800 border border-stone-200/70 dark:border-stone-700/70 flex flex-col items-center justify-center text-center shadow-xs">
              <span className="text-[10px] font-bold text-amber-600 dark:text-amber-400 tracking-wider">
                {monthName}
              </span>
              <span className="text-base font-extrabold text-stone-900 dark:text-stone-50 leading-none">
                {dayNumber}
              </span>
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

          <Badge variant={event.category}>{event.category}</Badge>
        </div>

        {/* Title & Description */}
        <h3 className="text-base font-bold text-stone-900 dark:text-stone-100 tracking-tight line-clamp-2 group-hover:text-amber-600 dark:group-hover:text-amber-400 transition-colors">
          {event.title}
        </h3>
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-1 line-clamp-2 leading-relaxed">
          {event.description}
        </p>

        {/* Event Logistics Metadata */}
        <div className="mt-4 space-y-1.5 text-xs text-stone-500 dark:text-stone-400">
          <div className="flex items-center gap-2">
            <Clock className="w-3.5 h-3.5 text-stone-400" />
            <span>
              {timeString} ({event.timezone})
            </span>
          </div>
          <div className="flex items-center gap-2">
            <MapPin className="w-3.5 h-3.5 text-stone-400" />
            <span className="line-clamp-1">{event.location}</span>
          </div>
          <div className="flex items-center gap-2">
            <Users className="w-3.5 h-3.5 text-stone-400" />
            <span>
              <strong>{event.active_registrations_count}</strong>
              {event.capacity ? ` / ${event.capacity} capacity` : " attending"}
            </span>
          </div>
        </div>
      </div>

      {/* Footer Actions */}
      <div className="mt-5 pt-4 border-t border-stone-100 dark:border-stone-800/80 flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2">
          {/* Check-In Keypad Button */}
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant="outline"
              onClick={() => onOpenCheckIn(event)}
              className="text-xs px-2.5 py-1.5 rounded-lg gap-1.5"
            >
              <KeyRound className="w-3.5 h-3.5 text-amber-500" />
              <span>Check In</span>
            </Button>
          </motion.div>

          {/* Officer Management Button */}
          {isOfficerOrAdmin && (
            <motion.div whileTap={microTapScale}>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onOpenOfficerRoster(event)}
                className="text-xs px-2.5 py-1.5 rounded-lg gap-1 text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/60"
              >
                <Shield className="w-3.5 h-3.5" />
                <span>Roster & PIN</span>
              </Button>
            </motion.div>
          )}
        </div>

        {/* RSVP Primary Button */}
        <motion.div whileTap={microTapScale}>
          <Button
            size="sm"
            variant={isRegistered ? "secondary" : "primary"}
            isLoading={isPending}
            onClick={handleToggleRsvp}
            className="text-xs px-3.5 py-1.5 rounded-lg"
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
    </motion.article>
  );
};
