/**
 * Typed API client for Engage REST API and Session Authentication.
 */

import type {
  Announcement,
  AnnouncementEdit,
  AnnouncementWrite,
  AppNotification,
  Attendance,
  AttendeePass,
  AuditEvent,
  CalendarTokenResponse,
  CampusEvent,
  CampusReport,
  CheckInDisplay,
  ClubApplication,
  ClubApplicationReview,
  ClubApplicationStatus,
  ClubApplicationWrite,
  ClubRenewal,
  ClubRenewalReview,
  ClubRenewalStatus,
  ContentReport,
  ContentReportCreate,
  ContentReportQueueItem,
  ContentReportResolve,
  ContentReportResolved,
  CourseAttendanceSummary,
  CourseDataCourse,
  DeepLinkCandidate,
  DeepLinkRespondRequest,
  DeepLinkRespondResponse,
  DeepLinkSession,
  DemoPersona,
  DeviceSubscription,
  EventAudience,
  EventCategory,
  EventFeedbackState,
  EventFeedbackSummary,
  EventReviewQueueItem,
  EventReviewRequest,
  EventSeries,
  EventSeriesScope,
  EventSeriesUpdate,
  EventSeriesWrite,
  EventStatus,
  EventUpdate,
  EventWrite,
  ImportBatch,
  ImportChoices,
  ImportedSeat,
  ImportRow,
  ImportRowFilter,
  ImportSeatDecision,
  InvolvementRecord,
  LoginProvider,
  MediaAsset,
  Membership,
  MyInvolvementData,
  NotificationPreferenceChange,
  NotificationPreferencesResponse,
  OfficerAppointment,
  OfficerPosition,
  OfficerPositionEdit,
  OfficerPositionWrite,
  Organization,
  OrganizationCategory,
  OrganizationReport,
  OrganizationUpdate,
  OrganizationWrite,
  PaginatedResponse,
  PublicInvolvementRecord,
  PublicMember,
  PushConfig,
  PushStatus,
  Recommendation,
  RecordShare,
  RecordShareCreate,
  RecordShareCreated,
  Registration,
  RegistrationStatus,
  SetupAcknowledge,
  SetupHealth,
  SetupNetworkRun,
  Term,
  Theme,
  UserAccountDeleteResponse,
  UserMe,
  UserPreferences,
} from "../types";
import { type EventDiscoveryQuery, eventDiscoveryParams } from "./eventFilters";
import { clearOfflineCaches } from "./pwa";
import type { ReportRange } from "./reportRanges";

/**
 * Reads the Django CSRF token from the `engage_csrftoken` cookie.
 *
 * @returns CSRF token string or null if not found.
 */
export function getCsrfToken(): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  const match = document.cookie.match(/(?:^|;\s*)engage_csrftoken=([^;]*)/);
  return match?.[1] ? decodeURIComponent(match[1]) : null;
}

/**
 * Standard API error class with status code, error code, and field validation errors.
 */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code?: string,
    public fields?: Record<string, string[]>,
    message?: string,
  ) {
    super(message || `API Error ${status}`);
    this.name = "ApiError";
  }
}

/**
 * The text to show for a failed request: the server's own message when it sent one, so a rule such
 * as "This event is full." reaches the user as written, otherwise a plain fallback.
 *
 * @param error - The error a mutation or query threw.
 * @param fallback - Text to show when the error carries no message.
 * @returns The message to show.
 */
export function requestErrorMessage(
  error: unknown,
  fallback = "That did not go through. Try again.",
): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/**
 * Splits a failed write into per-field messages and one form-level message.
 *
 * @param error - Error thrown by a mutation. Non-ApiError values produce a generic form message.
 * @param knownFields - Request field names the form renders; anything else is shown form-wide.
 * @returns Messages keyed by field name, plus a form-level message or null.
 */
export function apiFormErrors(
  error: unknown,
  knownFields: readonly string[],
): { fields: Record<string, string>; formError: string | null } {
  if (!error) {
    return { fields: {}, formError: null };
  }
  if (!(error instanceof ApiError)) {
    return { fields: {}, formError: "Something went wrong. Try again." };
  }
  // Server messages can be lowercase model text, e.g. "organization with this slug already exists."
  const sentence = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);
  const fields: Record<string, string> = {};
  const formErrors: string[] = [];
  for (const [key, messages] of Object.entries(error.fields ?? {})) {
    if (knownFields.includes(key)) {
      fields[key] = sentence(messages.join(" "));
    } else {
      formErrors.push(...messages.map(sentence));
    }
  }
  if (formErrors.length === 0 && Object.keys(fields).length === 0) {
    formErrors.push(
      error.status >= 500
        ? "The server could not save this. Try again in a moment."
        : error.message,
    );
  }
  return { fields, formError: formErrors.length > 0 ? formErrors.join(" ") : null };
}

/** What Django says to a request without a session. It sends 403 and not 401. */
const NO_SESSION = "Authentication credentials were not provided.";

/**
 * Says what to do about a failed request: about the connection, the session or the server when one
 * of them is the cause, otherwise what the server said.
 *
 * @param error - The error a query or mutation threw.
 * @returns One or two short sentences.
 */
export function failureAdvice(error: unknown): string {
  if (!(error instanceof ApiError)) return "Check your connection, then try again.";
  if (error.status === 401 || error.message === NO_SESSION) {
    return "You are signed out. Sign in again.";
  }
  if (error.status >= 500) return "The server cannot answer right now. Try again in a few minutes.";
  return apiFormErrors(error, []).formError ?? error.message;
}

/**
 * Perform a typed HTTP request against the backend with automatic CSRF token injection,
 * credentials same-origin, error parsing, and 401 login redirection.
 *
 * @param path - URL path (e.g. "/api/v1/auth/me/").
 * @param init - Standard RequestInit options.
 * @returns Parsed JSON response.
 * @throws ApiError if status is not 2xx.
 */
/** Bearer token of the framed LTI Deep Linking picker. It lives in memory only. */
let deepLinkToken: string | null = null;

/**
 * Sets the single-use token that authenticates the framed Deep Linking picker. It is sent only
 * to `/api/v1/deep-links/` and never stored, because the frame has no session.
 *
 * @param token - Token from the picker URL, or null to clear it.
 */
