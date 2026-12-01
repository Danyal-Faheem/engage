/**
 * Web Push on this device: what the browser supports, the permission and subscription steps, and
 * the key conversion that `PushManager.subscribe` needs. The server side is in notifications/push.py.
 */

import type { DeviceSubscription } from "../types";
import { isFramed } from "./pwa";

/**
 * What this device can do for push. `needs-home-screen` means iOS, where push only works for an app
 * added to the Home Screen.
 */
export type PushSupport = "supported" | "needs-home-screen" | "unsupported";

/** The browser facts that `pushSupportFor` decides from. */
export interface PushEnvironment {
  userAgent: string;
  /** iPadOS reports a desktop Mac user agent, so a touch-capable "MacIntel" is treated as iPad. */
  touchMac: boolean;
  standalone: boolean;
  framed: boolean;
  hasServiceWorker: boolean;
  hasPushManager: boolean;
  hasNotification: boolean;
}

/** The permission prompt was refused, or the browser has already blocked Engage. */
export class PushPermissionDeniedError extends Error {
  constructor() {
    super("Notifications are blocked for Engage on this device.");
    this.name = "PushPermissionDeniedError";
  }
}

/** This page cannot register for push right now (no worker is active, or the wait timed out). */
export class PushUnavailableError extends Error {
  constructor() {
    super("Push is not available on this page.");
    this.name = "PushUnavailableError";
  }
}

/** How long to wait for the service worker to become active before giving up. */
const READY_TIMEOUT_MS = 10_000;

/**
 * Converts a URL-safe base64 VAPID public key into the bytes `applicationServerKey` expects.
 *
 * @param base64 - Unpadded or padded base64url text, as the server sends it.
 * @returns The decoded bytes in a fresh ArrayBuffer.
 * @throws DOMException if the text is not valid base64.
 */
export function urlBase64ToUint8Array(base64: string): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const standard = (base64 + padding).replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(standard);
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

/**
 * Decides push support from the browser facts. iOS needs the Home Screen app before any push
 * API is available, so it is checked first.
 *
 * @param env - The facts, read from the browser or supplied by a test.
 * @returns The support level for this device.
 */
export function pushSupportFor(env: PushEnvironment): PushSupport {
  if (env.framed) {
    return "unsupported";
  }
  const iosLike = /iPhone|iPad|iPod/.test(env.userAgent) || env.touchMac;
  if (iosLike && !env.standalone) {
    return "needs-home-screen";
  }
  if (!env.hasServiceWorker || !env.hasPushManager || !env.hasNotification) {
    return "unsupported";
  }
  return "supported";
}

/**
 * Reads the support level of the page that is running.
 *
 * @returns The support level for this device and browser.
 */
export function getPushSupport(): PushSupport {
  const standaloneNavigator = navigator as Navigator & { standalone?: boolean };
  return pushSupportFor({
    userAgent: navigator.userAgent,
    touchMac: navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1,
    standalone:
      window.matchMedia("(display-mode: standalone)").matches ||
      standaloneNavigator.standalone === true,
    framed: isFramed(),
    hasServiceWorker: "serviceWorker" in navigator,
    hasPushManager: typeof PushManager !== "undefined",
    hasNotification: typeof Notification !== "undefined",
  });
}

/**
 * Rejects after a delay, so a wait for the worker never hangs the settings page.
 *
 * @param promise - The operation to wait for.
 * @param ms - Milliseconds before giving up.
 * @returns The operation's result, or a PushUnavailableError on timeout.
 */
function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new PushUnavailableError()), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

/**
 * The active service worker registration. Without one (development builds, or a page the worker
 * does not control), push cannot be set up, and the caller is told so at once.
 *
 * @returns The active registration.
 * @throws PushUnavailableError when no registration exists or it does not activate in time.
 */
async function activeRegistration(): Promise<ServiceWorkerRegistration> {
  const registration = await navigator.serviceWorker.getRegistration();
  if (!registration) {
    throw new PushUnavailableError();
  }
  return withTimeout(navigator.serviceWorker.ready, READY_TIMEOUT_MS);
}

