/**
 * Domain types and interfaces for the Engage frontend application.
 *
 * Types strictly align with the Django REST Framework models and serializers
 * under service/src/engage/api/serializers.py and api.gen.ts. Choice values are aliases of the
 * generated schema enums, so a backend change to a choice fails `tsc` instead of drifting.
 */

import type { components } from "./api.gen";

/**
 * Why a launched course's own pages are still closed to the student: the course list from the LMS
 * is on its way (`waiting`), or it did not add them (`unavailable`).
 */
export type CourseAccess = "waiting" | "unavailable";

/**
 * LTI course context attached to an authenticated session.
 */
export interface UserContext {
  /** Context primary identifier. */
  id: string;
  /** Human-readable title of the course context. */
  title: string;
  /** Short label or course code (e.g. CS101). */
  label: string;
  /** ISO timestamp if elevated instructor grant is active, otherwise null. */
  elevated_until: string | null;
  /** Course space of this context's course, present only when the viewer can see it (plan 6.7). */
  course_space?: CourseSpaceLink | null;
  /** Set while the student is not in the course yet. Null once they are. */
  course_access?: CourseAccess | null;
  /** Safe LMS return URL from launch_presentation, when present. */
  return_url?: string | null;
}

/**
 * Authenticated user profile returned by the auth/me endpoint.
 */
export interface UserMe {
  /** Unique UUID identifier of the user account. */
  id: string;
  /** Primary campus email address. */
  email: string | null;
  /** Public display name or campus nickname. */
  display_name: string;
  /** Whether the user has campus administrator privileges. */
  is_staff: boolean;
  /** ISO 8601 account creation timestamp. */
  date_joined: string;
  /** Active LTI Course Context ID if launched inside LMS iframe. */
  context_id?: string | null;
  /** Active LTI Course Title if launched inside LMS iframe. */
  context_title?: string | null;
  /** List of all active course launch contexts for the current session. */
  contexts?: UserContext[];
  /**
   * Clubs where the viewer is an active officer. The Manage menu, the event form and the route
   * guard all read this one list, so they agree on who may schedule events.
   */
  manages_organizations?: ManagedOrganization[];
  /** Whether this user may start a club application under the campus setting. */
  can_start_club?: boolean;
}

/**
 * A club the signed-in user runs as an active officer, listed on auth/me.
 */
export interface ManagedOrganization {
  /** Organization UUID. */
  id: string;
  /** URL slug. */
  slug: string;
  /** Display name. */
  name: string;
}

/**
 * External OAuth2 / LMS login provider.
 */
export interface LoginProvider {
  /** Provider UUID. */
  id: string;
  /** Provider human-friendly name (e.g. "OpenEdX LMS"). */
  name: string;
  /** Provider kind identifier (e.g. "openedx"). */
  kind: string;
}

/**
 * A fictional demo person the sign-in page can become. Only served in demo mode.
 */
export interface DemoPersona {
  /** Key the sign-in request names, such as "student". */
  key: string;
  /** Display name of the seeded account. */
  name: string;
}

/**
 * Organization category classifications (backend Organization.Category).
 */
export type OrganizationCategory = components["schemas"]["OrganizationCategoryEnum"];

/**
 * Organization visibility policy.
 */
export type OrganizationVisibility = components["schemas"]["VisibilityEnum"];

/**
 * Organization lifecycle status.
 */
export type OrganizationStatus = components["schemas"]["OrganizationStatusEnum"];

/**
 * Organization membership entry policy (backend Organization.MembershipPolicy).
 */
export type OrganizationMembershipPolicy = components["schemas"]["MembershipPolicyEnum"];

/**
 * Compact summary representation for nested organization references.
 */
export interface OrganizationShort {
  id: string;
  slug: string;
  name: string;
  category: OrganizationCategory;
  logo_url: string;
  /** Club, or system-owned course space (plan 6.7). */
  kind?: OrganizationKind;
}

