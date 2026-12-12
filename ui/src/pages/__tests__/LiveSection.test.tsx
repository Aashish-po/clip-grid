import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveSection from "../LiveSection";
import type { LiveStream } from "../../types/live";

// ---------------------------------------------------------------------------
// 1. Mock native fetch (LiveSection calls fetch directly, not apiFetch)
// ---------------------------------------------------------------------------

const mockFetch = vi.fn() as ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.stubGlobal("fetch", mockFetch);
  mockFetch.mockReset();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

// ---------------------------------------------------------------------------
// 2. Fixtures & Route Spy
// ---------------------------------------------------------------------------

const INITIAL_STREAMS: LiveStream[] = [
  {
    id: "live_stream_1",
    title: "Ranked Finals Broadcast",
    creator_name: "ProCaster",
    platform: "twitch",
    source_url: "https://twitch.tv/procaster",
    hls_url: "https://cdn.example.com/live/stream1.m3u8",
    status: "live",
  },
];

const UPDATED_STREAMS: LiveStream[] = [
  ...INITIAL_STREAMS,
  {
    id: "live_stream_2",
    title: "Late Night Dev Stream",
    creator_name: "CodeLive",
    platform: "youtube",
    source_url: "https://youtube.com/@codelive",
    hls_url: "https://cdn.example.com/live/stream2.m3u8",
    status: "live",
  },
];

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function ConsoleRouteSpy() {
  const location = useLocation();
  const routedStream = (location.state as { stream?: LiveStream } | null)
    ?.stream;
  return (
    <div data-testid="console-destination">
      <span data-testid="dest-path">
        {location.pathname}
        {location.search}
      </span>
      <span data-testid="dest-state-id">{routedStream?.id ?? "none"}</span>
    </div>
  );
}

function renderLiveSection(initialEntry = "/app/live") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/app/live" element={<LiveSection />} />
        <Route path="/app/live-console" element={<ConsoleRouteSpy />} />
      </Routes>
    </MemoryRouter>,
  );
}

// ---------------------------------------------------------------------------
// 3. Test Cases
// ---------------------------------------------------------------------------

