import { describe, expect, it } from "vitest";
import { ApiError } from "../lib/api";
import { PushPermissionDeniedError, PushUnavailableError } from "../lib/push";
import { devicePushError } from "./usePushNotifications";

describe("devicePushError", () => {
  it("tells a spent limit apart from a refused permission and any other failure", () => {
    expect(devicePushError(null)).toBeNull();
    expect(devicePushError(new PushPermissionDeniedError())).toBe("denied");
    expect(devicePushError(new ApiError(429))).toBe("limited");
    expect(devicePushError(new ApiError(500))).toBe("failed");
    expect(devicePushError(new PushUnavailableError())).toBe("failed");
  });
});