/**
 * Organization record matching OrganizationDetailSerializer and OrganizationListSerializer.
 */
export interface Organization {
  /** Unique UUID identifier. */
  id: string;
  /** URL-friendly slug identifier. */
  slug: string;
  /** Official organization name. */
  name: string;
  /** Brief one-line pitch or tagline. */
  tagline: string;
  /** Category classification. */
  category: OrganizationCategory;
  /** Club, or system-owned course space (plan 6.7). */
  kind?: OrganizationKind;
  /** The synced course behind a course space, null otherwise (plan 6.7). */
  course?: CourseSummary | null;
  /** The site-wide LMS group (Moodle cohort) behind a cohort space, null otherwise (plan 7.8). */
  site_group?: SiteGroupSummary | null;
  /** CDN URL to square organization badge logo. */
  logo_url: string;
  /** CDN URL to wide cover banner image. */
  cover_image_url?: string;
  /** Alt text for the logo; the club name when the logo has none of its own. */
  logo_alt_text?: string;
  /** Alt text for the cover banner; empty when there is no cover. */
  cover_alt_text?: string;
  /** Detailed rich-text description or markdown overview. */
  description?: string;
  /** Official officer contact email. */
  contact_email?: string;
  /** External website or social link. */
  website_url?: string;
  /** When the club meets, in plain words. Empty when the club has not said. */
  meeting_info?: string;
  /** Up to three links the club shows on its profile. */
  links?: ClubLink[];
  /** Members-only group chat link. Null for everyone who is not an active member, officer or staff. */
  member_chat_url?: string | null;
  /** Visibility status in directory. */
  visibility?: OrganizationVisibility;
  /** Membership intake policy. */
  membership_policy?: OrganizationMembershipPolicy;
  /** Lifecycle status. */
  status?: OrganizationStatus;
  /** Total count of active enrolled members. */
  member_count: number;
  /** Whether current authenticated user is an active member. */
  is_member?: boolean;
  /** Whether current authenticated user is an officer with edit rights. */
  is_officer?: boolean;
  /** Whether current authenticated user has administrative management privileges. */
  can_manage?: boolean;
  /** Whether the viewer may appoint officers and end their seats. The server decides. */
  can_appoint_officers?: boolean;
  /** Only staff can appoint, because the club's primary contact seat is vacant. Managers only. */
  needs_primary_contact?: boolean;
  /** Current user's membership state in this organization. */
  membership_status?: string | null;
  /** Whether the signed-in student follows this club without being a member. */
  is_following?: boolean;
  /** ISO 8601 timestamp of creation. */
  created_at?: string;
  /** ISO 8601 timestamp of last update. */
  updated_at?: string;
}

/**
 * Membership role classifications.
 */
export type MembershipRole = components["schemas"]["RoleEnum"];

/**
 * Membership state lifecycle.
 */
export type MembershipState = components["schemas"]["StateEnum"];

/**
 * Membership record within an organization matching MembershipSerializer.
 */
export interface Membership {
  id: string;
  organization: OrganizationShort;
  user: UserMe;
  role: MembershipRole;
  state: MembershipState;
  officer_title?: string;
  /** The day the person joined (YYYY-MM-DD). Null for a request that waits. */
  joined_on: string | null;
  created_at: string;
}

/**
 * Public roster member item returned to regular students.
 */
/** An update a club or course space posted for its members, as the API returns it. */
export type Announcement = components["schemas"]["Announcement"];

/** Fields that post an announcement. */
export type AnnouncementWrite = components["schemas"]["AnnouncementWrite"];

/** Who an update is for: every member, or officers only. */
export type AnnouncementAudience = components["schemas"]["AnnouncementAudienceEnum"];

/** An officer position of a club, with its handover notes, as the API returns it. */
export type OfficerPosition = components["schemas"]["OfficerPosition"];

/** Fields that add an officer position. Only campus staff may add one. */
export type OfficerPositionWrite = components["schemas"]["OfficerPositionWrite"];

