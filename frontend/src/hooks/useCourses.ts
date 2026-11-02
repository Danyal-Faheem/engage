/**
 * React Query hooks for course spaces: officer attendance summaries and the learner's course
 * data disclosure.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { CourseAttendanceSummary, CourseDataCourse } from "../types";

/**
 * Registered and attended counts for each event in a course space. Only course-space officers
 * and staff receive data; other callers get a 403 that the screen surfaces.
 *
 * @param courseId - Course UUID behind the space, or null when the space has no course.
 * @returns Query for the per-event attendance summary.
 */
export function useCourseAttendanceSummary(courseId?: string | null) {
  return useQuery<CourseAttendanceSummary[]>({
    queryKey: ["courses", courseId, "attendance-summary"],
    queryFn: () => api.courses.attendanceSummary(courseId ?? ""),
    enabled: Boolean(courseId),
    retry: false,
    staleTime: 1000 * 60,
  });
}

/**
 * What Engage mirrors from the LMS about the signed-in learner. Retries are off because a 404
 * means the endpoint is not deployed yet, and the caller then hides the section.
 *
 * @returns Query for the learner's course data.
 */
export function useCourseData() {
  return useQuery<CourseDataCourse[]>({
    queryKey: ["me", "course-data"],
    queryFn: () => api.courseData.get(),
    retry: false,
    staleTime: 1000 * 60 * 5,
  });
}