export function setDeepLinkToken(token: string | null): void {
  deepLinkToken = token;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (deepLinkToken && path.startsWith("/api/v1/deep-links/")) {
    headers.set("X-Engage-Deep-Link", deepLinkToken);
  }

  // Add CSRF token for state-changing HTTP methods
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrfToken = getCsrfToken();
    if (csrfToken && !headers.has("X-CSRFToken")) {
      headers.set("X-CSRFToken", csrfToken);
    }
  }

  // Format request body and Content-Type header
  let body = init.body;
  if (
    body &&
    typeof body === "object" &&
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof URLSearchParams)
  ) {
    body = JSON.stringify(body);
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
  } else if (body && typeof body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }

  const response = await fetch(path, {
    credentials: "same-origin",
    signal: init.signal,
    ...init,
    method,
    headers,
    body,
  });

  if (!response.ok) {
    const isAuthCheck =
      path === "/api/v1/auth/me/" || path.startsWith("/api/v1/auth/") || path.startsWith("/auth/");

    let errorData: Record<string, unknown> | null = null;
    try {
      errorData = (await response.json()) as Record<string, unknown>;
    } catch {
      // Body not JSON
    }

    const isUnauthenticated =
      response.status === 401 ||
      (response.status === 403 &&
        (errorData?.detail === NO_SESSION || errorData?.code === "not_authenticated"));

    // A framed picker has no login to go back to: the frame cannot show /login, and the redirect
    // would carry the picker URL (with its token) in `next`. The picker shows "expired" instead.
    const isFramedPicker = deepLinkToken !== null && path.startsWith("/api/v1/deep-links/");

    if (
      isUnauthenticated &&
      !isAuthCheck &&
      !isFramedPicker &&
      typeof window !== "undefined" &&
      !window.location.pathname.startsWith("/login")
    ) {
      const currentPath = window.location.pathname + window.location.search;
      const next = encodeURIComponent(currentPath);
      // The session is gone, so the offline app shell is cleared with it.
      await clearOfflineCaches();
      window.location.href = `/login?next=${next}`;
    }

    let code: string | undefined;
    let detail: string | undefined;
    let fields: Record<string, string[]> | undefined;

    // DRF returns a bare list for string-only ValidationErrors, e.g. ["Invalid check-in PIN."].
    if (Array.isArray(errorData)) {
      detail = errorData.map(String).join(" ");
      errorData = null;
    }

    if (errorData && typeof errorData === "object") {
      if (typeof errorData.code === "string") code = errorData.code;
      else if (typeof errorData.error === "string") code = errorData.error;

      if (typeof errorData.detail === "string") detail = errorData.detail;
      else if (typeof errorData.message === "string") detail = errorData.message;

      const restFields: Record<string, string[]> = {};
      for (const [key, val] of Object.entries(errorData)) {
        if (!["code", "error", "detail", "message"].includes(key)) {
          if (Array.isArray(val)) {
            restFields[key] = val.map(String);
          } else if (typeof val === "string") {
            restFields[key] = [val];
          }
        }
      }
      if (Object.keys(restFields).length > 0) {
        fields = restFields;
      }
    }

    throw new ApiError(response.status, code, fields, detail || `API Error ${response.status}`);
  }

  if (response.status === 204) {
    return undefined as unknown as T;
  }

  return (await response.json()) as T;
}

/**
 * Builds the query string for a report range.
 *
 * @param range - Inclusive first and last day as YYYY-MM-DD.
 * @returns The encoded query string without a leading question mark.
 */
function reportQuery(range: ReportRange): string {
  return new URLSearchParams({ from: range.from, to: range.to }).toString();
}

/**
 * Downloads one table of a report as CSV.
 *
 * @param path - The report endpoint, for example `/api/v1/reports/campus/`.
 * @param range - The date range the table covers.
 * @param table - The table name the endpoint offers.
 * @returns The CSV body and the filename the server suggests.
 * @throws ApiError when the caller may not download the report or the request fails.
 */
export async function fetchReportCsv(
  path: string,
  range: ReportRange,
  table: string,
): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams({ from: range.from, to: range.to, format: "csv", table });
  const response = await fetch(`${path}?${params.toString()}`, { credentials: "same-origin" });
  if (!response.ok) {
    let message = `Download failed (HTTP ${response.status}). Try again.`;
    if (response.status === 403) {
      message = "You do not have permission to download this report.";
    } else if (response.status === 429) {
      message = "You have downloaded several reports this hour. Try again later.";
    }
    throw new ApiError(response.status, undefined, undefined, message);
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/);
  return { blob, filename: match?.[1] ?? `report-${table}.csv` };
}

/**
 * Downloads an event's attendance roster as CSV for an officer or staff member.
 *
 * @param eventId - Campus event UUID.
 * @returns The CSV body and the filename the server suggests.
 * @throws ApiError when the caller may not export this event or the request fails.
 */
export async function fetchAttendanceCsv(
  eventId: string,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`/api/v1/events/${eventId}/attendance.csv`, {
    credentials: "same-origin",
  });
  if (!response.ok) {
    throw new ApiError(
      response.status,
      undefined,
      undefined,
      response.status === 403
        ? "You do not have permission to download this attendance roster."
        : `Attendance download failed (HTTP ${response.status}). Try again.`,
    );
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/);
  return { blob, filename: match?.[1] ?? `attendance-${eventId}.csv` };
}

/**
 * Downloads a CSV file of the imports: a template, or the problems of one import.
 *
 * @param path - The path after `/api/v1/imports/`, for example `templates/clubs.csv`.
 * @returns The CSV body and the filename the server suggests.
 * @throws ApiError when the server refuses, or an Error when there is no connection. The message
 *   says what to do.
 */
export async function fetchImportCsv(path: string): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`/api/v1/imports/${path}`, { credentials: "same-origin" }).catch(
    (error: unknown) => {
      throw new Error(failureAdvice(error));
    },
  );
  if (!response.ok) {
    const { status } = response;
    // The refusal is a CSV file too, so the reason is only a part of it.
    const hasNoSession = (await response.text()).includes(NO_SESSION);
    let message = `Download failed (HTTP ${status}). Try again.`;
    if (hasNoSession || status === 401 || status >= 500) {
      message = failureAdvice(new ApiError(hasNoSession ? 401 : status));
    } else if (status === 403) {
      message = "Only campus staff can download this file.";
    }
    throw new ApiError(status, undefined, undefined, message);
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/);
  return { blob, filename: match?.[1] ?? "import.csv" };
}