/** Fields that change an officer position. Every field is optional. */
export type OfficerPositionEdit = components["schemas"]["PatchedOfficerPositionEdit"];

/** The seat an appointment gives: a club position or a title, with an optional term and last day. */
export interface OfficerAppointment {
  /** The club position to fill, or null for a seat with only a title. */
  positionId: string | null;
  /** Title for a seat without a position. Ignored when a position is chosen. */
  title: string;
  /** The academic term the seat belongs to, or null for none. */
  termId: string | null;
  /** Last day (YYYY-MM-DD), or null to end with the term, or never when there is no term. */
  endsOn: string | null;
}

/** Fields that an author may change after posting. The audience is fixed at posting. */
export interface AnnouncementEdit {
  /** New title, if it changes. */
  title?: string;
  /** New body, if it changes. */
  body?: string;
}

export interface PublicMember {
  id: string;
  user_id?: string;
  display_name?: string;
  role: MembershipRole;
  officer_title?: string;
  /** Last day of the officer's seat, or null when the seat has no end. Date only (YYYY-MM-DD). */
  term_ends_on?: string | null;
  /** False while nobody has used an imported account. Only the club's managers receive this. */
  has_signed_in?: boolean;
  created_at: string;
  state?: MembershipState;
  user?: UserMe;
  organization?: OrganizationShort;
}

/**
 * Campus event category classifications (backend Event.Category).
 */
export type EventCategory = components["schemas"]["EventCategoryEnum"];

/**
 * Event publication status.
 */
export type EventStatus = components["schemas"]["EventStatusEnum"];

/**
 * Event audience restriction level (backend Event.Audience).
 */
export type EventAudience = components["schemas"]["AudienceEnum"];

/**
 * Waitlist promotion mode: `auto` seats the next person, `offer` holds the spot for them to claim.
 */
export type WaitlistMode = components["schemas"]["WaitlistModeEnum"];

/**
 * A viewer's registration status: `registered`, `cancelled`, `waitlisted` or `offered`.
 */
export type RegistrationStatus = components["schemas"]["RegistrationStatusEnum"];

/** Whether an event or an attendance was recorded in Engage or imported from another system. */
export type RecordSource = components["schemas"]["RecordSourceEnum"];

/**
 * Campus event matching EventDetailSerializer and EventListSerializer.
 */
