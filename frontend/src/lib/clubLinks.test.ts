import { describe, expect, it } from "vitest";
import {
  chatLinkError,
  cleanLinkRows,
  isHttpsLink,
  isVisibleLinkName,
  linkRowsError,
  toLinkRows,
} from "./clubLinks";

describe("toLinkRows", () => {
  it("copies saved links into rows in the same order", () => {
    const links = [
      { label: "Build log", url: "https://robotics.example.org/build-log" },
      { label: "Sign up", url: "https://forms.example.org/robotics" },
    ];

    expect(toLinkRows(links)).toEqual(links);
  });

  it("returns no rows when the club has no links", () => {
    expect(toLinkRows(undefined)).toEqual([]);
    expect(toLinkRows([])).toEqual([]);
  });
});

describe("cleanLinkRows", () => {
  it("trims both boxes and drops rows where both boxes are blank", () => {
    const rows = [
      { label: "  Build log ", url: " https://robotics.example.org/build-log " },
      { label: "   ", url: "" },
      { label: "", url: "  " },
    ];

    expect(cleanLinkRows(rows)).toEqual([
      { label: "Build log", url: "https://robotics.example.org/build-log" },
    ]);
  });

  it("keeps a half-filled row so the officer can be told what is missing", () => {
    expect(cleanLinkRows([{ label: "Sign up", url: "" }])).toEqual([{ label: "Sign up", url: "" }]);
  });
});

const LINK_ADDRESS_MESSAGE = "Check this link. It must be a full https:// address with no spaces.";

describe("linkRowsError", () => {
  it("accepts no rows and up to three complete https links", () => {
    expect(linkRowsError([])).toBeNull();
    expect(
      linkRowsError([
        { label: "One", url: "https://example.org/1" },
        { label: "Two", url: "https://example.org/2" },
        { label: "Three", url: "https://example.org/3" },
      ]),
    ).toBeNull();
  });

  it("refuses a fourth link", () => {
    const four = Array.from({ length: 4 }, (_, index) => ({
      label: `Link ${index}`,
      url: `https://example.org/${index}`,
    }));

    expect(linkRowsError(four)).toBe("Add up to 3 links.");
  });

  it("asks for both boxes when a row is half filled", () => {
    expect(linkRowsError([{ label: "Sign up", url: "" }])).toBe(
      "Fill in both the name and the link, or remove the row.",
    );
    expect(linkRowsError([{ label: "", url: "https://example.org" }])).toBe(
      "Fill in both the name and the link, or remove the row.",
    );
  });

  it("refuses a name longer than 40 characters", () => {
    expect(linkRowsError([{ label: "x".repeat(41), url: "https://example.org" }])).toBe(
      "Keep link names to 40 characters or fewer.",
    );
    expect(linkRowsError([{ label: "x".repeat(40), url: "https://example.org" }])).toBeNull();
  });

  it("refuses a name with no visible text, a line break or a hidden character", () => {
    const message =
      "Use visible characters in the link name, with no line breaks or hidden characters.";
    for (const label of ["\u200b", "\u200b \u200c", "Build\u202elog", "Build\nlog"]) {
      expect(linkRowsError([{ label, url: "https://example.org" }])).toBe(message);
    }
  });

  it("refuses links that are not https", () => {
    for (const url of ["http://example.org", "javascript:alert(1)", "example.org"]) {
      expect(linkRowsError([{ label: "Site", url }])).toBe(LINK_ADDRESS_MESSAGE);
    }
  });
});

describe("address shape, as the API checks it", () => {
  it("refuses a space, a dotless host and an underscore in the host", () => {
    for (const url of [
      "https://example.org/a b",
      "https://intranet/x",
      "https://my_club.example.org/",
    ]) {
      expect(isHttpsLink(url)).toBe(false);
      expect(linkRowsError([{ label: "Site", url }])).toBe(LINK_ADDRESS_MESSAGE);
      expect(chatLinkError(url)).toBe(LINK_ADDRESS_MESSAGE);
    }
  });

  it("accepts localhost, an IPv4 address and an IPv6 address, as the API does", () => {
    for (const url of ["https://localhost:8443/x", "https://192.168.0.10/x", "https://[::1]/"]) {
      expect(isHttpsLink(url)).toBe(true);
    }
  });
});

describe("chatLinkError", () => {
  it("accepts a blank link, which clears the chat link", () => {
    expect(chatLinkError("")).toBeNull();
    expect(chatLinkError("   ")).toBeNull();
  });

  it("accepts an https link and refuses anything else", () => {
    expect(chatLinkError(" https://chat.example.org/robotics ")).toBeNull();
    expect(chatLinkError("http://chat.example.org")).toBe(LINK_ADDRESS_MESSAGE);
  });
});

describe("isVisibleLinkName", () => {
  it("accepts ordinary names, including accents and symbols", () => {
    expect(isVisibleLinkName("Build log")).toBe(true);
    expect(isVisibleLinkName("Café & co.")).toBe(true);
  });

  it("refuses a blank name and hidden characters", () => {
    expect(isVisibleLinkName("\u200b")).toBe(false);
    expect(isVisibleLinkName("\t")).toBe(false);
    expect(isVisibleLinkName("a\u202eb")).toBe(false);
  });
});

describe("isHttpsLink", () => {
  it("only passes absolute https URLs", () => {
    expect(isHttpsLink("https://example.org/path?q=1")).toBe(true);
    expect(isHttpsLink("HTTPS://example.org")).toBe(true);
    expect(isHttpsLink("http://example.org")).toBe(false);
    expect(isHttpsLink("/relative")).toBe(false);
  });
});
