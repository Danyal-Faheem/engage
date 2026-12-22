/**
 * Events list: a "Next up" strip, in-page tabs (Upcoming, My RSVPs, Past), a search box with
 * filters (This week, Following, Interested, category), and date-grouped rows with RSVP and
 * check-in actions, plus the check-in and officer roster dialogs.
 */

import { Check } from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useEvents } from "../../hooks/useEvents";
import { useInvolvement } from "../../hooks/useInvolvement";
import { useNow } from "../../hooks/useNow";
import { type EventDiscoveryFilters, hasDiscoveryFilters } from "../../lib/eventFilters";
import { groupEventsByDay, pickNextUp } from "../../lib/eventList";
import { EVENT_CATEGORY_LABELS } from "../../lib/labels";
import type { CampusEvent, EventCategory } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { CourseAccess } from "../common/CourseAccess";
import { EmptyState } from "../common/EmptyState";
import { SearchInput } from "../common/Input";
import { Skeleton } from "../common/Skeleton";
import { Tabs, tabPanelProps } from "../common/Tabs";
import { CheckInModal } from "./CheckInModal";
import { EventCard } from "./EventCard";
import { NextUpStrip } from "./NextUpStrip";
import { OfficerRosterModal } from "./OfficerRosterModal";

type EventFilterTab = "upcoming" | "mine" | "past";

const TABS: { id: EventFilterTab; label: string }[] = [
  { id: "upcoming", label: "Upcoming" },
  { id: "mine", label: "My RSVPs" },
  { id: "past", label: "Past" },
];

const SKELETON_SLOTS = ["ev-sk-1", "ev-sk-2", "ev-sk-3", "ev-sk-4", "ev-sk-5"];

const CATEGORY_IDS = Object.keys(EVENT_CATEGORY_LABELS) as EventCategory[];

/** How long the search box waits after the last keystroke before it searches. */
const SEARCH_DEBOUNCE_MS = 300;

/**
 * One on/off filter. The pressed state shows a check mark as well as the colour, so it is not
 * carried by colour alone.
 *
 * @param props - The label, whether the filter is on, and the toggle handler.
 * @returns A toggle button with `aria-pressed`.
 */
const FilterToggle: React.FC<{ label: string; pressed: boolean; onToggle: () => void }> = ({
  label,
  pressed,
  onToggle,
}) => (
  <Button variant={pressed ? "secondary" : "outline"} aria-pressed={pressed} onClick={onToggle}>
    {pressed && <Check className="size-4" aria-hidden="true" />}
    <span>{label}</span>
  </Button>
);

/** Empty-state copy per tab: what is empty and what to do next. */
const EMPTY_COPY: Record<EventFilterTab, { title: string; description: string }> = {
  upcoming: {
    title: "No upcoming events",
    description: "Events from your clubs appear here once they are published.",
  },
  mine: {
    title: "No RSVPs yet",
    description: "RSVP to an upcoming event and it will appear here.",
  },
  past: {
    title: "No past events",
    description: "Events you can see appear here after they end.",
  },
};