export interface CampusEvent {
  /** Unique UUID identifier. */
  id: string;
  /** Hosting organization summary. */
  organization: OrganizationShort;
  /** URL of the event's cover image, or null when the event has none. */
  cover_url?: string | null;
  /** Event title. */
  title: string;
  /** Detailed description or agenda. */
  description: string;
  /** Category classification. */
  category: EventCategory;
  /** Lifecycle status. */
  status: EventStatus;
  /** Whether the event is history from another system. Detail only. */
  source?: RecordSource;
  /** Visibility audience constraint. */
  audience: EventAudience;
  /** ISO 8601 start timestamp. */
  starts_at: string;
  /** ISO 8601 end timestamp. */
  ends_at: string;
  /** Primary timezone string (e.g. UTC, America/New_York). */
  timezone: string;
  /** Physical room, building, or virtual link. */
  location: string;
  /** Maximum attendee capacity or null for unlimited. */
  capacity: number | null;
  /** Number of active RSVP registrations. */
  active_registrations_count: number;
  /** Whether people can join a waitlist when the event is full (list and detail). */
  waitlist_enabled: boolean;
  /** Number of people waiting on the waitlist (list and detail). */
  waitlist_count: number;
  /**
   * What happens when a spot opens: `auto` seats the next person, `offer` holds it for them to
   * claim. Detail only.
   */
  waitlist_mode?: WaitlistMode;
  /** Hours an offered spot stays claimable, 1 to 168. Detail only. */
  offer_hours?: number;
  /**
   * The viewer's 1-based place on the waitlist, or null when they are not waiting. Detail only.
   */
  waitlist_position?: number | null;
  /**
   * When the viewer's offered spot lapses, as an ISO 8601 instant, or null when they hold no
   * offer. Detail only.
   */
  offer_expires_at?: string | null;
  /** Remaining spots for capped events or null for unlimited. A full event has 0. */
  spots_left?: number | null;
  /**
   * Registration status of current authenticated user: `registered`, `cancelled`, `waitlisted`,
   * `offered`, or null when the viewer has no registration.
   */
  registration_status?: string | null;
  /** Whether the current authenticated user has an active RSVP. */
  is_registered?: boolean;
  /** Whether the signed-in student marked this event "Interested" (a bookmark, not an RSVP). */
  is_interested?: boolean;
  /** Whether the caller can manage the event (staff or org officer). */
  can_manage?: boolean;
  /** Numeric check-in PIN (CHECKIN_PIN_LENGTH digits) visible only to event officers. */
  checkin_pin?: string;
  /** ISO 8601 creation timestamp. */
  created_at?: string;
  /** The repeating series this date belongs to, or null for a one-off event (list and detail). */
  series?: EventSeriesRef | null;
  /** The RSVP questions in display order. Detail only; an empty array means none. */
  questions?: EventQuestion[];
  /** Whether the RSVP asks at least one question. List only. */
  has_questions?: boolean;
  /** Clubs that co-host the event, in the order they were added. Detail only. */
  co_hosts?: OrganizationShort[];
  /**
   * Whether the viewer runs the hosting club, or is staff. Only they may cancel the event or change
   * its co-hosts. Detail only.
   */
  is_host_manager?: boolean;
  /** The latest staff decision, for the people who run the event. Detail only; null if none. */
  latest_review?: EventReviewSummary | null;
  /** Whether the event has an online join link. Detail only; the link itself is shown after RSVP. */
  has_online_link?: boolean;
  /**
   * The online join link. Shown only to people registered for the event and to its managers, so
   * it is null for everyone else. Detail only.
   */
  online_url?: string | null;
  /** Plain-text notes on access and accommodations. Detail only. */
  accessibility_notes?: string;
  /** Whether food is provided at the event. */
  free_food?: boolean;
  /** The cover's asset id, for the people who run the event, so a copy can reuse it. Detail only. */
  cover_id?: string | null;
  /**
   * Whether this date of a series was changed on its own, so shared changes no longer reach it.
   * Detail only.
   */
  series_detached?: boolean;
}

/** The kinds of RSVP question, as the API names them. */
export type EventQuestionKind = components["schemas"]["Kind2aaEnum"];

/**
 * An RSVP question as attendees see it. `options` lists the choices of a single or multi choice
 * question and is empty for the other kinds. For an agreement, `label` is the checkbox text and
 * `help_text` is the agreement text. Answers never appear here.
 */
export interface EventQuestion {
  id: string;
  kind: EventQuestionKind;
  label: string;
  help_text: string;
  options: string[];
  required: boolean;
  sort: number;
}

/**
 * One attendee's answer to one question, as the officer roster shows it. `value` is text, a list
 * of chosen options, or `true` for an agreement.
 */
export interface RegistrationAnswer {
  question: string;
  label: string;
  kind: EventQuestionKind;
  value: unknown;
}

/**
 * Event attendee registration record. Roster rows also carry the answers the attendee gave; other
 * responses, including the attendee's own RSVP, leave `answers` out.
 */
export interface Registration {
  id: string;
  event: CampusEvent;
  user: UserMe;
  /** Seat or queue state; `waitlisted` and `offered` are not seats. */
  status: RegistrationStatus;
  /** ISO 8601 time the registration was made or the seat was taken. */
  registered_at: string;
  /** ISO 8601 time the person joined the waitlist, or null when they are not waiting. */
  waitlisted_at: string | null;
  /** The 1-based place of a waitlisted registration in queue order, or null otherwise. */
  waitlist_position: number | null;
  /** ISO 8601 deadline for claiming an offered spot, or null when there is no open offer. */
  offer_expires_at: string | null;
  /** Answers to the event's questions, in question order. Roster rows only. */
  answers?: RegistrationAnswer[];
}

