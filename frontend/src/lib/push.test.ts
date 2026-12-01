import { afterEach, describe, expect, it, vi } from "vitest";
import {
  enableDevicePush,
  forgetThisDevice,
  type PushEnvironment,
  PushPermissionDeniedError,
  pushSupportFor,
  removeThisDevice,
  thisDeviceIsOn,
  urlBase64ToUint8Array,
} from "./push";

const DESKTOP_CHROME =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0 Safari/537.36";
const IPHONE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1";

const SUPPORTED: PushEnvironment = {
  userAgent: DESKTOP_CHROME,
  touchMac: false,
  standalone: false,
  framed: false,
  hasServiceWorker: true,
  hasPushManager: true,
  hasNotification: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("urlBase64ToUint8Array", () => {
  it("decodes the unpadded URL-safe alphabet that the server sends", () => {
    const bytes = new Uint8Array([251, 255, 0, 17, 200]);
    const encoded = Buffer.from(bytes).toString("base64url");
    expect(Array.from(urlBase64ToUint8Array(encoded))).toEqual(Array.from(bytes));
  });

  it("accepts padded input too", () => {
    expect(Array.from(urlBase64ToUint8Array("AQID"))).toEqual([1, 2, 3]);
    expect(Array.from(urlBase64ToUint8Array("AQI="))).toEqual([1, 2]);
  });

  it("returns a 65-byte uncompressed point for a P-256 public key", () => {
    const point = new Uint8Array(65);
    point[0] = 0x04;
    const key = Buffer.from(point).toString("base64url");
    const decoded = urlBase64ToUint8Array(key);
    expect(decoded.length).toBe(65);
    expect(decoded[0]).toBe(0x04);
  });
});

describe("pushSupportFor", () => {
  it("supports push in a desktop browser that has the APIs", () => {
    expect(pushSupportFor(SUPPORTED)).toBe("supported");
  });

  it("asks iPhone and iPad users to add the app to the Home Screen first", () => {
    expect(pushSupportFor({ ...SUPPORTED, userAgent: IPHONE })).toBe("needs-home-screen");
    expect(pushSupportFor({ ...SUPPORTED, userAgent: IPHONE, hasPushManager: false })).toBe(
      "needs-home-screen",
    );
  });

  it("treats iPadOS, which reports a Mac user agent, as iOS", () => {
    expect(pushSupportFor({ ...SUPPORTED, touchMac: true })).toBe("needs-home-screen");
  });

  it("allows iOS push once the app runs from the Home Screen", () => {
    expect(pushSupportFor({ ...SUPPORTED, userAgent: IPHONE, standalone: true })).toBe("supported");
  });

  it("reports unsupported when a browser lacks the push APIs", () => {
    expect(pushSupportFor({ ...SUPPORTED, hasPushManager: false })).toBe("unsupported");
    expect(pushSupportFor({ ...SUPPORTED, hasNotification: false })).toBe("unsupported");
    expect(pushSupportFor({ ...SUPPORTED, hasServiceWorker: false })).toBe("unsupported");
  });

  it("never offers push inside another site's frame", () => {
    expect(pushSupportFor({ ...SUPPORTED, framed: true })).toBe("unsupported");
    expect(pushSupportFor({ ...SUPPORTED, framed: true, userAgent: IPHONE })).toBe("unsupported");
  });
});

interface FakeRegistration {
  pushManager: {
    getSubscription: () => Promise<FakeSubscription | null>;
    subscribe: (options: unknown) => Promise<FakeSubscription>;
  };
}

interface FakeSubscription {
  endpoint: string;
  options: { applicationServerKey: ArrayBuffer | null };
  unsubscribe: () => Promise<boolean>;
  toJSON: () => { endpoint: string; keys: { p256dh: string; auth: string } };
}

/**
 * A fake browser subscription. `serverKey` is the VAPID key bytes it was created with ([1, 2, 3]
 * matches the "AQID" key the enable tests use).
 *
 * @param endpoint - Push service URL.
 * @param serverKey - Bytes of the application server key it was subscribed with.
 * @returns The fake subscription.
 */
function subscription(endpoint: string, serverKey: number[] = [1, 2, 3]): FakeSubscription {
  return {
    endpoint,
    options: { applicationServerKey: new Uint8Array(serverKey).buffer },
    unsubscribe: vi.fn(async () => true),
    toJSON: () => ({ endpoint, keys: { p256dh: "p256dh-key", auth: "auth-secret" } }),
  };
}

function stubServiceWorker(existing: FakeSubscription | null): FakeRegistration {
  const registration: FakeRegistration = {
    pushManager: {
      getSubscription: vi.fn(async () => existing),
      subscribe: vi.fn(async () => subscription("https://fcm.googleapis.com/fcm/send/new")),
    },
  };
  vi.stubGlobal("navigator", {
    userAgent: DESKTOP_CHROME,
    serviceWorker: {
      getRegistration: vi.fn(async () => registration),
      ready: Promise.resolve(registration),
    },
  });
  return registration;
}

describe("enableDevicePush", () => {
  it("asks for permission, subscribes with the server key, and returns the keys to store", async () => {
    const registration = stubServiceWorker(null);
    vi.stubGlobal("Notification", { requestPermission: vi.fn(async () => "granted") });
    const result = await enableDevicePush("AQID");
    expect(result).toEqual({
      endpoint: "https://fcm.googleapis.com/fcm/send/new",
      keys: { p256dh: "p256dh-key", auth: "auth-secret" },
    });
    const options = (
      registration.pushManager.subscribe as unknown as { mock: { calls: unknown[][] } }
    ).mock.calls[0]?.[0] as { userVisibleOnly: boolean; applicationServerKey: Uint8Array };
    expect(options.userVisibleOnly).toBe(true);
    expect(Array.from(options.applicationServerKey)).toEqual([1, 2, 3]);
  });

  it("refuses without subscribing when the learner declines the prompt", async () => {
    const registration = stubServiceWorker(null);
    vi.stubGlobal("Notification", { requestPermission: vi.fn(async () => "denied") });
    await expect(enableDevicePush("AQID")).rejects.toBeInstanceOf(PushPermissionDeniedError);
    expect(registration.pushManager.subscribe).not.toHaveBeenCalled();
  });

  it("replaces a subscription made with an older server key, which can never be pushed to", async () => {
    const stale = subscription("https://fcm.googleapis.com/fcm/send/stale", [9, 9, 9]);
    const registration = stubServiceWorker(stale);
    vi.stubGlobal("Notification", { requestPermission: vi.fn(async () => "granted") });
    const result = await enableDevicePush("AQID");
    expect(stale.unsubscribe).toHaveBeenCalledTimes(1);
    expect(registration.pushManager.subscribe).toHaveBeenCalledTimes(1);
    expect(result.endpoint).toBe("https://fcm.googleapis.com/fcm/send/new");
  });

  it("reuses the device's existing subscription instead of creating a second one", async () => {
    const registration = stubServiceWorker(subscription("https://fcm.googleapis.com/fcm/send/old"));
    vi.stubGlobal("Notification", { requestPermission: vi.fn(async () => "granted") });
    const result = await enableDevicePush("AQID");
    expect(result.endpoint).toBe("https://fcm.googleapis.com/fcm/send/old");
    expect(registration.pushManager.subscribe).not.toHaveBeenCalled();
  });
});

describe("removeThisDevice", () => {
  it("tells the server first and unsubscribes the browser only after that succeeds", async () => {
    const existing = subscription("https://fcm.googleapis.com/fcm/send/device");
    stubServiceWorker(existing);
    const order: string[] = [];
    await removeThisDevice(async (endpoint) => {
      order.push(`server:${endpoint}`);
    });
    vi.mocked(existing.unsubscribe).mockImplementationOnce(async () => {
      order.push("browser");
      return true;
    });
    expect(order).toEqual(["server:https://fcm.googleapis.com/fcm/send/device"]);
    expect(existing.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("unsubscribes the browser even when the server call fails, and still reports the failure", async () => {
    const existing = subscription("https://fcm.googleapis.com/fcm/send/device");
    stubServiceWorker(existing);
    await expect(
      removeThisDevice(async () => {
        throw new Error("offline");
      }),
    ).rejects.toThrow("offline");
    expect(existing.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("does nothing on a device that is not subscribed", async () => {
    stubServiceWorker(null);
    const onServer = vi.fn(async () => undefined);
    await removeThisDevice(onServer);
    expect(onServer).not.toHaveBeenCalled();
  });
});

describe("thisDeviceIsOn", () => {
  const ENDPOINT = "https://fcm.googleapis.com/fcm/send/device";

  it("is off without asking the server when this browser holds no subscription", async () => {
    stubServiceWorker(null);
    const isOwn = vi.fn(async () => true);
    await expect(thisDeviceIsOn(isOwn)).resolves.toBe(false);
    expect(isOwn).not.toHaveBeenCalled();
  });

  it("is on only when the server confirms the endpoint is the signed-in learner's own", async () => {
    stubServiceWorker(subscription(ENDPOINT));
    await expect(thisDeviceIsOn(async (endpoint) => endpoint === ENDPOINT)).resolves.toBe(true);
  });

  it("is off when the endpoint belongs to someone else or to nobody", async () => {
    stubServiceWorker(subscription(ENDPOINT));
    await expect(thisDeviceIsOn(async () => false)).resolves.toBe(false);
  });

  it("is off when the server cannot be asked", async () => {
    stubServiceWorker(subscription(ENDPOINT));
    await expect(
      thisDeviceIsOn(async () => {
        throw new Error("offline");
      }),
    ).resolves.toBe(false);
  });
});

describe("forgetThisDevice", () => {
  it("unsubscribes the browser without telling the server", async () => {
    const existing = subscription("https://fcm.googleapis.com/fcm/send/device");
    stubServiceWorker(existing);
    await forgetThisDevice();
    expect(existing.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("does nothing on a device without a subscription, or where push cannot be read", async () => {
    stubServiceWorker(null);
    await expect(forgetThisDevice()).resolves.toBeUndefined();
    vi.stubGlobal("navigator", { userAgent: DESKTOP_CHROME });
    await expect(forgetThisDevice()).resolves.toBeUndefined();
  });
});
