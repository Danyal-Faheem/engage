/**
 * Home for a course context (/c/:contextId). When the launch context is linked to a course that
 * has a space, the space leads the page as a hero card, followed by the context's clubs and the
 * peer recommendations. Otherwise the page is the plain club directory.
 */

import { CalendarDays, MapPin } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useEvents } from "../../hooks/useEvents";
import { formatEventSchedule } from "../../lib/eventTime";
import type { CourseSpaceLink } from "../../types";
import { Badge } from "../common/Badge";
import { Skeleton } from "../common/Skeleton";
import { ClubDirectory } from "./ClubDirectory";

export interface CourseSpaceHeroProps {
  /** The course space linked to this launch context. */
  space: CourseSpaceLink;
}

/**
 * Hero card for a course space: its name, the next event it hosts, and a way into the space.
 *
 * @param props - The linked course space.
 * @returns Hero section element.
 */
export const CourseSpaceHero: React.FC<CourseSpaceHeroProps> = ({ space }) => {
  const contextId = useCourseContext() ?? undefined;
  const { data, isLoading, isError } = useEvents({ tab: "upcoming", organization: space.id });
  // The API filters by organization; the client check keeps other spaces' events out of the hero.
  const nextEvent = data?.pages
    .flatMap((page) => page.results)
    .find((event) => event.organization.id === space.id);
  const spacePath = contextId ? `/c/${contextId}/clubs/${space.slug}` : `/clubs/${space.slug}`;

  return (
    <section
      aria-labelledby="course-space-hero-heading"
      className="rounded-3xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 shadow-sm p-6 sm:p-7 flex flex-col sm:flex-row sm:items-center justify-between gap-5"
    >
      <div className="min-w-0 space-y-3">
        <div className="flex items-center gap-2.5 flex-wrap">
          <h2
            id="course-space-hero-heading"
            className="text-xl sm:text-2xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight"
          >
            {space.name}
          </h2>
          <Badge variant="course_space" size="sm">
            Course space
          </Badge>
        </div>

        {isLoading ? (
          <Skeleton className="h-4 w-56 rounded-md" />
        ) : isError ? (
          <p className="text-xs text-rose-700 dark:text-rose-300">
            The next event could not be loaded.
          </p>
        ) : nextEvent ? (
          <Link
            to={contextId ? `/c/${contextId}/events/${nextEvent.id}` : `/events/${nextEvent.id}`}
            className="block space-y-1 rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400"
          >
            <p className="text-sm font-semibold text-stone-900 dark:text-stone-100">
              Next: {nextEvent.title}
            </p>
            <p className="flex items-center gap-1.5 text-xs text-stone-600 dark:text-stone-300">
              <CalendarDays className="w-3.5 h-3.5 flex-shrink-0" />
              <span>
                {formatEventSchedule(nextEvent.starts_at, nextEvent.ends_at, nextEvent.timezone)}
              </span>
            </p>
            {nextEvent.location && (
              <p className="flex items-center gap-1.5 text-xs text-stone-500 dark:text-stone-400">
                <MapPin className="w-3.5 h-3.5 flex-shrink-0" />
                <span>{nextEvent.location}</span>
              </p>
            )}
          </Link>
        ) : (
          <p className="text-sm text-stone-600 dark:text-stone-300">
            No upcoming events in this space yet.
          </p>
        )}
      </div>

      <Link
        to={spacePath}
        className="inline-flex items-center justify-center gap-1.5 self-start sm:self-auto flex-shrink-0 text-xs font-semibold px-3.5 py-2 rounded-xl bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 hover:bg-stone-800 dark:hover:bg-white transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400"
      >
        Open space
      </Link>
    </section>
  );
};

/**
 * Course context landing page: the linked course space first, then the clubs for this context
 * and the peer recommendations, or just the directory when no space is linked.
 *
 * @returns Context home element.
 */
export const CourseContextHome: React.FC = () => {
  const contextId = useCourseContext();
  const { user } = useAuth();
  const space = user?.contexts?.find((context) => context.id === contextId)?.course_space ?? null;

  return (
    <div className="space-y-8">
      {space && <CourseSpaceHero space={space} />}
      <ClubDirectory />
    </div>
  );
};
