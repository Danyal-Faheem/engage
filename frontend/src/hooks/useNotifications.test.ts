import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AppNotification } from "../types";

const listMock = vi.fn();

vi.mock("../lib/api", () => ({
  api: {
    notifications: {
      list: (...args: unknown[]) => listMock(...args),
    },
  },
}));

const {
  groupNotificationsByDay,
  NOTIFICATION_POLL_INTERVAL_MS,
  unreadCountQueryOptions,
  unreadLabel,
} = await import("./useNotifications");

/**
 * Builds a notification with only the fields the helpers read.
 *
 * @param id - Identifier for the row.
 * @param createdAt - ISO timestamp the row was created at.
 * @returns An inbox row.
 */
function note(id: string, createdAt: string): AppNotification {
  return {
    id,
    kind: "new_event",
    title: `Title ${id}`,
    body: "",
    url: "/events/1",
    read_at: null,
    created_at: createdAt,
  };
}

describe("unreadLabel", () => {
  it("shows nothing when there are no unread notifications", () => {
    expect(unreadLabel(0)).toBe("");
    expect(unreadLabel(-1)).toBe("");
  });

  it("shows the count as text, not only a dot", () => {
    expect(unreadLabel(1)).toBe("1 new");
    expect(unreadLabel(3)).toBe("3 new");
  });
});

describe("groupNotificationsByDay", () => {
  it("splits rows into Today and Earlier using the local calendar day, keeping order", () => {
    const now = new Date(2026, 11, 1, 15, 30);
    const items = [
      note("a", new Date(2026, 11, 1, 9, 0).toISOString()),
      note("b", new Date(2026, 11, 1, 0, 5).toISOString()),
      note("c", new Date(2026, 10, 30, 23, 59).toISOString()),
    ];

    const groups = groupNotificationsByDay(items, now);

    expect(groups.today.map((item) => item.id)).toEqual(["a", "b"]);
    expect(groups.earlier.map((item) => item.id)).toEqual(["c"]);
  });

  it("returns empty groups for an empty inbox", () => {
    expect(groupNotificationsByDay([], new Date())).toEqual({ today: [], earlier: [] });
  });
});

describe("unreadCountQueryOptions", () => {
  beforeEach(() => {
    listMock.mockReset();
  });

  it("polls every minute and refetches when the window regains focus", () => {
    const options = unreadCountQueryOptions();

    expect(NOTIFICATION_POLL_INTERVAL_MS).toBe(60_000);
    expect(options.refetchInterval).toBe(60_000);
    expect(options.refetchOnWindowFocus).toBe(true);
    expect(options.queryKey).toEqual(["notifications", "unread-count"]);
  });

  it("resolves to the unread count from the unread-only list", async () => {
    listMock.mockResolvedValue({ count: 3, next: null, previous: null, results: [] });
    const options = unreadCountQueryOptions();
    const queryFn = options.queryFn as () => Promise<number>;

    await expect(queryFn()).resolves.toBe(3);
    expect(listMock).toHaveBeenCalledWith({ unreadOnly: true });
  });
});