/**
 * Room code, PIN and seconds left on the code, as an officer's check-in screen shows them.
 */
export type CheckInDisplay = components["schemas"]["CheckInDisplay"];

/**
 * Signed pass an attendee shows at the door. The token is what the QR code encodes.
 */
export type AttendeePass = components["schemas"]["AttendeePass"];

/**
 * Verified event attendance record.
 */
export interface Attendance {
  id: string;
  registration: Registration;
  checked_in_at: string;
  checked_in_by?: UserMe;
  is_voided: boolean;
  /** Engage did not verify an imported attendance, so nothing calls it a check-in. */
  source: RecordSource;
  created_at: string;
}

/**
 * Consolidated personal involvement portfolio.
 */
export interface MyInvolvementData {
  memberships: Membership[];
  registrations: Registration[];
  attendances: Attendance[];
}

/**
 * Paginated list response wrapper from Django REST Framework.
 */
export interface PaginatedResponse<T> {
  count: number;
  next?: string | null;
  previous?: string | null;
  results: T[];
}

/**
 * State of the student's calendar feed link. `token` and `feed_path` are null when the link is
 * inactive, or active but its URL cannot be shown again.
 */
export type CalendarTokenResponse = components["schemas"]["CalendarTokenResponse"];

/** One club row on an involvement record. `status` is "left" for a club the student has left. */
export type InvolvementClub = components["schemas"]["InvolvementClub"];

/** One checked-in club event on an involvement record. */
export type InvolvementEvent = components["schemas"]["InvolvementEvent"];

/** One earned badge on an involvement record. `image_url` is null when the badge has no image. */
export type InvolvementBadge = components["schemas"]["InvolvementBadge"];

/** One past officer seat on an involvement record, shown with the dates it was held. */
export type InvolvementOfficerRole = components["schemas"]["InvolvementOfficerRole"];

/** One term group on an involvement record. `id` and the dates are null for "Other". */
export type InvolvementTerm = components["schemas"]["InvolvementTerm"];

/** A student's involvement record, grouped by academic term. */
export type InvolvementRecord = components["schemas"]["InvolvementRecord"];

/** A shared record, with the day its link stops working. */
export type PublicInvolvementRecord = components["schemas"]["PublicInvolvementRecord"];

/** One club row on a shared record. A shared record has no club slug. */
export type PublicInvolvementClub = components["schemas"]["PublicInvolvementClub"];

/** One checked-in club event on a shared record. A shared record has no club slug. */
export type PublicInvolvementEvent = components["schemas"]["PublicInvolvementEvent"];

/** One past officer seat on a shared record. A shared record has no club slug. */
export type PublicInvolvementOfficerRole = components["schemas"]["PublicInvolvementOfficerRole"];

/** One term group on a shared record. Its rows match the student's own record, without slugs. */
export type PublicInvolvementTerm = components["schemas"]["PublicInvolvementTerm"];

/** A live record link. Its token is never listed. */
export type RecordShare = components["schemas"]["RecordShare"];

/** Request body for a new record link: how long it works, and whether it shows unlisted clubs. */
export type RecordShareCreate = components["schemas"]["RecordShareCreate"];

/** A new record link. Only the create call returns `path`, which carries the token. */
export type RecordShareCreated = components["schemas"]["RecordShareCreated"];

/** How long a new record link works, in days. */
export type RecordShareExpiry = components["schemas"]["ExpiresInDaysEnum"];

/**
 * Request body for creating an organization (backend OrganizationWriteSerializer).
 */
export type OrganizationWrite = components["schemas"]["OrganizationWrite"];

/**
 * A link on a club profile: a short name and an https address (backend ClubLink).
 */
export type ClubLink = components["schemas"]["ClubLink"];

