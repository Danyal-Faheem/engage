/**
 * Domain types and interfaces for the Engage frontend application.
 *
 * All types strictly align with the Django REST Framework models and serializers
 * under service/src/engage/api/serializers.py.
 */

/**
 * Authenticated user profile returned by the auth/me endpoint.
 */
export interface UserMe {
  /** Unique UUID identifier of the user account. */
  id: string;
  /** Primary campus email address. */
  email: string;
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
}

/**
 * Persona definition for standalone dev preview switcher.
 */
export interface DevPersona {
  /** Unique persona identifier key. */
  id: string;
  /** User display name. */
  name: string;
  /** Campus email address. */
  email: string;
  /** Functional role classification. */
  role: "student" | "officer" | "admin";
  /** Whether the persona has admin staff permissions. */
  is_staff: boolean;
  /** Descriptive role badge title. */
  title: string;
  /** Short tagline explaining role scope. */
  description: string;
  /** Optional club slug where user is an officer (if applicable). */
  officer_org_slug?: string;
  /** Avatar initials or emoji icon. */
  avatar: string;
}

/**
 * Organization category classifications.
 */
export type OrganizationCategory =
  | "academic"
  | "cultural"
  | "sports"
  | "arts"
  | "tech"
  | "service"
  | "social";

/**
 * Organization visibility policy.
 */
export type OrganizationVisibility = "listed" | "unlisted";

/**
 * Organization membership entry policy.
 */
export type OrganizationMembershipPolicy = "open" | "application" | "invite_only";

/**
 * Organization record matching OrganizationDetailSerializer.
 */
export interface Organization {
  /** Unique UUID identifier. */
  id: string;
  /** URL-friendly slug identifier. */
  slug: string;
  /** Official organization name. */
  name: string;
  /** Detailed rich-text description or markdown overview. */
  description: string;
  /** Category classification. */
  category: OrganizationCategory;
  /** Brief one-line pitch or tagline. */
  tagline: string;
  /** CDN URL to square organization badge logo. */
  logo_url: string;
  /** CDN URL to wide cover banner image. */
  cover_image_url?: string;
  /** Official officer contact email. */
  contact_email: string;
  /** External website or social link. */
  website_url: string;
  /** Visibility status in directory. */
  visibility: OrganizationVisibility;
  /** Membership intake policy. */
  membership_policy: OrganizationMembershipPolicy;
  /** Total count of active enrolled members. */
  member_count: number;
  /** Whether current authenticated user is an active member. */
  is_member?: boolean;
  /** Whether current authenticated user is an officer with edit rights. */
  is_officer?: boolean;
  /** ISO 8601 timestamp of creation. */
  created_at: string;
  /** ISO 8601 timestamp of last update. */
  updated_at?: string;
}

/**
 * Short organization representation nested in event/membership payloads.
 */
export interface OrganizationShort {
  id: string;
  slug: string;
  name: string;
  category: OrganizationCategory;
  logo_url: string;
}

/**
 * Membership record within an organization.
 */
export interface Membership {
  id: string;
  organization: OrganizationShort;
  user: UserMe;
  role: "member" | "officer" | "admin";
  state: "active" | "pending" | "inactive";
  officer_title?: string;
  created_at: string;
}

/**
 * Public roster member item returned to regular students.
 */
export interface PublicMember {
  id: string;
  user_id: string;
  display_name: string;
  role: "member" | "officer" | "admin";
  officer_title?: string;
  created_at: string;
}

/**
 * Campus event category classifications.
 */
export type EventCategory =
  | "workshop"
  | "social"
  | "meeting"
  | "speaker"
  | "competition"
  | "service";

/**
 * Event publication status.
 */
export type EventStatus = "draft" | "published" | "cancelled";

/**
 * Event audience restriction level.
 */
export type EventAudience = "campus" | "members_only" | "public";

/**
 * Campus event matching EventDetailSerializer.
 */
export interface CampusEvent {
  /** Unique UUID identifier. */
  id: string;
  /** Hosting organization summary. */
  organization: OrganizationShort;
  /** Event title. */
  title: string;
  /** Detailed description or agenda. */
  description: string;
  /** Category classification. */
  category: EventCategory;
  /** Lifecycle status. */
  status: EventStatus;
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
  /** Whether the current authenticated user has an active RSVP. */
  is_registered?: boolean;
  /** 4-digit numeric check-in PIN visible only to event officers. */
  checkin_pin?: string;
  /** ISO 8601 creation timestamp. */
  created_at: string;
}

/**
 * Event attendee registration record.
 */
export interface Registration {
  id: string;
  event: CampusEvent;
  user: UserMe;
  status: "registered" | "waitlisted" | "cancelled";
  registered_at: string;
}

/**
 * Verified event attendance record.
 */
export interface Attendance {
  id: string;
  registration: Registration;
  checked_in_at: string;
  checked_in_by?: UserMe;
  is_voided: boolean;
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
 * LTI Bootstrap payload passed via window.__ENGAGE_BOOTSTRAP__ or JSON script.
 */
export interface LtiBootstrapPayload {
  token?: string;
  context_id?: string;
  context_title?: string;
  user?: UserMe;
}
