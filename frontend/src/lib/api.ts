import type { CampusEvent, MyInvolvementData, Organization, PublicMember, UserMe } from "../types";
import {
  DEFAULT_DEV_PERSONA,
  DEV_PERSONAS,
  extractLtiBootstrap,
  generateMockDevJwt,
  getSavedPersonaId,
  personaToUser,
} from "./auth";
import {
  INITIAL_EVENTS,
  INITIAL_INVOLVEMENT,
  INITIAL_ORGANIZATIONS,
  MOCK_ROSTERS,
} from "./mockData";

// In-memory reactive state for mock fallback mutations
const mockOrganizations: Organization[] = JSON.parse(JSON.stringify(INITIAL_ORGANIZATIONS));
const mockEvents: CampusEvent[] = JSON.parse(JSON.stringify(INITIAL_EVENTS));
const mockInvolvement: MyInvolvementData = JSON.parse(JSON.stringify(INITIAL_INVOLVEMENT));
const mockRosters: Record<string, PublicMember[]> = JSON.parse(JSON.stringify(MOCK_ROSTERS));

/**
 * Returns current bearer token (LTI bootstrap or dev persona simulated token).
 */
export function getActiveBearerToken(): string {
  const lti = extractLtiBootstrap();
  if (lti?.token) {
    return lti.token;
  }
  const personaId = getSavedPersonaId();
  const persona = DEV_PERSONAS.find((p) => p.id === personaId) ?? DEFAULT_DEV_PERSONA;
  return generateMockDevJwt(persona);
}

/**
 * Returns the active user representation based on LTI bootstrap or persona.
 */
export function getActiveUser(): UserMe {
  const lti = extractLtiBootstrap();
  if (lti?.user) {
    return lti.user;
  }
  const personaId = getSavedPersonaId();
  const persona = DEV_PERSONAS.find((p) => p.id === personaId) ?? DEFAULT_DEV_PERSONA;
  return personaToUser(persona);
}

/**
 * Helper to compute whether current user has officer rights for a club.
 */
function isUserOfficerFor(user: UserMe, orgSlug: string): boolean {
  if (user.is_staff) return true;
  const personaId = getSavedPersonaId();
  const persona = DEV_PERSONAS.find((p) => p.id === personaId);
  return persona?.officer_org_slug === orgSlug;
}

/**
 * Base fetch wrapper that includes Authorization headers and falls back
 * smoothly to local mock data if the backend server is unreachable.
 */
async function fetchWithFallback<T>(
  endpoint: string,
  options: RequestInit = {},
  fallbackResolver: () => T,
): Promise<T> {
  const token = getActiveBearerToken();
  const headers = new Headers(options.headers || {});
  if (!headers.has("Authorization") && token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }

  try {
    const res = await fetch(`/api${endpoint}`, {
      ...options,
      headers,
    });
    if (res.ok) {
      return (await res.json()) as T;
    }
    // If backend returns error or 404, fall back to mock data in dev
    return fallbackResolver();
  } catch {
    // Network failure (Django service not running locally) -> graceful mock fallback
    return fallbackResolver();
  }
}

/**
 * Engage REST API client operations.
 */
