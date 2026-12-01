import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { invalidateFollowQueries } from "./useOrganizations";

describe("invalidateFollowQueries", () => {
  it("marks cached event lists stale, so the Following filter refetches after a follow", () => {
    const queryClient = new QueryClient();
    const followingFilter = ["events", { tab: "upcoming", following: "1" }];
    queryClient.setQueryData(followingFilter, { pages: [], pageParams: [] });
    queryClient.setQueryData(["organizations", "detail", "robotics"], { id: "club" });

    invalidateFollowQueries(queryClient);

    expect(queryClient.getQueryState(followingFilter)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(["organizations", "detail", "robotics"])?.isInvalidated).toBe(
      true,
    );
  });

  it("leaves unrelated cached data alone", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(["notifications"], { results: [] });

    invalidateFollowQueries(queryClient);

    expect(queryClient.getQueryState(["notifications"])?.isInvalidated).toBe(false);
  });
});