describe("LiveSection", () => {
  it("fetches active live streams on mount and renders stream metadata", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(INITIAL_STREAMS)));

    renderLiveSection();

    expect(await screen.findByText("Ranked Finals Broadcast")).toBeInTheDocument();
    expect(screen.getByText(/ProCaster/i)).toBeInTheDocument();
    expect(screen.getByText(/twitch/i)).toBeInTheDocument();
    expect(screen.getByText("LIVE")).toBeInTheDocument();

    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(mockFetch).toHaveBeenCalledWith("/api/live/streams");
  });

  it("renders an empty state when no live streams are returned", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse([])));

    renderLiveSection();

    // Wait for the fetch to resolve and React to re-render the empty state
    await waitFor(() => {
      expect(screen.getByText(/No active streams found/i)).toBeInTheDocument();
    });

    expect(
      screen.queryByText("Ranked Finals Broadcast"),
    ).not.toBeInTheDocument();
  });

  it("polls /api/live/streams every 10 seconds and updates the rendered stream list", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    mockFetch
      .mockResolvedValueOnce(jsonResponse(INITIAL_STREAMS))
      .mockResolvedValueOnce(jsonResponse(UPDATED_STREAMS))
      .mockResolvedValue(jsonResponse([]));

    const { unmount } = renderLiveSection();

    // 1. Initial mount fetch
    expect(await screen.findByText("Ranked Finals Broadcast")).toBeInTheDocument();
    expect(screen.queryByText("Late Night Dev Stream")).not.toBeInTheDocument();
    expect(mockFetch).toHaveBeenCalledTimes(1);

    // 2. Advance 10 seconds -> second stream appears
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });

    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("Late Night Dev Stream")).toBeInTheDocument();
    expect(screen.getByText(/CodeLive/i)).toBeInTheDocument();

    // 3. Advance another 10 seconds -> streams end and disappear
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });

    expect(mockFetch).toHaveBeenCalledTimes(3);
    await waitFor(() => {
      expect(screen.getByText(/No active streams found/i)).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.queryByText("Ranked Finals Broadcast")).not.toBeInTheDocument();
    });

    // 4. Unmounting stops the 10-second interval
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(mockFetch).toHaveBeenCalledTimes(3);
  });

  it("navigates to /app/live-console?streamId=<id> with stream state when a stream card is clicked", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(INITIAL_STREAMS)));

    renderLiveSection();

    const streamTitle = await screen.findByText("Ranked Finals Broadcast");
    // The card div wraps the title; clicking the title bubbles to the div's onClick
    const clickableTarget = streamTitle.closest("div")!;

    fireEvent.click(clickableTarget);

    const dest = await screen.findByTestId("console-destination");
    expect(dest).toBeInTheDocument();
    expect(screen.getByTestId("dest-path")).toHaveTextContent(
      "/app/live-console?streamId=live_stream_1",
    );
    expect(screen.getByTestId("dest-state-id")).toHaveTextContent(
      "live_stream_1",
    );
  });

  it("navigates to /app/live-console when 'Open Live Console →' link inside a card is clicked", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(INITIAL_STREAMS)));

    renderLiveSection();

    const openLink = await screen.findByText(/Open Live Console →/i);
    fireEvent.click(openLink);

    const dest = await screen.findByTestId("console-destination");
    expect(dest).toBeInTheDocument();
    expect(screen.getByTestId("dest-path")).toHaveTextContent(
      "/app/live-console?streamId=live_stream_1",
    );
    expect(screen.getByTestId("dest-state-id")).toHaveTextContent(
      "live_stream_1",
    );
  });

  it("submits a new stream URL via POST /api/live/streams and navigates to LiveConsole", async () => {
    const createdStream: LiveStream = {
      id: "live_new_99",
      title: "Championship Stream",
      creator_name: "ArenaLive",
      platform: "youtube",
      source_url: "https://youtube.com/@ArenaLive/live",
      hls_url: "https://cdn.example.com/live/champ.m3u8",
      status: "live",
    };

    mockFetch
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(jsonResponse(createdStream));

    renderLiveSection();

    const urlInput = await screen.findByPlaceholderText(
      /youtube\.com|twitch\.tv|stream url|paste.*url/i,
    );
    fireEvent.change(urlInput, {
      target: { value: "https://www.youtube.com/@ArenaLive/live" },
    });

    const submitBtn = screen.getByRole("button", {
      name: /connect|add stream|watch|start/i,
    });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(mockFetch).toHaveBeenCalledWith(
        "/api/live/streams",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({
            url: "https://www.youtube.com/@ArenaLive/live",
          }),
        }),
      );
    });

    const dest = await screen.findByTestId("console-destination");
    expect(dest).toBeInTheDocument();
    expect(screen.getByTestId("dest-path")).toHaveTextContent(
      "/app/live-console?streamId=live_new_99",
    );
    expect(screen.getByTestId("dest-state-id")).toHaveTextContent("live_new_99");
  });

  it("displays an error alert and stays on LiveSection when POST returns a non-2xx response", async () => {
    mockFetch
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(
        jsonResponse({ detail: "Could not resolve live stream" }, 400),
      );

    renderLiveSection();

    const urlInput = await screen.findByPlaceholderText(
      /youtube\.com|twitch\.tv|stream url|paste.*url/i,
    );
    fireEvent.change(urlInput, {
      target: { value: "https://example.com/invalid-stream" },
    });

    const submitBtn = screen.getByRole("button", {
      name: /connect|add stream|watch|start/i,
    });
    fireEvent.click(submitBtn);

    const alert = await screen.findByText(/Could not resolve live stream/i);
    expect(alert).toBeInTheDocument();
    expect(screen.queryByTestId("console-destination")).not.toBeInTheDocument();
  });

  it("displays an error alert and stays on LiveSection when the POST fetch rejects", async () => {
    mockFetch
      .mockResolvedValueOnce(jsonResponse([]))
      .mockRejectedValueOnce(new Error("Could not resolve live stream"));

    renderLiveSection();

    const urlInput = await screen.findByPlaceholderText(
      /youtube\.com|twitch\.tv|stream url|paste.*url/i,
    );
    fireEvent.change(urlInput, {
      target: { value: "https://example.com/invalid-stream" },
    });

    fireEvent.click(
      screen.getByRole("button", {
        name: /connect|add stream|watch|start/i,
      }),
    );

    expect(
      await screen.findByText(/Could not resolve live stream/i),
    );
    expect(screen.queryByTestId("console-destination")).not.toBeInTheDocument();
  });

  it("removes a stream when its Remove button is clicked", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(INITIAL_STREAMS)));

    renderLiveSection();

    const removeBtn = await screen.findByRole("button", {
      name: /Remove Ranked Finals Broadcast/i,
    });
    fireEvent.click(removeBtn);

    await waitFor(() => {
      expect(mockFetch).toHaveBeenCalledWith(
        "/api/live/streams/live_stream_1",
        expect.objectContaining({ method: "DELETE" }),
      );
    });
    await waitFor(() => {
      expect(
        screen.queryByText("Ranked Finals Broadcast"),
      ).not.toBeInTheDocument();
    });
  });

  it("clears all streams when Clear All is clicked", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(INITIAL_STREAMS)));

    renderLiveSection();

    const clearBtn = await screen.findByRole("button", { name: /Clear All/i });
    fireEvent.click(clearBtn);

    await waitFor(() => {
      expect(mockFetch).toHaveBeenCalledWith(
        "/api/live/streams",
        expect.objectContaining({ method: "DELETE" }),
      );
    });
    await waitFor(() => {
      expect(
        screen.getByText(/No active streams found/i),
      ).toBeInTheDocument();
    });
  });
});