/**
 * Downloads a single event as an iCalendar (.ics) file.
 *
 * @param eventId - Campus event UUID.
 * @returns The `.ics` blob and suggested filename.
 * @throws ApiError when the backend returns a non-OK status or non-calendar content type.
 */
export async function fetchEventCalendarIcs(
  eventId: string,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`/api/v1/events/${eventId}/calendar.ics`, {
    credentials: "same-origin",
  });
  if (!response.ok) {
    throw new ApiError(
      response.status,
      undefined,
      undefined,
      response.status === 403 || response.status === 404
        ? "This calendar file is not available right now."
        : `Calendar download failed (HTTP ${response.status}). Try again.`,
    );
  }
  const contentType = response.headers.get("Content-Type") ?? "";
  if (!contentType.toLowerCase().includes("text/calendar")) {
    throw new ApiError(
      response.status,
      undefined,
      undefined,
      "Calendar download returned an unexpected file format. Try again.",
    );
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/);
  return { blob, filename: match?.[1] ?? `event-${eventId}.ics` };
}

/**
 * Downloads a JSON archive of all personal data held for the signed-in user.
 *
 * @returns The JSON blob and suggested filename.
 * @throws ApiError when the request fails or is rate-limited.
 */
export async function fetchPersonalDataExport(): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch("/api/v1/me/export/", {
    credentials: "same-origin",
  });
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") {
        detail = payload.detail;
      }
    } catch {
      // Ignore non-JSON error body
    }
    throw new ApiError(
      response.status,
      undefined,
      undefined,
      response.status === 429
        ? "You have requested exports too often. Wait a bit and try again."
        : (detail ?? `Data export failed (HTTP ${response.status}). Try again.`),
    );
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/);
  return { blob, filename: match?.[1] ?? "engage-data-export.json" };
}

/**
 * Engage REST API client operations.
 */
