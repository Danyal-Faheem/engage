/**
 * Campus events feed view featuring filter tabs, RSVP states,
 * attendance PIN check-in keypad modal, and officer roster management.
 */

import { AlertCircle, Calendar, CheckCircle2, History } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useEvents } from "../../hooks/useEvents";
import { fluidSpring, microTapScale, staggerContainer, staggerItem } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { CampusEvent } from "../../types";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";
import { CheckInModal } from "./CheckInModal";
import { EventCard } from "./EventCard";
import { OfficerRosterModal } from "./OfficerRosterModal";

type EventFilterTab = "upcoming" | "mine" | "past";

const SKELETON_SLOTS = ["ev-sk-1", "ev-sk-2", "ev-sk-3", "ev-sk-4", "ev-sk-5", "ev-sk-6"];

export const EventsFeed: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get("tab");
  const activeTab: EventFilterTab = rawTab === "mine" || rawTab === "past" ? rawTab : "upcoming";

  const handleTabChange = (tab: EventFilterTab) => {
    const nextParams = new URLSearchParams(searchParams);
    if (tab === "upcoming") {
      nextParams.delete("tab");
    } else {
      nextParams.set("tab", tab);
    }
    setSearchParams(nextParams);
  };

  const [checkInEvent, setCheckInEvent] = useState<CampusEvent | null>(null);
  const [officerRosterEvent, setOfficerRosterEvent] = useState<CampusEvent | null>(null);

  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();

  const {
    data,
    isLoading,
    isError,
    error,
    refetch,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
  } = useEvents({
    tab: activeTab,
    context: contextId,
  });

  const events = data?.pages.flatMap((page) => page.results) ?? [];

  const filterTabs: { id: EventFilterTab; label: string; icon: React.ReactNode }[] = [
    { id: "upcoming", label: "Upcoming Events", icon: <Calendar className="w-3.5 h-3.5" /> },
    { id: "mine", label: "My RSVPs", icon: <CheckCircle2 className="w-3.5 h-3.5" /> },
    { id: "past", label: "Past Events", icon: <History className="w-3.5 h-3.5" /> },
  ];

  const handleOpenDetails = (event: CampusEvent) => {
    const path = contextId ? `/c/${contextId}/events/${event.id}` : `/events/${event.id}`;
    navigate(path);
  };

  return (
    <div className="space-y-6">
      {/* Header and Filter Pills */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
            Campus Events & Activities
          </h1>
          <p className="text-sm text-stone-500 dark:text-stone-400 mt-1">
            Join workshops, guest lectures, hackathons, and community gatherings.
          </p>
        </div>

        {/* Filter Tabs */}
        <div className="flex items-center gap-1 bg-stone-100/80 dark:bg-stone-800/60 p-1 rounded-xl border border-stone-200/50 dark:border-stone-700/50 self-start sm:self-auto">
          {filterTabs.map((tab) => {
            const isSelected = activeTab === tab.id;
            return (
              <motion.button
                key={tab.id}
                type="button"
                whileTap={microTapScale}
                onClick={() => handleTabChange(tab.id)}
                className={cn(
                  "relative flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg transition-colors cursor-pointer select-none",
                  isSelected
                    ? "text-stone-900 dark:text-stone-100"
                    : "text-stone-600 hover:text-stone-900 dark:text-stone-300 dark:hover:text-stone-100",
                )}
              >
                {isSelected && (
                  <motion.div
                    layoutId="activeEventTab"
                    transition={fluidSpring}
                    className="absolute inset-0 bg-white dark:bg-stone-900 rounded-lg shadow-xs border border-stone-200/60 dark:border-stone-700/60"
                  />
                )}
                <span className="relative z-10 flex items-center gap-1.5">
                  {tab.icon}
                  <span>{tab.label}</span>
                </span>
              </motion.button>
            );
          })}
        </div>
      </div>

      {/* Events Grid */}
      {isError ? (
        <div
          role="alert"
          aria-live="assertive"
          className="rounded-2xl p-6 bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-center space-y-3"
        >
          <div className="flex flex-col items-center gap-2">
            <AlertCircle className="w-8 h-8 text-rose-600 dark:text-rose-400" />
            <h2 className="text-sm font-semibold text-rose-900 dark:text-rose-200">
              Failed to load campus events
            </h2>
            <p className="text-xs text-rose-700/80 dark:text-rose-300/80 max-w-sm">
              {error
                ? (error as Error).message
                : "An unexpected error occurred while loading campus events."}
            </p>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => refetch()}
            className="text-xs border-rose-300 dark:border-rose-800 text-rose-900 dark:text-rose-100 hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            Retry
          </Button>
        </div>
      ) : isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {SKELETON_SLOTS.map((slotKey) => (
            <div
              key={slotKey}
              className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-5 space-y-4"
            >
              <div className="flex items-start justify-between">
                <Skeleton className="w-12 h-14 rounded-xl" />
                <Skeleton className="w-16 h-5 rounded-full" />
              </div>
              <Skeleton className="w-3/4 h-5 rounded-md" />
              <Skeleton className="w-full h-8 rounded-md" />
              <div className="pt-4 border-t border-stone-100 dark:border-stone-800 flex justify-between">
                <Skeleton className="w-20 h-6 rounded-lg" />
                <Skeleton className="w-16 h-6 rounded-lg" />
              </div>
            </div>
          ))}
        </div>
      ) : events.length > 0 ? (
        <>
          <motion.div
            variants={staggerContainer}
            initial="hidden"
            animate="visible"
            className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5"
          >
            {events.map((evt) => (
              <motion.div key={evt.id} variants={staggerItem}>
                <EventCard
                  event={evt}
                  onOpenCheckIn={setCheckInEvent}
                  onOpenOfficerRoster={setOfficerRosterEvent}
                  onClickDetails={handleOpenDetails}
                />
              </motion.div>
            ))}
          </motion.div>

          {hasNextPage && (
            <div className="flex justify-center pt-4">
              <Button
                variant="outline"
                onClick={() => fetchNextPage()}
                isLoading={isFetchingNextPage}
                className="text-xs"
              >
                Load more events
              </Button>
            </div>
          )}
        </>
      ) : (
        <EmptyState
          icon={<Calendar className="w-6 h-6 text-stone-500 dark:text-stone-400" />}
          title={
            activeTab === "mine"
              ? "No active RSVPs"
              : activeTab === "past"
                ? "No past events recorded"
                : "No upcoming events scheduled"
          }
          description={
            activeTab === "mine"
              ? "Browse the upcoming events directory and RSVP to reserve your spot!"
              : "Check back later for newly announced student club activities and workshops."
          }
        />
      )}

      {/* Check-In Keypad Modal */}
      <CheckInModal
        event={checkInEvent}
        isOpen={Boolean(checkInEvent)}
        onClose={() => setCheckInEvent(null)}
      />

      {/* Officer Roster & PIN Modal */}
      <OfficerRosterModal
        event={officerRosterEvent}
        isOpen={Boolean(officerRosterEvent)}
        onClose={() => setOfficerRosterEvent(null)}
      />
    </div>
  );
};
