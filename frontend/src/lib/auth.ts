/**
 * Authentication and environment utilities.
 */

/**
 * Checks whether the application is running embedded inside an LMS iframe.
 *
 * @returns True if running inside an iframe, false otherwise.
 */
export function isEmbeddedInIframe(): boolean {
  try {
    return window.self !== window.top;
  } catch {
    return true;
  }
}
