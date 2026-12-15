/* Check channel discovery.

Cover an empty search and saving a selected result to Creators. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Discover from "./Discover";

vi.mock("../lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("../lib/api")>(), apiFetch: vi.fn(),
}));

it("shows empty search results and saves a selected channel to Creators", async () => {
  const stream = { key: "one", name: "Studio One", viewers: 20, platform: "twitch", channels: { twitch: "https://twitch.tv/one" }, lang: "en" };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/creator-profiles") return options?.method === "POST" ? { id: "one" } : [];
    if (path === "/api/discover/famous") return { streamers: [], groups: {} };
    return { streams: path.endsWith("?q=one") ? [stream] : [], langs: { en: "English" } };
  });
  render(<MemoryRouter><Discover /></MemoryRouter>);
  const input = screen.getByPlaceholderText(/Search a channel/);
  function search(value: string) {
    fireEvent.change(input, { target: { value } });
    fireEvent.submit(input.closest("form")!);
  }
  search("missing");
  expect(await screen.findByText(/No matching streams/)).toBeVisible();
  search("one");
  fireEvent.click(await screen.findByLabelText("Add Studio One to your creators"));
  expect(await screen.findByText(/Studio One was added/)).toBeVisible();
  expect(apiFetch).toHaveBeenCalledWith("/api/creator-profiles", expect.objectContaining({
    method: "POST", body: JSON.stringify({ name: stream.name, channel: stream.channels.twitch, channels: stream.channels, lang: "en" }),
  }));
});