/**
 * Body of `PATCH /api/v1/organizations/{id}/`. `logo_id` and `cover_id` attach an uploaded image,
 * or remove it when null.
 */
export type OrganizationUpdate = Partial<Organization> & {
  logo_id?: string | null;
  cover_id?: string | null;
};

/**
 * Uploaded club image, as returned by `POST /api/v1/media/`.
 */
export interface MediaAsset {
  /** Pass as `logo_id` or `cover_id` when saving the club. */
  id: string;
  /** Where the image is shown. */
  kind: "org_logo" | "org_cover" | "event_cover";
  /** Path the image is served from. */
  url: string;
  /** MIME type of the stored file. */
  content_type: string;
  /** Pixel width of the stored file. */
  width: number;
  /** Pixel height of the stored file. */
  height: number;
  /** Size of the stored file in bytes. */
  bytes: number;
  /** Description for screen readers; empty for logos. */
  alt_text: string;
  /** ISO 8601 timestamp of the upload. */
  created_at: string;
}

/**
 * Request body for creating an event. `status` is server-owned: new events always start as drafts.
 * `questions`, when sent, is saved with the event or the whole create is refused.
 */
export type EventWrite = Omit<components["schemas"]["EventCreate"], "status">;

/** A student's feedback on one event: whether they can still send it, and what they sent. */
export type EventFeedbackState = components["schemas"]["EventFeedbackState"];

/**
 * The feedback summary for officers, without names. Average, distribution and comments are null
 * until enough people have answered.
 */
export type EventFeedbackSummary = components["schemas"]["EventFeedbackSummary"];

/** One RSVP question in a create request: the fields an officer sends, with no id. */
export type EventQuestionWrite = components["schemas"]["EventQuestionWrite"];

/** A repeating event as its managers see it: the rule, the shared details and the summary. */
export type EventSeries = components["schemas"]["EventSeriesDetail"];

/** Request body for creating a repeating event. Its dates start as drafts. */
export type EventSeriesWrite = components["schemas"]["EventSeriesWrite"];

/**
 * Body of `PATCH /api/v1/events/{id}/`. `cover_id` attaches an uploaded event cover of the hosting
 * club, or removes it when null. Only the hosting club's officers may send it.
 */
export type EventUpdate = Partial<EventWrite>;

/** The series an event belongs to, shown on each of its dates. */
export type EventSeriesRef = components["schemas"]["EventSeriesRef"];

/** A staff decision on an event, as the officers who run the event see it. */
export type EventReviewSummary = components["schemas"]["EventReviewSummary"];

/** An event waiting for staff review, as the review queue lists it. */
export type EventReviewQueueItem = components["schemas"]["EventReviewQueue"];

/** A staff decision: `approved`, or `changes_requested` with a comment. */
export type EventReviewRequest = components["schemas"]["EventReviewRequest"];

/** What a member reported: an update, an event or a club or course space. */
export type ContentReportTargetType = components["schemas"]["ContentReportTargetTypeEnum"];

/** Why a member reported something. */
export type ContentReportReason = components["schemas"]["ContentReportReasonEnum"];

/** What campus staff do with the open reports on one item. */
export type ContentReportAction = components["schemas"]["ContentReportResolveActionEnum"];

/** A report a member filed. It never shows who handled it or the staff note. */
export type ContentReport = components["schemas"]["ContentReport"];

/** Fields that file a report on an update, event or club. */
export type ContentReportCreate = components["schemas"]["ContentReportCreate"];

/** One reported item on the staff queue, with its open reports summarized. */
export type ContentReportQueueItem = components["schemas"]["ContentReportQueueItem"];

/** A staff resolution: the action, and an optional note for the record. */
export type ContentReportResolve = components["schemas"]["ContentReportResolve"];

/** How many open reports a resolution closed. */
export type ContentReportResolved = components["schemas"]["ContentReportResolved"];

/**
 * Which dates a series change applies to: this date, this date and later ones, or every upcoming
 * date.
 */