export const api = {
  /**
   * Public institution theme (no session needed).
   */
  theme: {
    get: async (): Promise<Theme> => {
      return request<Theme>("/api/v1/theme/");
    },
  },

  /**
   * User authentication and external login provider endpoints.
   */
  auth: {
    getMe: async (): Promise<UserMe> => {
      return request<UserMe>("/api/v1/auth/me/");
    },
    getProviders: async (): Promise<LoginProvider[]> => {
      return request<LoginProvider[]>("/auth/providers/");
    },
    logout: async (): Promise<{ detail: string }> => {
      return request<{ detail: string }>("/auth/logout/", { method: "POST" });
    },
  },

  /**
   * Demo mode only: the fictional people on offer, and a password-free sign-in as one of them.
   * Both answer 404 when the server is not in demo mode.
   */
  demo: {
    getPersonas: async (): Promise<DemoPersona[]> => {
      const body = await request<{ personas: DemoPersona[] }>("/auth/demo/personas/");
      return body.personas;
    },
    signIn: async (persona: string): Promise<{ name: string }> => {
      return request<{ name: string }>("/auth/demo/sign-in/", {
        method: "POST",
        body: JSON.stringify({ persona }),
      });
    },
  },

  /**
   * Organization and Student Club directory endpoints.
   */
  organizations: {
    list: async (params?: {
      page?: number;
      q?: string;
      category?: OrganizationCategory;
      context?: string;
      signal?: AbortSignal;
    }): Promise<PaginatedResponse<Organization>> => {
      const query = new URLSearchParams();
      if (params?.page) query.set("page", String(params.page));
      if (params?.q?.trim()) query.set("q", params.q.trim());
      if (params?.category) query.set("category", params.category);
      if (params?.context) query.set("context", params.context);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<PaginatedResponse<Organization>>(`/api/v1/organizations/${qs}`, {
        signal: params?.signal,
      });
    },

    create: async (data: OrganizationWrite): Promise<Organization> => {
      return request<Organization>("/api/v1/organizations/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    getDetail: async (idOrSlug: string, context?: string): Promise<Organization> => {
      const query = new URLSearchParams();
      if (context) query.set("context", context);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<Organization>(`/api/v1/organizations/${idOrSlug}/${qs}`);
    },

    /**
     * Lists a club's members.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param status - Membership state to list, for managers. The default is active members.
     * @param search - Text to find in names, and in email addresses for managers. The server
     *   ignores fewer than 2 characters.
     * @returns The matching members.
     */
    getMembers: async (
      idOrSlug: string,
      status?: string,
      search?: string,
    ): Promise<PublicMember[]> => {
      const query = new URLSearchParams();
      if (status) query.set("status", status);
      if (search) query.set("search", search);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<PublicMember[]>(`/api/v1/organizations/${idOrSlug}/members/${qs}`);
    },

    getAuditEvents: async (
      idOrSlug: string,
      params?: { page?: number; signal?: AbortSignal },
    ): Promise<PaginatedResponse<AuditEvent>> => {
      const query = new URLSearchParams();
      if (params?.page) query.set("page", String(params.page));
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<PaginatedResponse<AuditEvent>>(
        `/api/v1/organizations/${idOrSlug}/audit-events/${qs}`,
        { signal: params?.signal },
      );
    },

    getAnnouncements: async (idOrSlug: string): Promise<Announcement[]> => {
      return request<Announcement[]>(`/api/v1/organizations/${idOrSlug}/announcements/`);
    },

    createAnnouncement: async (
      idOrSlug: string,
      data: AnnouncementWrite,
    ): Promise<Announcement> => {
      return request<Announcement>(`/api/v1/organizations/${idOrSlug}/announcements/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    updateAnnouncement: async (
      idOrSlug: string,
      announcementId: string,
      data: AnnouncementEdit,
    ): Promise<Announcement> => {
      return request<Announcement>(
        `/api/v1/organizations/${idOrSlug}/announcements/${announcementId}/`,
        { method: "PATCH", body: JSON.stringify(data) },
      );
    },

    removeAnnouncement: async (idOrSlug: string, announcementId: string): Promise<Announcement> => {
      return request<Announcement>(
        `/api/v1/organizations/${idOrSlug}/announcements/${announcementId}/remove/`,
        { method: "POST" },
      );
    },

    /**
     * Lists a club's officer positions with their handover notes. Officers and campus staff only.
     *
     * @param idOrSlug - Club UUID or slug.
     * @returns Positions in display order, each flagged when the caller holds it.
     */
    getOfficerPositions: async (idOrSlug: string): Promise<OfficerPosition[]> => {
      return request<OfficerPosition[]>(`/api/v1/organizations/${idOrSlug}/positions/`);
    },

    /**
     * Adds an officer position to a club. Campus staff only.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param data - Title and optional order, primary-contact flag and handover notes.
     * @returns The new position.
     */
    createOfficerPosition: async (
      idOrSlug: string,
      data: OfficerPositionWrite,
    ): Promise<OfficerPosition> => {
      return request<OfficerPosition>(`/api/v1/organizations/${idOrSlug}/positions/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    /**
     * Changes a position. Campus staff may change any field; an officer may change only the
     * handover notes of a position they hold or any other position of the club.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param positionId - Position UUID.
     * @param data - The fields to change.
     * @returns The updated position.
     */
    updateOfficerPosition: async (
      idOrSlug: string,
      positionId: string,
      data: OfficerPositionEdit,
    ): Promise<OfficerPosition> => {
      return request<OfficerPosition>(
        `/api/v1/organizations/${idOrSlug}/positions/${positionId}/`,
        { method: "PATCH", body: JSON.stringify(data) },
      );
    },

    /**
     * Deletes a position that no officer holds. Campus staff only.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param positionId - Position UUID.
     */
    deleteOfficerPosition: async (idOrSlug: string, positionId: string): Promise<void> => {
      await request<void>(`/api/v1/organizations/${idOrSlug}/positions/${positionId}/`, {
        method: "DELETE",
      });
    },

    /**
     * Makes an active member an officer, or moves an officer to another seat. For campus staff,
     * and for the club's primary contact when the campus setting allows it.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param membershipId - Membership UUID of the person to appoint.
     * @param appointment - The seat: a position or a title, with an optional term and last day.
     * @returns The updated membership.
     */
    appointOfficer: async (
      idOrSlug: string,
      membershipId: string,
      { positionId, title, termId, endsOn }: OfficerAppointment,
    ): Promise<Membership> => {
      return request<Membership>(`/api/v1/organizations/${idOrSlug}/appoint-officer/`, {
        method: "POST",
        body: JSON.stringify({
          membership_id: membershipId,
          position: positionId,
          // A position brings its own title, and the server refuses both together.
          officer_title: positionId ? "" : title,
          term: termId,
          ends_on: endsOn,
        }),
      });
    },

    /**
     * Ends an officer's seat. They stay a member, and the seat stays on their record.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param membershipId - Membership UUID of the officer.
     * @returns The updated membership.
     */
    endOfficerSeat: async (idOrSlug: string, membershipId: string): Promise<Membership> => {
      return request<Membership>(`/api/v1/organizations/${idOrSlug}/remove-officer/`, {
        method: "POST",
        body: JSON.stringify({ membership_id: membershipId }),
      });
    },

    join: async (idOrSlug: string): Promise<Membership> => {
      return request<Membership>(`/api/v1/organizations/${idOrSlug}/join/`, { method: "POST" });
    },

    /**
     * Follows a club without joining it, or stops following it. Repeating either call is safe.
     *
     * @param idOrSlug - Club UUID or slug.
     * @param follow - True to follow, false to stop following.
     * @returns Whether the caller follows the club after the call.
     */
    follow: async (idOrSlug: string, follow: boolean): Promise<{ is_following: boolean }> => {
      return request<{ is_following: boolean }>(`/api/v1/organizations/${idOrSlug}/follow/`, {
        method: follow ? "POST" : "DELETE",
      });
    },

    leave: async (idOrSlug: string): Promise<Membership> => {
      return request<Membership>(`/api/v1/organizations/${idOrSlug}/leave/`, { method: "POST" });
    },

    update: async (idOrSlug: string, data: OrganizationUpdate): Promise<Organization> => {
      return request<Organization>(`/api/v1/organizations/${idOrSlug}/`, {
        method: "PATCH",
        body: JSON.stringify(data),
      });
    },

    /** A club's renewal position for the current term. Officers and staff only. */
    renewal: async (idOrSlug: string): Promise<ClubRenewalStatus> => {
      return request<ClubRenewalStatus>(`/api/v1/organizations/${idOrSlug}/renewal/`);
    },

    submitRenewal: async (idOrSlug: string): Promise<ClubRenewalStatus> => {
      return request<ClubRenewalStatus>(`/api/v1/organizations/${idOrSlug}/renewal/`, {
        method: "POST",
        body: JSON.stringify({ officers_confirmed: true }),
      });
    },

    archive: async (idOrSlug: string): Promise<Organization> => {
      return request<Organization>(`/api/v1/organizations/${idOrSlug}/archive/`, {
        method: "POST",
      });
    },

    reactivate: async (idOrSlug: string): Promise<Organization> => {
      return request<Organization>(`/api/v1/organizations/${idOrSlug}/reactivate/`, {
        method: "POST",
      });
    },

    updateMemberStatus: async (
      idOrSlug: string,
      action: "approve" | "decline" | "remove" | "restore",
      payload: { userId?: string; membershipId?: string },
    ): Promise<Membership> => {
      const actionMap: Record<string, string> = {
        approve: "approve-membership",
        decline: "decline-membership",
        remove: "remove-member",
        restore: "restore-membership",
      };
      const pathSuffix = actionMap[action] ?? action;
      return request<Membership>(`/api/v1/organizations/${idOrSlug}/${pathSuffix}/`, {
        method: "POST",
        body: JSON.stringify({
          user_id: payload.userId,
          membership_id: payload.membershipId,
        }),
      });
    },
  },

  /**
   * Club logo and cover uploads. Attach the returned asset with `organizations.update`.
   */
  clubApplications: {
    /** Applications the caller may read: their own, the ones they found, or all for staff. */
    list: async (status?: ClubApplicationStatus): Promise<PaginatedResponse<ClubApplication>> => {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      return request<PaginatedResponse<ClubApplication>>(`/api/v1/applications/${qs}`);
    },

    get: async (id: string): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/`);
    },

    create: async (data: ClubApplicationWrite): Promise<ClubApplication> => {
      return request<ClubApplication>("/api/v1/applications/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    update: async (id: string, data: Partial<ClubApplicationWrite>): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/`, {
        method: "PATCH",
        body: JSON.stringify(data),
      });
    },

    addFounder: async (id: string, email: string): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/founders/`, {
        method: "POST",
        body: JSON.stringify({ email }),
      });
    },

    confirm: async (id: string): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/confirm/`, { method: "POST" });
    },

    submit: async (id: string): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/submit/`, { method: "POST" });
    },

    review: async (id: string, data: ClubApplicationReview): Promise<ClubApplication> => {
      return request<ClubApplication>(`/api/v1/applications/${id}/review/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },
  },

  clubRenewals: {
    /** Renewals with the given status, awaiting review by default. Staff only. */
    list: async (
      status: ClubRenewal["status"] = "submitted",
    ): Promise<PaginatedResponse<ClubRenewal>> => {
      return request<PaginatedResponse<ClubRenewal>>(
        `/api/v1/renewals/?status=${encodeURIComponent(status)}`,
      );
    },

    review: async (id: string, data: ClubRenewalReview): Promise<ClubRenewal> => {
      return request<ClubRenewal>(`/api/v1/renewals/${id}/review/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },
  },

  /** Bringing data over from another system with CSV or XLSX files. Campus staff only. */
  imports: {
    /** Imports, newest first. */
    list: async (page: number): Promise<PaginatedResponse<ImportBatch>> => {
      return request<PaginatedResponse<ImportBatch>>(`/api/v1/imports/?page=${page}`);
    },

    get: async (id: string): Promise<ImportBatch> => {
      return request<ImportBatch>(`/api/v1/imports/${encodeURIComponent(id)}/`);
    },

    /** The kinds of file with their fields, the systems used before and the enabled sign-ins. */
    choices: async (): Promise<ImportChoices> => {
      return request<ImportChoices>("/api/v1/imports/choices/");
    },

    /** Uploads a file. The background worker then reads its columns. */
    create: async (form: FormData): Promise<ImportBatch> => {
      return request<ImportBatch>("/api/v1/imports/", { method: "POST", body: form });
    },

    /** Saves which column is which field and starts the check of the rows. */
    setMapping: async (id: string, mapping: Record<string, string>): Promise<ImportBatch> => {
      return request<ImportBatch>(`/api/v1/imports/${id}/mapping/`, {
        method: "PUT",
        body: JSON.stringify({ mapping }),
      });
    },

    /**
     * Imports the checked rows. `validatedAt` is the value of the import that staff reviewed, and
     * the server refuses when the rows were checked again since.
     */
    apply: async (id: string, validatedAt: string | null): Promise<ImportBatch> => {
      return request<ImportBatch>(`/api/v1/imports/${id}/apply/`, {
        method: "POST",
        body: JSON.stringify({ validated_at: validatedAt }),
      });
    },

    /**
     * Starts another step. `reread` tries to read a file again, and `cancel` ends an import that is
     * not being applied and deletes its file.
     */
    act: async (id: string, action: "reread" | "cancel"): Promise<ImportBatch> => {
      return request<ImportBatch>(`/api/v1/imports/${id}/${action}/`, { method: "POST" });
    },

    /** Rows in the order of the file, 50 at a time. */
    rows: async (
      id: string,
      { filter, page }: { filter: ImportRowFilter | null; page: number },
    ): Promise<PaginatedResponse<ImportRow>> => {
      const query = new URLSearchParams({ page: String(page) });
      if (filter === "remarks" || filter === "waiting") query.set(filter, "true");
      else if (filter) query.set("action", filter);
      return request<PaginatedResponse<ImportRow>>(
        `/api/v1/imports/${id}/rows/?${query.toString()}`,
      );
    },

    /** Officer seats from every import that wait for a decision. */
    seats: async (page: number): Promise<PaginatedResponse<ImportedSeat>> => {
      return request<PaginatedResponse<ImportedSeat>>(`/api/v1/imports/seats/?page=${page}`);
    },

    /** Approves or declines up to 200 seats and returns them as they are now. */
    decideSeats: async (decision: ImportSeatDecision): Promise<ImportedSeat[]> => {
      return request<ImportedSeat[]>("/api/v1/imports/seats/decide/", {
        method: "POST",
        body: JSON.stringify(decision),
      });
    },
  },

  media: {
    upload: async (form: FormData): Promise<MediaAsset> => {
      return request<MediaAsset>("/api/v1/media/", { method: "POST", body: form });
    },
  },

  /**
   * Campus Events and Attendee endpoints.
   */
  /** Repeating events. Each date is an ordinary event; the series holds the rule and details. */
  eventSeries: {
    /** Creates a repeating event. Its dates start as drafts until the series is published. */
    create: async (data: EventSeriesWrite): Promise<EventSeries> => {
      return request<EventSeries>("/api/v1/event-series/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    /** Publishes every upcoming draft date of a series and tells members once. Managers only. */
    publish: async (id: string): Promise<EventSeries> => {
      return request<EventSeries>(`/api/v1/event-series/${id}/publish/`, { method: "POST" });
    },

    /**
     * Cancels one date, this date and the ones after it, or the whole series. `occurrenceId` is the
     * date the change starts from; leave it out for `all`.
     */
    cancel: async (
      id: string,
      scope: EventSeriesScope,
      occurrenceId?: string,
    ): Promise<EventSeries> => {
      const params = new URLSearchParams({ scope });
      if (occurrenceId) params.set("occurrence", occurrenceId);
      return request<EventSeries>(`/api/v1/event-series/${id}/cancel/?${params.toString()}`, {
        method: "POST",
      });
    },

    /**
     * Changes one date of a repeating event (`scope` "this", with `occurrenceId` the date), or the
     * shared details of every upcoming date (`scope` "all"). Only the hosting club's officers may.
     *
     * @param id - Series UUID.
     * @param scope - "this" for one date, "all" for every upcoming date.
     * @param occurrenceId - The date's event UUID, for "this"; null for "all".
     * @param data - The fields to change, as the scope accepts them.
     * @returns The date for "this", or the series for "all".
     */
    update: async (
      id: string,
      scope: "this" | "all",
      occurrenceId: string | null,
      data: EventSeriesUpdate,
    ): Promise<CampusEvent | EventSeries> => {
      const params = new URLSearchParams({ scope });
      if (occurrenceId) params.set("occurrence", occurrenceId);
      return request<CampusEvent | EventSeries>(
        `/api/v1/event-series/${id}/?${params.toString()}`,
        { method: "PATCH", body: JSON.stringify(data) },
      );
    },
  },

  events: {
    list: async (params?: {
      page?: number;
      tab?: "upcoming" | "mine" | "past";
      category?: EventCategory;
      audience?: EventAudience;
      context?: string;
      organization?: string;
      /** Search, This week, Following and Interested, as built by `eventDiscoveryQuery`. */
      discovery?: EventDiscoveryQuery;
      /** Only events with this status. Officers' lists otherwise include drafts. */
      status?: EventStatus;
      /** Sort order. The default follows the tab. */
      ordering?: "starts_at" | "-starts_at";
      signal?: AbortSignal;
    }): Promise<PaginatedResponse<CampusEvent>> => {
      const query = new URLSearchParams();
      if (params?.page) query.set("page", String(params.page));
      if (params?.tab) query.set("tab", params.tab);
      if (params?.category) query.set("category", params.category);
      if (params?.audience) query.set("audience", params.audience);
      if (params?.context) query.set("context", params.context);
      if (params?.organization) query.set("organization", params.organization);
      if (params?.status) query.set("status", params.status);
      if (params?.ordering) query.set("ordering", params.ordering);
      eventDiscoveryParams(params?.discovery ?? {}).forEach((value, key) => {
        query.set(key, value);
      });
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<PaginatedResponse<CampusEvent>>(`/api/v1/events/${qs}`, {
        signal: params?.signal,
      });
    },

    /**
     * Marks an event as interested, or clears the mark. This is a bookmark, not an RSVP.
     *
     * @param id - Event UUID.
     * @param interested - True to mark, false to clear.
     * @returns Whether the caller marked the event interested after the call.
     */
    setInterest: async (id: string, interested: boolean): Promise<{ is_interested: boolean }> => {
      return request<{ is_interested: boolean }>(`/api/v1/events/${id}/interest/`, {
        method: interested ? "POST" : "DELETE",
      });
    },

    /**
     * The signed-in student's feedback on an event: whether they can still send it, and what they
     * sent. Only a student who checked in can send feedback, for 14 days after the event ends.
     *
     * @param id - Event UUID.
     * @returns The feedback state for the caller.
     */
    feedback: async (id: string): Promise<EventFeedbackState> => {
      return request<EventFeedbackState>(`/api/v1/events/${id}/feedback/`);
    },

    /**
     * Sends or changes the signed-in student's rating and comment on an event.
     *
     * @param id - Event UUID.
     * @param data - A whole rating from 1 to 5, and a comment of up to 500 characters.
     * @returns The feedback state after the save.
     */
    saveFeedback: async (
      id: string,
      data: { rating: number; comment: string },
    ): Promise<EventFeedbackState> => {
      return request<EventFeedbackState>(`/api/v1/events/${id}/feedback/`, {
        method: "PUT",
        body: JSON.stringify(data),
      });
    },

    /**
     * The feedback summary, without names, for the officers and staff of an event. Officers see
     * the results only once five people have answered; before that the summary holds counts only.
     * The server refuses until the event has ended.
     *
     * @param id - Event UUID.
     * @returns The summary. Managers only.
     */
    feedbackSummary: async (id: string): Promise<EventFeedbackSummary> => {
      return request<EventFeedbackSummary>(`/api/v1/events/${id}/feedback-summary/`);
    },

    getDetail: async (id: string, context?: string): Promise<CampusEvent> => {
      const query = new URLSearchParams();
      if (context) query.set("context", context);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return request<CampusEvent>(`/api/v1/events/${id}/${qs}`);
    },

    create: async (data: EventWrite): Promise<CampusEvent> => {
      return request<CampusEvent>("/api/v1/events/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    /**
     * Registrations for the event in queue order, optionally filtered to one status. Managers only.
     */
    getRegistrations: async (id: string, status?: RegistrationStatus): Promise<Registration[]> => {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      return request<Registration[]>(`/api/v1/events/${id}/registrations/${qs}`);
    },

    getAttendances: async (id: string): Promise<Attendance[]> => {
      return request<Attendance[]>(`/api/v1/events/${id}/attendances/`);
    },

    /**
     * Registers the signed-in student for the event. When the event asks questions, send `answers`
     * keyed by question id; without them the request has no body, as before.
     *
     * @param id - Event UUID.
     * @param answers - Answers to the event's questions, when it asks any.
     * @returns The registration, which is a waitlist entry when the event is full.
     */
    rsvp: async (id: string, answers?: Record<string, unknown>): Promise<Registration> => {
      return request<Registration>(`/api/v1/events/${id}/rsvp/`, {
        method: "POST",
        ...(answers ? { body: JSON.stringify({ answers }) } : {}),
      });
    },

    cancelRsvp: async (id: string): Promise<Registration> => {
      return request<Registration>(`/api/v1/events/${id}/cancel-rsvp/`, { method: "POST" });
    },

    /**
     * Claim the spot offered from the waitlist. Fails with a 400 when there is no open offer or it
     * has expired.
     */
    claimOffer: async (id: string): Promise<Registration> => {
      return request<Registration>(`/api/v1/events/${id}/claim-offer/`, { method: "POST" });
    },

    /**
     * Check the signed-in attendee in with the event PIN or the room code on the officer's screen.
     */
    selfCheckIn: async (
      id: string,
      credential: { pin: string } | { code: string },
    ): Promise<Attendance> => {
      return request<Attendance>(`/api/v1/events/${id}/self-check-in/`, {
        method: "POST",
        body: JSON.stringify(credential),
      });
    },

    /** The room code, PIN and seconds left on it, for an officer presenting check-in. */
    checkinDisplay: async (id: string): Promise<CheckInDisplay> => {
      return request<CheckInDisplay>(`/api/v1/events/${id}/checkin-display/`);
    },

    /** The signed pass the signed-in attendee shows at the door. */
    myPass: async (id: string): Promise<AttendeePass> => {
      return request<AttendeePass>(`/api/v1/events/${id}/pass/`);
    },

    managerCheckIn: async (
      id: string,
      payload: { pin?: string; pass_token?: string; registration_id?: string; user_id?: string },
    ): Promise<Attendance> => {
      return request<Attendance>(`/api/v1/events/${id}/check-in/`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },

    /**
     * Removes another person's registration, waitlist place or open offer. Managers only.
     */
    removeRegistration: async (id: string, registrationId: string): Promise<Registration> => {
      return request<Registration>(`/api/v1/events/${id}/remove-registration/`, {
        method: "POST",
        body: JSON.stringify({ registration_id: registrationId }),
      });
    },

    rotatePin: async (id: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/rotate-pin/`, { method: "POST" });
    },

    /**
     * Changes an event's details or its cover image. Send `cover_id` to attach an uploaded event
     * cover, or null to remove the current one. Only the hosting club's officers may change the
     * cover, and a cancelled event cannot be changed.
     *
     * @param id - Event UUID.
     * @param data - The fields to change.
     * @returns The event as the caller now sees it.
     */
    update: async (id: string, data: EventUpdate): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/`, {
        method: "PATCH",
        body: JSON.stringify(data),
      });
    },

    publish: async (id: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/publish/`, { method: "POST" });
    },

    /** Takes an event waiting for review back to draft, so its officers can change and resend it. */
    withdraw: async (id: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/withdraw/`, { method: "POST" });
    },

    cancel: async (id: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/cancel/`, { method: "POST" });
    },

    /** Events waiting for staff review, longest unchanged first. Campus staff only. */
    reviewQueue: async (): Promise<EventReviewQueueItem[]> => {
      return request<EventReviewQueueItem[]>("/api/v1/events/review-queue/");
    },

    /** Approves an event waiting for review, or sends it back to its officers. Campus staff only. */
    review: async (id: string, body: EventReviewRequest): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/review/`, {
        method: "POST",
        body: JSON.stringify(body),
      });
    },

    /** Adds an active club as co-host of an event. The hosting club's officers and staff only. */
    addCoHost: async (id: string, organizationId: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/co-hosts/`, {
        method: "POST",
        body: JSON.stringify({ organization: organizationId }),
      });
    },

    /** Removes a co-hosting club from an event. The hosting club's officers and staff only. */
    removeCoHost: async (id: string, organizationId: string): Promise<CampusEvent> => {
      return request<CampusEvent>(`/api/v1/events/${id}/co-hosts/`, {
        method: "DELETE",
        body: JSON.stringify({ organization: organizationId }),
      });
    },

    voidAttendance: async (
      id: string,
      payload: {
        registration_id?: string;
        registrationId?: string;
        user_id?: string;
        userId?: string;
        attendance_id?: string;
        attendanceId?: string;
      },
    ): Promise<unknown> => {
      return request<unknown>(`/api/v1/events/${id}/void-attendance/`, {
        method: "POST",
        body: JSON.stringify({
          registration_id: payload.registration_id ?? payload.registrationId,
          user_id: payload.user_id ?? payload.userId,
          attendance_id: payload.attendance_id ?? payload.attendanceId,
        }),
      });
    },

    restoreAttendance: async (
      id: string,
      payload: {
        registration_id?: string;
        registrationId?: string;
        user_id?: string;
        userId?: string;
        attendance_id?: string;
        attendanceId?: string;
      },
    ): Promise<unknown> => {
      return request<unknown>(`/api/v1/events/${id}/restore-attendance/`, {
        method: "POST",
        body: JSON.stringify({
          registration_id: payload.registration_id ?? payload.registrationId,
          user_id: payload.user_id ?? payload.userId,
          attendance_id: payload.attendance_id ?? payload.attendanceId,
        }),
      });
    },
  },

  /**
   * Personal involvement portfolio endpoints.
   */
  involvement: {
    get: async (): Promise<MyInvolvementData> => {
      return request<MyInvolvementData>("/api/v1/me/involvement/");
    },
  },

  /**
   * External calendar feed link endpoints.
   */
  calendar: {
    /** Reads the active link, with its URL only when the server can show it again. */
    getToken: async (): Promise<CalendarTokenResponse> => {
      return request<CalendarTokenResponse>("/api/v1/me/calendar-token/");
    },
    /** Creates a new link. The previous link stops working. */
    rotateToken: async (): Promise<CalendarTokenResponse> => {
      return request<CalendarTokenResponse>("/api/v1/me/calendar-token/", { method: "POST" });
    },
    /** Turns the active link off without creating a new one. */
    revokeToken: async (): Promise<CalendarTokenResponse> => {
      return request<CalendarTokenResponse>("/api/v1/me/calendar-token/revoke/", {
        method: "POST",
      });
    },
  },

  /**
   * Analytics reports: the campus report for staff, and one organization's report for its staff
   * and officers. Dates are campus calendar days.
   */
  reports: {
    campus: async (range: ReportRange): Promise<CampusReport> => {
      return request<CampusReport>(`/api/v1/reports/campus/?${reportQuery(range)}`);
    },
    organization: async (
      organizationId: string,
      range: ReportRange,
    ): Promise<OrganizationReport> => {
      return request<OrganizationReport>(
        `/api/v1/reports/organizations/${organizationId}/?${reportQuery(range)}`,
      );
    },
  },

  /**
   * Member reports of updates, events and clubs, and the campus staff queue that handles them.
   */
  contentReports: {
    /** Files a report. An item the member cannot see answers 404, the same as a missing one. */
    file: async (data: ContentReportCreate): Promise<ContentReport> => {
      return request<ContentReport>("/api/v1/content-reports/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    /** Items with open reports, for campus staff. */
    queue: async (): Promise<ContentReportQueueItem[]> => {
      return request<ContentReportQueueItem[]>("/api/v1/content-reports/");
    },

    /** Resolves every open report on the item of one report. Campus staff only. */
    resolve: async (
      reportId: string,
      data: ContentReportResolve,
    ): Promise<ContentReportResolved> => {
      return request<ContentReportResolved>(`/api/v1/content-reports/${reportId}/resolve/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },
  },

  /**
   * The setup page of campus staff: health checks and the first-run checklist.
   */
  setup: {
    /** Runs the checks that need no request to another system. */
    health: async (): Promise<SetupHealth> => {
      return request<SetupHealth>("/api/v1/staff/setup/");
    },

    /** Asks the background worker to test the connections. Refused within 5 minutes of the last. */
    runNetworkChecks: async (): Promise<SetupNetworkRun> => {
      return request<SetupNetworkRun>("/api/v1/staff/setup/network-checks/", { method: "POST" });
    },

    /** Marks a manual checklist item as done. */
    acknowledge: async (data: SetupAcknowledge): Promise<void> => {
      return request<void>("/api/v1/staff/setup/acknowledge/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    /** Takes the mark on a manual checklist item back. */
    unacknowledge: async (key: string): Promise<void> => {
      return request<void>(`/api/v1/staff/setup/acknowledge/${encodeURIComponent(key)}/`, {
        method: "DELETE",
      });
    },

    /** Sends a test email to the signed-in staff member. */
    sendTestEmail: async (): Promise<void> => {
      return request<void>("/api/v1/staff/setup/test-email/", { method: "POST" });
    },
  },

  /**
   * Academic terms, used to offer the "This term" report preset.
   */
  terms: {
    list: async (): Promise<Term[]> => {
      return request<Term[]>("/api/v1/terms/");
    },
  },

  /**
   * The student's involvement record and its share links. The public read goes without a session.
   */
  record: {
    /** Reads the signed-in student's own record. */
    get: async (): Promise<InvolvementRecord> => {
      return request<InvolvementRecord>("/api/v1/me/record/");
    },
    /** Lists the student's live share links. The tokens are not included. */
    listShares: async (): Promise<RecordShare[]> => {
      return request<RecordShare[]>("/api/v1/me/record/shares/");
    },
    /** Creates a share link. The response carries its token once, in `path`. */
    createShare: async (body: RecordShareCreate): Promise<RecordShareCreated> => {
      return request<RecordShareCreated>("/api/v1/me/record/shares/", {
        method: "POST",
        body: JSON.stringify(body),
      });
    },
    /** Turns a share link off. Turning off a link that is already off is harmless. */
    revokeShare: async (shareId: string): Promise<void> => {
      await request<void>(`/api/v1/me/record/shares/${encodeURIComponent(shareId)}/revoke/`, {
        method: "POST",
      });
    },
    /** Reads a shared record by its token. Unknown, expired and revoked links all reject with 404. */
    getPublic: async (token: string): Promise<PublicInvolvementRecord> => {
      return request<PublicInvolvementRecord>(`/api/v1/record/${encodeURIComponent(token)}/`);
    },
  },

  /**
   * Course space attendance summaries for officers of a course space.
   */
  courses: {
    attendanceSummary: async (courseId: string): Promise<CourseAttendanceSummary[]> => {
      return request<CourseAttendanceSummary[]>(`/api/v1/courses/${courseId}/attendance-summary/`);
    },
  },

  /**
   * Course-peer club recommendations for the signed-in learner.
   */
  recommendations: {
    list: async (): Promise<Recommendation[]> => {
      return request<Recommendation[]>("/api/v1/me/recommendations/");
    },
  },

  /**
   * Privacy and course-signal preferences for the signed-in learner.
   */
  preferences: {
    get: async (): Promise<UserPreferences> => {
      return request<UserPreferences>("/api/v1/me/preferences/");
    },
    update: async (data: Partial<UserPreferences>): Promise<UserPreferences> => {
      return request<UserPreferences>("/api/v1/me/preferences/", {
        method: "PATCH",
        body: JSON.stringify(data),
      });
    },
  },

  /**
   * In-app notification inbox and per-kind channel preferences for the signed-in learner.
   */
  notifications: {
    list: async (
      options: { unreadOnly?: boolean } = {},
    ): Promise<PaginatedResponse<AppNotification>> => {
      const qs = options.unreadOnly ? "?unread=1" : "";
      return request<PaginatedResponse<AppNotification>>(`/api/v1/me/notifications/${qs}`);
    },
    /** Marks the given notification ids as read, or every unread one when `target` is "all". */
    markRead: async (target: { ids: string[] } | "all"): Promise<{ updated: number }> => {
      const body = target === "all" ? { all: true } : { ids: target.ids };
      return request<{ updated: number }>("/api/v1/me/notifications/read/", {
        method: "POST",
        body: JSON.stringify(body),
      });
    },
    preferences: {
      get: async (): Promise<NotificationPreferencesResponse> => {
        return request<NotificationPreferencesResponse>("/api/v1/me/notification-preferences/");
      },
      update: async (
        preferences: NotificationPreferenceChange[],
      ): Promise<NotificationPreferencesResponse> => {
        return request<NotificationPreferencesResponse>("/api/v1/me/notification-preferences/", {
          method: "PATCH",
          body: JSON.stringify({ preferences }),
        });
      },
    },
  },

  /**
   * Web Push for this device. The server stores the subscription; the browser keeps the key pair.
   */
  push: {
    config: async (): Promise<PushConfig> => {
      return request<PushConfig>("/api/v1/me/push-subscriptions/");
    },
    subscribe: async (subscription: DeviceSubscription): Promise<void> => {
      await request<void>("/api/v1/me/push-subscriptions/", {
        method: "POST",
        body: JSON.stringify(subscription),
      });
    },
    unsubscribe: async (endpoint: string): Promise<void> => {
      await request<void>("/api/v1/me/push-subscriptions/", {
        method: "DELETE",
        body: JSON.stringify({ endpoint }),
      });
    },
    /**
     * Whether an endpoint is one of this learner's own devices. POST keeps the endpoint out of the
     * URL and the access logs.
     */
    isOwnDevice: async (endpoint: string): Promise<boolean> => {
      const status = await request<PushStatus>("/api/v1/me/push-subscriptions/check/", {
        method: "POST",
        body: JSON.stringify({ endpoint }),
      });
      return status.subscribed;
    },
  },

  /**
   * Self-service account deletion (tombstone erasure).
   */
  account: {
    deleteAccount: async (confirmation: string): Promise<UserAccountDeleteResponse> => {
      return request<UserAccountDeleteResponse>("/api/v1/me/delete/", {
        method: "POST",
        body: JSON.stringify({ confirmation }),
      });
    },
  },

  /**
   * What Engage mirrors from the LMS about the signed-in learner.
   * The UI hides this section on 404, so an older backend without the endpoint shows nothing.
   */
  courseData: {
    get: async (): Promise<CourseDataCourse[]> => {
      return request<CourseDataCourse[]>("/api/v1/me/course-data/");
    },
  },

  /**
   * LTI Deep Linking picker endpoints. The session id comes from the launch redirect.
   */
  deepLinks: {
    get: async (sessionId: string): Promise<DeepLinkSession> => {
      return request<DeepLinkSession>(`/api/v1/deep-links/${sessionId}/`);
    },
    candidates: async (
      sessionId: string,
      params: { type: "org" | "event"; search?: string; page?: number },
    ): Promise<PaginatedResponse<DeepLinkCandidate>> => {
      const query = new URLSearchParams({ type: params.type });
      if (params.search) query.set("search", params.search);
      if (params.page) query.set("page", String(params.page));
      return request<PaginatedResponse<DeepLinkCandidate>>(
        `/api/v1/deep-links/${sessionId}/candidates/?${query.toString()}`,
      );
    },
    respond: async (
      sessionId: string,
      data: DeepLinkRespondRequest,
    ): Promise<DeepLinkRespondResponse> => {
      return request<DeepLinkRespondResponse>(`/api/v1/deep-links/${sessionId}/respond/`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    },
  },
};
