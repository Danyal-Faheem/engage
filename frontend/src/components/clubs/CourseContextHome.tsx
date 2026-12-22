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
import { CourseAccess } from "../common/CourseAccess";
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
      className="flex flex-col justify-between gap-4 rounded-card border border-border bg-surface-raised p-4 sm:flex-row sm:items-center sm:p-6"
    >
      <div className="min-w-0 space-y-3">
        <div className="flex items-center gap-2.5 flex-wrap">
          <h2 id="course-space-hero-heading" className="text-heading text-text">
            {space.name}
          </h2>
          <Badge variant="course_space" size="sm">
            Course space
          </Badge>
        </div>

        {isLoading ? (
          <Skeleton className="h-5 w-56" />
        ) : isError ? (
          <p className="text-small text-danger-text">The next event could not be loaded.</p>
        ) : nextEvent ? (
          <Link
            to={contextId ? `/c/${contextId}/events/${nextEvent.id}` : `/events/${nextEvent.id}`}
            className="block space-y-1 rounded-control hover:underline"
          >
            <p className="text-body font-semibold text-text">Next: {nextEvent.title}</p>
            <p className="flex items-center gap-1.5 text-small text-muted">
              <CalendarDays className="size-4 flex-shrink-0" aria-hidden="true" />
              <span>
                {formatEventSchedule(nextEvent.starts_at, nextEvent.ends_at, nextEvent.timezone)}
              </span>
            </p>
            {nextEvent.location && (
              <p className="flex items-center gap-1.5 text-small text-muted">
                <MapPin className="size-4 flex-shrink-0" aria-hidden="true" />
                <span>{nextEvent.location}</span>
              </p>
            )}
          </Link>
        ) : (
          <p className="text-small text-muted">No upcoming events in this space yet.</p>
        )}
      </div>

      <Link
        to={spacePath}
        className="inline-flex min-h-11 flex-shrink-0 items-center justify-center self-start rounded-control bg-primary px-4 text-body font-semibold text-on-primary transition-colors hover:bg-primary-hover sm:self-auto"
      >
        Open space
      </Link>
    </section>
  );
};

/**
 * Course context landing page: the linked course space first, then the clubs for this context
 * and the peer recommendations, or just the directory when no space is linked. A student who is
 * not in the course yet sees why the space is missing.
 *
 * @returns Context home element.
 */
export const CourseContextHome: React.FC = () => {
  const contextId = useCourseContext();
  const { user } = useAuth();
  const space = user?.contexts?.find((context) => context.id === contextId)?.course_space ?? null;

  return (
    <div className="space-y-8">
      {space ? <CourseSpaceHero space={space} /> : <CourseAccess />}
      <ClubDirectory />
    </div>
  );
};
