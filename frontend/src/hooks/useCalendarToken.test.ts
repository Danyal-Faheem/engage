import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import type { CalendarTokenResponse } from "../types";
import { CALENDAR_TOKEN_QUERY_KEY, storeCalendarLink } from "./useCalendarToken";

const LINK: CalendarTokenResponse = {
  active: true,
  token: "raw-token",
  feed_path: "/api/v1/me/calendar.ics?token=raw-token",
};

describe("storeCalendarLink", () => {
  it("writes the server's answer under the link query key without fetching", () => {
    const queryClient = new QueryClient();

    storeCalendarLink(queryClient, LINK);

    expect(queryClient.getQueryData(CALENDAR_TOKEN_QUERY_KEY)).toEqual(LINK);
    expect(queryClient.isFetching()).toBe(0);
  });

  it("replaces an earlier link with an inactive state after a turn-off", () => {
    const queryClient = new QueryClient();
    storeCalendarLink(queryClient, LINK);

    storeCalendarLink(queryClient, { active: false, token: null, feed_path: null });

    expect(queryClient.getQueryData(CALENDAR_TOKEN_QUERY_KEY)).toEqual({
      active: false,
      token: null,
      feed_path: null,
    });
  });
});