export type EventSeriesScope = "this" | "following" | "all";

/**
 * Body of `PATCH /api/v1/event-series/{id}/`. The fields the scope accepts are the ones the form
 * sends: one date takes its schedule, and every date takes the shared details only.
 */
export type EventSeriesUpdate = Partial<EventWrite>;

/**
 * Personalized peer-based organization recommendation (GET /api/v1/me/recommendations/).
 */
export type Recommendation = components["schemas"]["Recommendation"];

/**
 * Privacy and signal-sharing preferences (GET/PATCH /api/v1/me/preferences/).
 */
export type UserPreferences = components["schemas"]["UserPreferences"];

/**
 * Notification kinds, shared by the inbox, email and the preferences table.
 */
export type NotificationKind = components["schemas"]["NotificationKindEnum"];

/**
 * One in-app notification in the learner's inbox (GET /api/v1/me/notifications/).
 */
export type AppNotification = components["schemas"]["Notification"];

/**
 * One kind's channel settings in the preferences table. `transactional` kinds always email.
 */
export type NotificationPreference = components["schemas"]["NotificationPreference"];

/**
 * Full preference table returned by GET and PATCH /api/v1/me/notification-preferences/.
 */
export type NotificationPreferencesResponse =
  components["schemas"]["NotificationPreferencesResponse"];

/**
 * Web Push settings from GET /api/v1/me/push-subscriptions/: whether the server can send pushes,
 * and the VAPID public key a browser subscribes with.
 */
export type PushConfig = components["schemas"]["PushConfig"];

/** Whether a push endpoint is one of the signed-in learner's own devices. */
export type PushStatus = components["schemas"]["PushStatus"];

/**
 * A browser push subscription as the server stores it: the endpoint and the two device keys.
 */
export interface DeviceSubscription {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}

/**
 * One requested channel change in a preferences PATCH.
 */
export type NotificationPreferenceChange = components["schemas"]["NotificationPreferenceChange"];

/**
 * Per-event attendance counts for a course space (GET /api/v1/courses/{id}/attendance-summary/).
 */
export type CourseAttendanceSummary = components["schemas"]["CourseAttendanceSummary"];

/** Campus analytics for staff (GET /api/v1/reports/campus/). Suppressed counts are null. */
export type CampusReport = components["schemas"]["CampusReport"];

/** One club or course space in the report (GET /api/v1/reports/organizations/{id}/). */
export type OrganizationReport = components["schemas"]["OrganizationReport"];

/** One bucket of a report series: a day, or a week starting on Monday. */
export type ReportSeriesPoint = components["schemas"]["ReportSeriesPoint"];

/** An academic term (GET /api/v1/terms/), used by the "This term" report preset. */
export type Term = components["schemas"]["Term"];

/**
 * LTI Deep Linking session metadata (GET /api/v1/deep-links/{id}/).
 */
export type DeepLinkSession = components["schemas"]["DeepLinkSession"];

/**
 * A club or event the instructor can place into course content.
 */
export type DeepLinkCandidate = components["schemas"]["DeepLinkCandidate"];

/**
 * Request body for POST /api/v1/deep-links/{id}/respond/.
 */
export type DeepLinkRespondRequest = components["schemas"]["DeepLinkRespondRequest"];

/**
 * Response from the deep link respond endpoint. The SPA then navigates to `return_url`.
 */
export type DeepLinkRespondResponse = components["schemas"]["DeepLinkRespondResponse"];

/** Organization kind: a club, or a system-owned course space (plan 6.7). */
export type OrganizationKind = components["schemas"]["OrganizationKindEnum"];

/** The synced course that a course space mirrors (plan 6.7, 6.8). */
export type CourseSummary = components["schemas"]["CourseSummary"];

/** The site-wide LMS group (Moodle cohort) that a space mirrors, name only (plan 7.4, 7.8). */
export type SiteGroupSummary = components["schemas"]["SiteGroupSummary"];