/**
 * Events page body. The tab is kept in the `tab` query parameter, so a link or reload returns
 * to the same tab.
 *
 * @returns The events list view.
 */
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

  const [searchText, setSearchText] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, SEARCH_DEBOUNCE_MS);
  const [category, setCategory] = useState<"all" | EventCategory>("all");
  const [thisWeek, setThisWeek] = useState(false);
  const [following, setFollowing] = useState(false);
  const [interested, setInterested] = useState(false);
  const [freeFood, setFreeFood] = useState(false);
  const categoryId = useId();
  const filters: EventDiscoveryFilters = {
    q: debouncedSearch.trim() || undefined,
    thisWeek,
    following,
    interested,
    freeFood,
  };
  const filtersActive = hasDiscoveryFilters(filters) || category !== "all";
  // Search results are ranked by relevance, not by day, so they are listed without day headings.
  const searching = Boolean(filters.q);

  const contextId = useCourseContext() ?? undefined;
  const now = useNow();

  const { data, isLoading, isError, refetch, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useEvents({
      tab: activeTab,
      context: contextId,
      category: category === "all" ? undefined : category,
      ...filters,
    });

  const clearFilters = () => {
    setSearchText("");
    setCategory("all");
    setThisWeek(false);
    setFollowing(false);
    setInterested(false);
    setFreeFood(false);
  };

  // "Next up" reads the Upcoming list (already loaded on that tab, so no extra request there).
  const upcoming = useEvents({ tab: "upcoming", context: contextId });
  const nextUp = pickNextUp(upcoming.data?.pages.flatMap((page) => page.results) ?? [], now);

  // Attendance records say which events the student has already checked in to.
  const { data: involvement } = useInvolvement();
  const checkedInIds = new Set(
    (involvement?.attendances ?? [])
      .filter((attendance) => !attendance.is_voided)
      .map((attendance) => attendance.registration.event.id),
  );

  const events = data?.pages.flatMap((page) => page.results) ?? [];
  const groups = searching ? [] : groupEventsByDay(events, now);
  const eventPath = (event: CampusEvent) =>
    contextId ? `/c/${contextId}/events/${event.id}` : `/events/${event.id}`;
  const empty = EMPTY_COPY[activeTab];

  return (
    <div className="space-y-6">
      <h1 className="text-title text-text">Events</h1>
      <CourseAccess />

      {nextUp && activeTab !== "mine" && (
        <NextUpStrip
          event={nextUp}
          to={eventPath(nextUp)}
          now={now}
          checkedIn={checkedInIds.has(nextUp.id)}
          onOpenCheckIn={setCheckInEvent}
        />
      )}

      <Tabs
        label="Events"
        idPrefix="events"
        tabs={TABS}
        value={activeTab}
        onChange={(id) => handleTabChange(id as EventFilterTab)}
      />

      <div {...tabPanelProps("events", activeTab)} aria-busy={isLoading || undefined}>
        <div className="space-y-3 pb-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <search className="block w-full sm:max-w-sm">
              <SearchInput
                type="text"
                aria-label="Search events"
                placeholder="Search events"
                value={searchText}
                onChange={(e) => setSearchText(e.target.value)}
                onClear={() => setSearchText("")}
              />
            </search>
            <div className="flex items-center gap-2">
              <label htmlFor={categoryId} className="shrink-0 text-small font-semibold text-text">
                Category
              </label>
              <select
                id={categoryId}
                value={category}
                onChange={(e) => setCategory(e.target.value as "all" | EventCategory)}
                className="min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) w-full rounded-control border border-control bg-surface px-3 text-body text-text sm:w-auto"
              >
                <option value="all">All categories</option>
                {CATEGORY_IDS.map((id) => (
                  <option key={id} value={id}>
                    {EVENT_CATEGORY_LABELS[id]}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <FilterToggle
              label="This week"
              pressed={thisWeek}
              onToggle={() => setThisWeek((value) => !value)}
            />
            <FilterToggle
              label="Following"
              pressed={following}
              onToggle={() => setFollowing((value) => !value)}
            />
            <FilterToggle
              label="Interested"
              pressed={interested}
              onToggle={() => setInterested((value) => !value)}
            />
            <FilterToggle
              label="Free food"
              pressed={freeFood}
              onToggle={() => setFreeFood((value) => !value)}
            />
          </div>
        </div>

        {isError ? (
          <Alert
            variant="danger"
            action={
              <Button variant="outline" size="sm" onClick={() => refetch()}>
                Retry
              </Button>
            }
          >
            Events could not be loaded. Check your connection and try again.
          </Alert>
        ) : isLoading ? (
          <div role="status" className="space-y-1">
            <span className="sr-only">Loading events</span>
            {SKELETON_SLOTS.map((slotKey) => (
              <div key={slotKey} className="flex min-h-(--row-height) items-center gap-3 py-3">
                <div className="flex-1 space-y-2">
                  <Skeleton className="h-5 w-2/3" />
                  <Skeleton className="h-4 w-1/2" />
                </div>
                <Skeleton className="h-11 w-20" />
              </div>
            ))}
          </div>
        ) : events.length > 0 ? (
          <div className="space-y-6">
            {searching && (
              <ul aria-label="Events matching your search" className="border-t border-border">
                {events.map((evt) => (
                  <EventCard
                    key={evt.id}
                    event={evt}
                    now={now}
                    checkedIn={checkedInIds.has(evt.id)}
                    onOpenCheckIn={setCheckInEvent}
                    onOpenOfficerRoster={setOfficerRosterEvent}
                  />
                ))}
              </ul>
            )}
            {groups.map((group) => (
              <section key={group.key} aria-labelledby={`events-day-${group.key}`}>
                <h2 id={`events-day-${group.key}`} className="mb-1 text-subheading text-text">
                  {group.label}
                </h2>
                <ul className="border-t border-border">
                  {group.events.map((evt) => (
                    <EventCard
                      key={evt.id}
                      event={evt}
                      now={now}
                      checkedIn={checkedInIds.has(evt.id)}
                      onOpenCheckIn={setCheckInEvent}
                      onOpenOfficerRoster={setOfficerRosterEvent}
                    />
                  ))}
                </ul>
              </section>
            ))}

            {hasNextPage && (
              <div className="flex justify-center pt-2">
                <Button
                  variant="outline"
                  onClick={() => fetchNextPage()}
                  isLoading={isFetchingNextPage}
                >
                  Load more events
                </Button>
              </div>
            )}
          </div>
        ) : filtersActive ? (
          <EmptyState
            title="No events match"
            description="Try a different search, or clear the filters to see every event."
            action={
              <Button variant="outline" onClick={clearFilters}>
                Clear search and filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            title={empty.title}
            description={empty.description}
            action={
              activeTab === "mine" ? (
                <Button variant="secondary" onClick={() => handleTabChange("upcoming")}>
                  Browse upcoming events
                </Button>
              ) : undefined
            }
          />
        )}
      </div>

      <CheckInModal
        event={checkInEvent}
        isOpen={Boolean(checkInEvent)}
        onClose={() => setCheckInEvent(null)}
      />

      <OfficerRosterModal
        event={officerRosterEvent}
        isOpen={Boolean(officerRosterEvent)}
        onClose={() => setOfficerRosterEvent(null)}
      />
    </div>
  );
};
