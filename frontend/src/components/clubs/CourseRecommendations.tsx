/**
 * Recommendation rail under the club directory: clubs that people in the learner's courses have
 * joined. Shows nothing when there is no bucket to show or the request fails, because the rail is
 * extra and the directory must work without it.
 */

import { Users } from "lucide-react";
import type React from "react";
import { useRecommendations } from "../../hooks/useRecommendations";
import { Skeleton } from "../common/Skeleton";
import { ClubCard } from "./ClubCard";

/**
 * Horizontal rail of club cards labelled with their peer bucket.
 *
 * @returns Recommendation section, or null when there is nothing to recommend.
 */
export const CourseRecommendations: React.FC = () => {
  const { data, isLoading, isError } = useRecommendations();

  if (isLoading) {
    return <Skeleton className="h-44 w-full rounded-2xl" />;
  }
  if (isError || !data || data.length === 0) {
    return null;
  }

  return (
    <section
      aria-labelledby="course-recommendations-heading"
      className="space-y-4 pt-8 border-t border-stone-100 dark:border-stone-800"
    >
      <h2
        id="course-recommendations-heading"
        className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2"
      >
        <Users className="w-4 h-4 text-stone-500 dark:text-stone-400" />
        <span>Popular with people in your courses</span>
      </h2>
      <ul className="flex gap-4 overflow-x-auto snap-x snap-mandatory pb-3 scroll-px-1">
        {data.map((recommendation) => (
          <li key={recommendation.organization.id} className="snap-start shrink-0 w-72 sm:w-80">
            <ClubCard
              organization={recommendation.organization}
              peerBucketBadge={`${recommendation.peer_bucket} people in your courses`}
            />
          </li>
        ))}
      </ul>
    </section>
  );
};
