/**
 * React Query hooks for club applications, founder confirmation, the staff review queue and
 * club renewals. Every write refreshes the lists and records that it can change.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  ClubApplication,
  ClubApplicationReview,
  ClubApplicationWrite,
  ClubRenewalReview,
  ClubRenewalStatus,
} from "../types";

/**
 * Lists the applications the signed-in user may read.
 *
 * @param enabled - Set false to skip the request.
 * @returns The paginated list query.
 */
export function useClubApplications(enabled = true) {
  return useQuery({
    queryKey: ["club-applications"],
    queryFn: () => api.clubApplications.list(),
    enabled,
  });
}

/**
 * Loads one application for its form or founder notice.
 *
 * @param id - The application id, or undefined for a new application.
 * @returns The application query.
 */
export function useClubApplication(id?: string) {
  return useQuery({
    queryKey: ["club-application", id],
    queryFn: () => api.clubApplications.get(id as string),
    enabled: Boolean(id),
  });
}

/**
 * Creates a draft, or saves changes to an existing one.
 *
 * @returns A mutation taking the application id (absent for a new draft) and the fields.
 */
export function useSaveClubApplication() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id?: string; data: ClubApplicationWrite }) =>
      id ? api.clubApplications.update(id, data) : api.clubApplications.create(data),
    onSuccess: (application) => {
      queryClient.setQueryData(["club-application", application.id], application);
      queryClient.invalidateQueries({ queryKey: ["club-applications"] });
    },
  });
}

/**
 * Adds an existing account as a founder of a draft by its exact email address.
 *
 * @returns A mutation taking the application id and the founder's email.
 */
export function useAddClubFounder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, email }: { id: string; email: string }) =>
      api.clubApplications.addFounder(id, email),
    onSuccess: (application) => {
      queryClient.setQueryData(["club-application", application.id], application);
      queryClient.invalidateQueries({ queryKey: ["club-applications"] });
    },
  });
}

/**
 * Records that the signed-in user is a founder of an application.
 *
 * @returns A mutation taking the application id.
 */
export function useConfirmClubFounder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.clubApplications.confirm(id),
    onSuccess: (application) => {
      queryClient.setQueryData(["club-application", application.id], application);
      queryClient.invalidateQueries({ queryKey: ["club-applications"] });
    },
  });
}

/**
 * Sends a draft, or an application with requested changes, to staff.
 *
 * @returns A mutation taking the application id.
 */
export function useSubmitClubApplication() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.clubApplications.submit(id),
    onSuccess: (application) => {
      queryClient.setQueryData(["club-application", application.id], application);
      queryClient.invalidateQueries({ queryKey: ["club-applications"] });
    },
  });
}

/**
 * Records a staff decision on a submitted application.
 *
 * @returns A mutation taking the application id and the decision.
 */
export function useReviewClubApplication() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: ClubApplicationReview }) =>
      api.clubApplications.review(id, data),
    onSuccess: (application: ClubApplication) => {
      queryClient.setQueryData(["club-application", application.id], application);
      queryClient.invalidateQueries({ queryKey: ["club-applications"] });
    },
  });
}

/**
 * Loads the applications waiting for a staff decision. Staff only.
 *
 * @returns The submitted-applications query.
 */
export function useClubApplicationQueue() {
  return useQuery({
    queryKey: ["club-applications", "queue"],
    queryFn: () => api.clubApplications.list("submitted"),
  });
}

/**
 * Loads the renewals waiting for a staff decision. Staff only.
 *
 * @returns The submitted-renewals query.
 */
export function useClubRenewalQueue() {
  return useQuery({
    queryKey: ["club-renewals", "queue"],
    queryFn: () => api.clubRenewals.list("submitted"),
  });
}

/**
 * Records a staff decision on a submitted renewal.
 *
 * @returns A mutation taking the renewal id and the decision.
 */
export function useReviewClubRenewal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: ClubRenewalReview }) =>
      api.clubRenewals.review(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["club-renewals"] });
      queryClient.invalidateQueries({ queryKey: ["club-renewal"] });
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}

/**
 * Loads a club's renewal position for the officer banner. Officers and staff only.
 *
 * @param slug - The club's web address.
 * @param enabled - Set false for students, who may not read it.
 * @returns The renewal position query.
 */
export function useClubRenewal(slug: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ["club-renewal", slug],
    queryFn: () => api.organizations.renewal(slug as string),
    enabled: Boolean(slug) && enabled,
    retry: false,
  });
}

/**
 * Submits a club's renewal for the current term, as an officer.
 *
 * @param slug - The club's web address.
 * @returns A mutation with no arguments that refreshes the club.
 */
export function useSubmitClubRenewal(slug: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.organizations.submitRenewal(slug as string),
    onSuccess: (status: ClubRenewalStatus) => {
      queryClient.setQueryData(["club-renewal", slug], status);
      queryClient.invalidateQueries({ queryKey: ["club-renewals"] });
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}
