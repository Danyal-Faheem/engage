/**
 * React Query hooks for the analytics report screens.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { ReportRange } from "../lib/reportRanges";
import type { CampusReport, OrganizationReport } from "../types";

/**
 * Loads the campus report for a date range. Only campus staff may read it.
 *
 * @param range - The inclusive range, or null while no range is chosen.
 * @returns The query for the campus report.
 */
export function useCampusReport(range: ReportRange | null) {
  return useQuery<CampusReport>({
    queryKey: ["reports", "campus", range],
    queryFn: () =>
      range ? api.reports.campus(range) : Promise.reject(new Error("Report range required")),
    enabled: Boolean(range),
  });
}

/**
 * Loads one organization's report for a date range. Staff and that organization's officers may
 * read it.
 *
 * @param organizationId - The organization's id, once it is known.
 * @param range - The inclusive range, or null while no range is chosen.
 * @returns The query for the organization report.
 */
export function useOrganizationReport(
  organizationId: string | null | undefined,
  range: ReportRange | null,
) {
  return useQuery<OrganizationReport>({
    queryKey: ["reports", "organization", organizationId, range],
    queryFn: () =>
      organizationId && range
        ? api.reports.organization(organizationId, range)
        : Promise.reject(new Error("Organization and range required")),
    enabled: Boolean(organizationId && range),
  });
}
