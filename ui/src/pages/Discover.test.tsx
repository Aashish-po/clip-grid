/* Check channel discovery.

Cover an empty search, saving a selected result to Creators, and TikTok live
playing through the HLS proxy since the page CSP only allows media from the app. */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Discover from "./Discover";

vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  apiFetch: vi.fn(),
}));

class MockHls {
  static instances: MockHls[] = [];
  static Events = { MANIFEST_PARSED: "hlsManifestParsed" };
  static isSupported = vi.fn(() => true);
  loadSource = vi.fn();
  attachMedia = vi.fn();
  on = vi.fn();
  destroy = vi.fn();
  constructor() {
    MockHls.instances.push(this);
  }
}

vi.mock("hls.js", () => ({ default: MockHls }));

it("shows empty search results and saves a selected channel to Creators", async () => {
  const stream = {
    key: "one",
    name: "Studio One",
    viewers: 20,
    platform: "twitch",
    channels: { twitch: "https://twitch.tv/one" },
    lang: "en",
  };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/creator-profiles")
      return options?.method === "POST" ? { id: "one" } : [];
    if (path === "/api/discover/famous") return { streamers: [], groups: {} };
    return {
      streams: path.endsWith("?q=one") ? [stream] : [],
      langs: { en: "English" },
    };
  });
  render(
    <MemoryRouter>
      <Discover />
    </MemoryRouter>,
  );
  const input = screen.getByPlaceholderText(/Search a channel/);
  function search(value: string) {
    fireEvent.change(input, { target: { value } });
    fireEvent.submit(input.closest("form")!);
  }
  search("missing");
  expect(await screen.findByText(/No matching streams/)).toBeVisible();
  search("one");
  fireEvent.click(
    await screen.findByLabelText("Add Studio One to your creators"),
  );
  expect(await screen.findByText(/Studio One was added/)).toBeVisible();
  expect(apiFetch).toHaveBeenCalledWith(
    "/api/creator-profiles",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({
        name: stream.name,
        channel: stream.channels.twitch,
        channels: stream.channels,
        lang: "en",
      }),
    }),
  );
});

it("plays a TikTok live stream through the HLS proxy", async () => {
  const hls = "https://pull.tiktok.example/room/origin.m3u8";
  const stream = {
    key: "tiktok:123",
    name: "TT Live",
    viewers: 5,
    platform: "tiktok",
    channels: { tiktok: "https://www.tiktok.com/@tt/live" },
    lang: "en",
    thumb: "",
    pic: "",
    followers: 0,
    gated: false,
    hls,
  };
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (path === "/api/discover/famous") return { streamers: [], groups: {} };
    return { streams: [stream], langs: { en: "English" } };
  });
  MockHls.instances = [];
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  render(
    <MemoryRouter>
      <Discover />
    </MemoryRouter>,
  );
  expect((await screen.findAllByText("TT Live")).length).toBeGreaterThan(0);
  // The stage selects the first row once it loads; jsdom has no media stack, so hls.js is the path taken.
  await waitFor(() => {
    const instance = MockHls.instances.find(
      (i) => i.loadSource.mock.calls.length > 0,
    );
    expect(instance?.loadSource).toHaveBeenCalledWith(
      `/api/live/proxy.m3u8?url=${encodeURIComponent(hls)}`,
    );
  });
});