/**
 * Whether a browser subscription was made with this VAPID public key. A subscription made with an
 * older key (before the pair was rotated) can never receive pushes again.
 *
 * @param subscription - The browser's subscription.
 * @param publicKey - The current VAPID public key, base64url.
 * @returns True only when the subscription's application server key matches byte for byte.
 */
function usesServerKey(subscription: PushSubscription, publicKey: string): boolean {
  const current = subscription.options?.applicationServerKey;
  if (!current) {
    return false;
  }
  const expected = urlBase64ToUint8Array(publicKey);
  const actual = new Uint8Array(current);
  return (
    actual.length === expected.length && actual.every((byte, index) => byte === expected[index])
  );
}

/**
 * Asks for permission, then subscribes this device with the server's public key. Reuses an
 * existing subscription on this device when it was made with the same key; one made with another
 * key is dropped and replaced.
 *
 * @param publicKey - The VAPID public key from GET /api/v1/me/push-subscriptions/.
 * @returns The endpoint and keys to store on the server.
 * @throws PushPermissionDeniedError if the learner refuses the prompt.
 * @throws PushUnavailableError if this page cannot register for push.
 */
export async function enableDevicePush(publicKey: string): Promise<DeviceSubscription> {
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new PushPermissionDeniedError();
  }
  const registration = await activeRegistration();
  const existing = await registration.pushManager.getSubscription();
  let subscription: PushSubscription | null =
    existing && usesServerKey(existing, publicKey) ? existing : null;
  if (existing && !subscription) {
    await existing.unsubscribe();
  }
  subscription ??= await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: urlBase64ToUint8Array(publicKey),
  });
  const json = subscription.toJSON();
  const p256dh = json.keys?.p256dh;
  const auth = json.keys?.auth;
  if (!json.endpoint || !p256dh || !auth) {
    throw new PushUnavailableError();
  }
  return { endpoint: json.endpoint, keys: { p256dh, auth } };
}

/**
 * This device's current push subscription, if the worker is registered and one exists.
 *
 * @returns The browser's subscription, or null.
 */
async function currentSubscription(): Promise<PushSubscription | null> {
  if (!("serviceWorker" in navigator)) {
    return null;
  }
  const registration = await navigator.serviceWorker.getRegistration();
  return (await registration?.pushManager.getSubscription()) ?? null;
}

/**
 * The endpoint of this device's current push subscription.
 *
 * @returns The endpoint, or null when this device is not subscribed or push cannot be read.
 */
export async function currentDeviceEndpoint(): Promise<string | null> {
  return (await currentSubscription())?.endpoint ?? null;
}

/**
 * Whether push is on for this device: the browser holds a subscription, and the server confirms it
 * is one of the signed-in learner's own devices. Anything else, including a failed check, is off.
 *
 * @param isOwnDevice - Asks the server whether an endpoint is one of the caller's own devices.
 * @returns True only when both hold.
 */
export async function thisDeviceIsOn(
  isOwnDevice: (endpoint: string) => Promise<boolean>,
): Promise<boolean> {
  try {
    const endpoint = await currentDeviceEndpoint();
    return endpoint !== null && (await isOwnDevice(endpoint));
  } catch {
    return false;
  }
}

/**
 * Drops this browser's push subscription without telling the server. Used when the session is
 * anonymous. The server row then goes on its own: the next push to the endpoint gets 410. Best
 * effort: a page that cannot read its subscription has nothing to drop.
 */
export async function forgetThisDevice(): Promise<void> {
  try {
    const subscription = await currentSubscription();
    await subscription?.unsubscribe();
  } catch {
    // Push is unavailable on this page, so there is no subscription to drop.
  }
}

/**
 * Removes this device's subscription. The browser is always unsubscribed, even when the server
 * call fails: a device left subscribed would keep showing alerts to the next learner. A row the
 * server keeps is harmless, because the push service then answers 410 and the row is deleted.
 *
 * @param removeOnServer - Deletes the given endpoint from the server.
 * @throws The server call's error, after the browser has been unsubscribed.
 */
export async function removeThisDevice(
  removeOnServer: (endpoint: string) => Promise<void>,
): Promise<void> {
  const subscription = await currentSubscription();
  if (!subscription) {
    return;
  }
  try {
    await removeOnServer(subscription.endpoint);
  } finally {
    await subscription.unsubscribe();
  }
}