export const api = {
  /**
   * User authentication & profile APIs.
   */
  auth: {
    getMe: async (): Promise<UserMe> => {
      return fetchWithFallback<UserMe>("/auth/me/", {}, () => getActiveUser());
    },
  },

  /**
   * Organization and Student Club directory APIs.
   */
  organizations: {
    list: async (search?: string, category?: string): Promise<Organization[]> => {
      const query = new URLSearchParams();
      if (search) query.set("search", search);
      if (category && category !== "all") query.set("category", category);
      const queryString = query.toString() ? `?${query.toString()}` : "";

      return fetchWithFallback<Organization[]>(`/organizations/${queryString}`, {}, () => {
        const user = getActiveUser();
        return mockOrganizations
          .filter((org) => {
            const matchesSearch =
              !search ||
              org.name.toLowerCase().includes(search.toLowerCase()) ||
              org.tagline.toLowerCase().includes(search.toLowerCase()) ||
              org.description.toLowerCase().includes(search.toLowerCase());
            const matchesCategory = !category || category === "all" || org.category === category;
            return matchesSearch && matchesCategory;
          })
          .map((org) => ({
            ...org,
            is_officer: isUserOfficerFor(user, org.slug),
          }));
      });
    },

    getDetail: async (idOrSlug: string): Promise<Organization> => {
      return fetchWithFallback<Organization>(`/organizations/${idOrSlug}/`, {}, () => {
        const user = getActiveUser();
        const fallbackOrg = INITIAL_ORGANIZATIONS[0] as Organization;
        const org =
          mockOrganizations.find((o) => o.id === idOrSlug || o.slug === idOrSlug) ?? fallbackOrg;
        return {
          ...org,
          is_officer: isUserOfficerFor(user, org.slug),
        };
      });
    },

    update: async (id: string, data: Partial<Organization>): Promise<Organization> => {
      return fetchWithFallback<Organization>(
        `/organizations/${id}/`,
        {
          method: "PATCH",
          body: JSON.stringify(data),
        },
        () => {
          const index = mockOrganizations.findIndex((o) => o.id === id || o.slug === id);
          const existing = mockOrganizations[index];
          if (index !== -1 && existing) {
            const updated = { ...existing, ...data, updated_at: new Date().toISOString() };
            mockOrganizations[index] = updated;
            return updated;
          }
          throw new Error("Organization not found");
        },
      );
    },

    join: async (id: string): Promise<{ success: boolean; member_count: number }> => {
      return fetchWithFallback(`/organizations/${id}/join/`, { method: "POST" }, () => {
        const org = mockOrganizations.find((o) => o.id === id || o.slug === id);
        if (org) {
          org.is_member = true;
          org.member_count += 1;
          return { success: true, member_count: org.member_count };
        }
        return { success: true, member_count: 1 };
      });
    },

    leave: async (id: string): Promise<{ success: boolean; member_count: number }> => {
      return fetchWithFallback(`/organizations/${id}/leave/`, { method: "POST" }, () => {
        const org = mockOrganizations.find((o) => o.id === id || o.slug === id);
        if (org) {
          org.is_member = false;
          org.member_count = Math.max(0, org.member_count - 1);
          return { success: true, member_count: org.member_count };
        }
        return { success: true, member_count: 0 };
      });
    },

    getMembers: async (idOrSlug: string): Promise<PublicMember[]> => {
      return fetchWithFallback<PublicMember[]>(`/organizations/${idOrSlug}/members/`, {}, () => {
        const org = mockOrganizations.find((o) => o.id === idOrSlug || o.slug === idOrSlug);
        const slug = org?.slug ?? idOrSlug;
        return mockRosters[slug] ?? [];
      });
    },
  },

  /**
   * Campus Events and Attendee APIs.
   */
  events: {
    list: async (filterTab?: "upcoming" | "past" | "rsvps"): Promise<CampusEvent[]> => {
      return fetchWithFallback<CampusEvent[]>("/events/", {}, () => {
        const now = Date.now();
        return mockEvents
          .filter((evt) => {
            const evtTime = new Date(evt.starts_at).getTime();
            if (filterTab === "past") {
              return evtTime < now;
            }
            if (filterTab === "rsvps") {
              return evt.is_registered;
            }
            // default 'upcoming'
            return evtTime >= now;
          })
          .sort((a, b) => new Date(a.starts_at).getTime() - new Date(b.starts_at).getTime());
      });
    },

    rsvp: async (eventId: string): Promise<{ is_registered: boolean; count: number }> => {
      return fetchWithFallback(`/events/${eventId}/rsvp/`, { method: "POST" }, () => {
        const evt = mockEvents.find((e) => e.id === eventId);
        if (evt) {
          evt.is_registered = true;
          evt.active_registrations_count += 1;
          return { is_registered: true, count: evt.active_registrations_count };
        }
        return { is_registered: true, count: 1 };
      });
    },

    cancelRsvp: async (eventId: string): Promise<{ is_registered: boolean; count: number }> => {
      return fetchWithFallback(`/events/${eventId}/cancel-rsvp/`, { method: "POST" }, () => {
        const evt = mockEvents.find((e) => e.id === eventId);
        if (evt) {
          evt.is_registered = false;
          evt.active_registrations_count = Math.max(0, evt.active_registrations_count - 1);
          return { is_registered: false, count: evt.active_registrations_count };
        }
        return { is_registered: false, count: 0 };
      });
    },

    selfCheckIn: async (
      eventId: string,
      pin: string,
    ): Promise<{ success: boolean; message: string }> => {
      return fetchWithFallback(
        `/events/${eventId}/self-check-in/`,
        {
          method: "POST",
          body: JSON.stringify({ pin }),
        },
        () => {
          const evt = mockEvents.find((e) => e.id === eventId);
          if (!evt) throw new Error("Event not found");
          if (evt.checkin_pin !== pin) {
            throw new Error("Invalid check-in PIN code. Please check with an officer.");
          }
          // Mark attendance in involvement
          return {
            success: true,
            message: `Check-in verified! Welcome to ${evt.title}.`,
          };
        },
      );
    },

    getRegistrations: async (eventId: string): Promise<PublicMember[]> => {
      return fetchWithFallback<PublicMember[]>(`/events/${eventId}/registrations/`, {}, () => {
        return [
          {
            id: "reg-01",
            user_id: "persona-student-001",
            display_name: "Jane Doe",
            role: "member",
            created_at: new Date(Date.now() - 3600 * 1000).toISOString(),
          },
          {
            id: "reg-02",
            user_id: "user-liam",
            display_name: "Liam O'Connor",
            role: "member",
            created_at: new Date(Date.now() - 7200 * 1000).toISOString(),
          },
          {
            id: "reg-03",
            user_id: "user-sophia",
            display_name: "Sophia Taylor",
            role: "officer",
            created_at: new Date(Date.now() - 10800 * 1000).toISOString(),
          },
        ];
      });
    },
  },

  /**
   * Personal involvement portfolio APIs.
   */
  involvement: {
    get: async (): Promise<MyInvolvementData> => {
      return fetchWithFallback<MyInvolvementData>("/me/involvement/", {}, () => {
        return mockInvolvement;
      });
    },
  },
};
