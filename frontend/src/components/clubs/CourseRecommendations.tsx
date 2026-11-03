/**
 * Recommendations under the club directory: clubs that people in the learner's courses have
 * joined. Shows nothing when there is no bucket to show or the request fails, because the list is
 * extra and the directory must work without it.
 */

import type React from "react";
import { useRecommendations } from "../../hooks/useRecommendations";
import { Skeleton } from "../common/Skeleton";
import { ClubRow } from "./ClubRow";

/**
 * List of clubs labelled with their peer bucket.
 *
 * @returns Recommendation section, or null when there is nothing to recommend.
 */
export const CourseRecommendations: React.FC = () => {
  const { data, isLoading, isError } = useRecommendations();

  if (isLoading) {
    return <Skeleton className="h-24 w-full" />;
  }
  if (isError || !data || data.length === 0) {
    return null;
  }

  return (
    <section
      aria-labelledby="course-recommendations-heading"
      className="space-y-2 border-t border-border pt-8"
    >
      <h2 id="course-recommendations-heading" className="text-heading text-text">
        Popular with people in your courses
      </h2>
      <ul>
        {data.map((recommendation) => (
          <ClubRow
            key={recommendation.organization.id}
            organization={recommendation.organization}
            peerBucketBadge={`${recommendation.peer_bucket} people in your courses`}
          />
        ))}
      </ul>
    </section>
  );
};
