import { afterEach, describe, expect, it, vi } from "vitest";

import { getHistoryPage, setAccessTokenProvider } from "@/lib/api";

afterEach(() => {
  setAccessTokenProvider(null);
  vi.unstubAllGlobals();
});

describe("authenticated history pagination", () => {
  it("sends the access token on the first page and when following a cursor", async () => {
    const cursor = "example-cursor_-";
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ items: [], next_cursor: cursor }))
      .mockResolvedValueOnce(Response.json({ items: [], next_cursor: null }));
    vi.stubGlobal("fetch", fetchMock);
    const tokenProvider = vi.fn()
      .mockResolvedValueOnce("first-access-token")
      .mockResolvedValueOnce("refreshed-access-token");
    setAccessTokenProvider(tokenProvider);

    const first = await getHistoryPage(20);
    await getHistoryPage(20, first.next_cursor);

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      expect.stringContaining("/history?paginated=true&limit=20"),
      { method: "GET", headers: { Authorization: "Bearer first-access-token" } },
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringContaining("/history?paginated=true&limit=20&cursor=example-cursor_-"),
      { method: "GET", headers: { Authorization: "Bearer refreshed-access-token" } },
    );
  });

  it("fails before issuing a network request when there is no token", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(getHistoryPage()).rejects.toThrow("Sign in is required");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
