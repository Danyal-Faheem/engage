import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import type { EventFeedbackState } from "../types";
import { eventFeedbackKey, storeEventFeedback } from "./useEventFeedback";

const SAVED: EventFeedbackState = {
  can_give: true,
  closes_at: "2026-12-20T10:00:00Z",
  rating: 4,
  comment: "Useful",
};

describe("storeEventFeedback", () => {
  it("writes the server's answer under the event's key without fetching", () => {
    const queryClient = new QueryClient();

    storeEventFeedback(queryClient, "event-1", SAVED);

    expect(queryClient.getQueryData(eventFeedbackKey("event-1"))).toEqual(SAVED);
    expect(queryClient.isFetching()).toBe(0);
  });

  it("keeps each event's feedback under its own key", () => {
    const queryClient = new QueryClient();

    storeEventFeedback(queryClient, "event-1", SAVED);

    expect(queryClient.getQueryData(eventFeedbackKey("event-2"))).toBeUndefined();
  });
});
