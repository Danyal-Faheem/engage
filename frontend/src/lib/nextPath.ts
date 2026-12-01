/**
 * Redirect destinations after sign-in. Kept out of the login page so the rules can be tested
 * without rendering it.
 */

/**
 * Reports whether a string holds a C0 control character or DEL. Browsers strip tabs and newlines
 * from URLs, so "/\t/evil.example" would otherwise become the protocol-relative "//evil.example".
 *
 * @param value - The string to check.
 * @returns True when the string holds a character from U+0000 to U+001F or U+007F.
 */
function hasControlCharacter(value: string): boolean {
  for (const char of value) {
    const code = char.codePointAt(0) ?? 0;
    if (code <= 0x1f || code === 0x7f) {
      return true;
    }
  }
  return false;
}

/**
 * Sanitizes a redirect destination to prevent open redirect vulnerabilities. The result is a
 * path on the same origin. It must start with a single "/", and must not contain a backslash, a
 * control character, or a "/login" prefix. It must also resolve against the origin to that origin.
 *
 * @param raw - Raw destination string from the query parameter.
 * @param origin - The origin the path must stay on. Defaults to the page's origin.
 * @returns The safe path to visit, or "/" when the destination is unsafe.
 */
export function sanitizeNextPath(
  raw: string | null,
  origin: string = window.location.origin,
): string {
  if (
    !raw?.startsWith("/") ||
    raw.startsWith("//") ||
    raw.includes("\\") ||
    hasControlCharacter(raw) ||
    raw.startsWith("/login")
  ) {
    return "/";
  }
  try {
    if (new URL(raw, origin).origin !== new URL(origin).origin) {
      return "/";
    }
  } catch {
    return "/";
  }
  return raw;
}
