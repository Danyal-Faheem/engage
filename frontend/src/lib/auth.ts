import type { DevPersona, LtiBootstrapPayload, UserMe } from "../types";

/**
 * Standard simulated development personas.
 */
export const DEV_PERSONAS: DevPersona[] = [
  {
    id: "persona-student-001",
    name: "Jane Doe",
    email: "jane.doe@campus.edu",
    role: "student",
    is_staff: false,
    title: "Undergraduate Student",
    description: "Regular student discovering campus organizations and participating in events.",
    avatar: "JD",
  },
  {
    id: "persona-officer-002",
    name: "Alex Chen",
    email: "alex.chen@campus.edu",
    role: "officer",
    is_staff: false,
    title: "Robotics Club President",
    description: "Officer with privileges to edit club profiles, view PINs, and manage rosters.",
    officer_org_slug: "robotics-society",
    avatar: "AC",
  },
  {
    id: "persona-admin-003",
    name: "Dean Smith",
    email: "dean.smith@campus.edu",
    role: "admin",
    is_staff: true,
    title: "Dean of Student Life",
    description: "Campus administrator with global permissions across all student clubs.",
    avatar: "DS",
  },
];

export const DEFAULT_DEV_PERSONA: DevPersona = DEV_PERSONAS[0] as DevPersona;

const STORAGE_KEY_TOKEN = "engage_token";
const STORAGE_KEY_CONTEXT_ID = "engage_context_id";
const STORAGE_KEY_PERSONA = "engage_dev_persona_id";

/**
 * Checks whether the application is running embedded inside an LMS iframe.
 */
export function isEmbeddedInIframe(): boolean {
  try {
    return window.self !== window.top;
  } catch {
    return true;
  }
}

/**
 * Encodes a JSON object into a Base64Url string for mock JWT construction.
 */
function base64UrlEncode(obj: Record<string, unknown>): string {
  const json = JSON.stringify(obj);
  return btoa(json).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/**
 * Generates a mock HS256-formatted JWT for standalone dev testing.
 *
 * @param persona - Active dev persona.
 * @returns Formatted mock JWT bearer token.
 */
export function generateMockDevJwt(persona: DevPersona): string {
  const header = { alg: "HS256", typ: "JWT" };
  const now = Math.floor(Date.now() / 1000);
  const payload = {
    iss: "engage",
    aud: "engage-api",
    sub: persona.id,
    email: persona.email,
    name: persona.name,
    is_staff: persona.is_staff,
    role: persona.role,
    officer_org_slug: persona.officer_org_slug,
    iat: now,
    exp: now + 3600 * 24,
  };
  const dummySignature = "mock_sig_apple_fluid_engage";
  return `${base64UrlEncode(header)}.${base64UrlEncode(payload)}.${dummySignature}`;
}

/**
 * Extracts LTI Bootstrap auth payload injected by Django into window or script tags.
 */
export function extractLtiBootstrap(): LtiBootstrapPayload | null {
  // 1. Check window.__ENGAGE_BOOTSTRAP__ object
  const win = window as unknown as { __ENGAGE_BOOTSTRAP__?: LtiBootstrapPayload };
  if (win.__ENGAGE_BOOTSTRAP__ && typeof win.__ENGAGE_BOOTSTRAP__ === "object") {
    return win.__ENGAGE_BOOTSTRAP__;
  }

  // 2. Check <script id="__ENGAGE_BOOTSTRAP__" type="application/json">
  try {
    const el = document.getElementById("__ENGAGE_BOOTSTRAP__");
    const rawContent = el?.textContent?.trim();
    if (rawContent?.startsWith("{") && !rawContent.startsWith("{{")) {
      const parsed = JSON.parse(rawContent) as LtiBootstrapPayload;
      if (parsed?.token) {
        return parsed;
      }
    }
  } catch (error) {
    console.warn("Failed to parse DOM LTI bootstrap tag:", error);
  }

  // 3. Check sessionStorage fallback
  try {
    const token = sessionStorage.getItem(STORAGE_KEY_TOKEN);
    const contextId = sessionStorage.getItem(STORAGE_KEY_CONTEXT_ID);
    if (token) {
      return { token, context_id: contextId ?? undefined };
    }
  } catch {
    // SessionStorage may be restricted in some sandboxed iframes
  }

  return null;
}

/**
 * Gets the current active persona ID stored in localStorage, defaulting to Alex Chen (officer)
 * to showcase both student and officer capabilities out of the box.
 */
export function getSavedPersonaId(): string {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_PERSONA);
    if (saved && DEV_PERSONAS.some((p) => p.id === saved)) {
      return saved;
    }
  } catch {
    // Ignore storage errors
  }
  return DEV_PERSONAS[1]?.id ?? "persona-officer-002";
}

/**
 * Saves selected dev persona ID into localStorage.
 */
export function savePersonaId(id: string): void {
  try {
    localStorage.setItem(STORAGE_KEY_PERSONA, id);
  } catch {
    // Ignore storage errors
  }
}

/**
 * Converts a DevPersona into a UserMe representation.
 */
export function personaToUser(persona: DevPersona): UserMe {
  return {
    id: persona.id,
    email: persona.email,
    display_name: persona.name,
    is_staff: persona.is_staff,
    date_joined: "2025-09-01T08:00:00Z",
    context_id: null,
    context_title: null,
  };
}