/** The course space linked to a launch context's course, as the viewer may see it. */
export type CourseSpaceLink = components["schemas"]["CourseSpaceLink"];

/**
 * One course the viewer is enrolled in, as Engage mirrors it (GET /api/v1/me/course-data/).
 * Each entry lists the course groups the viewer belongs to.
 */
export type CourseDataCourse = components["schemas"]["CourseDataCourse"];

/** A course group (cohort, team, section, ...) inside a course data entry. */
export type CourseDataGroup = components["schemas"]["CourseDataGroup"];

/** Institution theme from `GET /api/v1/theme/` (preset, colour, logo URL, name, time zone). */
export type Theme = components["schemas"]["Theme"];

/**
 * Organization audit log entry returned by `GET /api/v1/organizations/{id}/audit-events/`.
 */
export type AuditEvent = components["schemas"]["AuditEvent"];

/**
 * Response returned by `POST /api/v1/me/delete/` after self-service erasure.
 */
export type UserAccountDeleteResponse = components["schemas"]["UserAccountDeleteResponse"];

/** A student's club application, as the API shows it to the requesting user. */
export type ClubApplication = components["schemas"]["ClubApplication"];
/** Input for starting or changing a club application. */
export type ClubApplicationWrite = components["schemas"]["ClubApplicationWrite"];
/** A founder row on a club application. Email addresses are never included. */
export type ClubApplicationFounder = components["schemas"]["ClubApplicationFounder"];
/** Where a club application is in its lifecycle. */
export type ClubApplicationStatus = components["schemas"]["ClubApplicationStatusEnum"];
/** A staff decision on a submitted club application. */
export type ClubApplicationReview = components["schemas"]["ClubApplicationReview"];
/** A club's renewal for one term. */
export type ClubRenewal = components["schemas"]["ClubRenewal"];
/** A club's renewal position for the current term, as its officers see it. */
export type ClubRenewalStatus = components["schemas"]["ClubRenewalStatus"];
/** A staff decision on a submitted renewal. */
export type ClubRenewalReview = components["schemas"]["ClubRenewalReview"];

/** The setup page's data from `GET /api/v1/staff/setup/`. Campus staff only. */
export type SetupHealth = components["schemas"]["SetupHealth"];
/** One finding of the checks that `engage_doctor` also runs. */
export type SetupCheck = components["schemas"]["SetupCheck"];
/** One item of the first-run checklist. */
export type SetupChecklistItem = components["schemas"]["SetupChecklistItem"];
/** One test of the connections to the LMS, run by the background worker. */
export type SetupNetworkRun = components["schemas"]["SetupNetworkRun"];
/** Input for marking a manual checklist item as done. */
export type SetupAcknowledge = components["schemas"]["SetupAcknowledge"];

/** One uploaded file and how far its import has got. Campus staff only. */
export type ImportBatch = components["schemas"]["ImportBatch"];
/** What the rows of an import file describe. */
export type ImportKind = components["schemas"]["ImportKindEnum"];
/** What staff can choose for an import: kinds of file with their fields, sources and sign-ins. */
export type ImportChoices = components["schemas"]["ImportChoices"];
/** A field that a column of an import file can be set to. */
export type ImportColumn = components["schemas"]["ImportColumn"];
/** One row of an import file, with its result and the remarks about it. */
export type ImportRow = components["schemas"]["ImportRow"];
/** What an import does, or did, with a row. */
export type ImportRowAction = components["schemas"]["ImportRowActionEnum"];
/**
 * Which rows of an import to list: those with one result, those with a remark that staff should
 * read, or those that an import which stopped did not reach.
 */
export type ImportRowFilter = ImportRowAction | "remarks" | "waiting";
/** An officer seat from a file. It gives no rights until campus staff approve it. */
export type ImportedSeat = components["schemas"]["ImportedSeat"];
/** Input for approving or declining imported officer seats. */
export type ImportSeatDecision = components["schemas"]["ImportSeatDecision"];
