/* Check live playback and clip capture.

Simulate stream changes, playback delays, retryable errors and status updates
that link completed clips to the Inbox. */

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  act,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LiveConsole from "./LiveConsole";
import { apiFetch } from "../lib/api";

vi.mock("../lib/api", () => ({
  apiFetch: vi.fn(),
}));

const fetchLiveStatus = vi.fn();
const requestLiveClip = vi.fn();

type EventHandler = (event: string, data?: unknown) => void;

class MockHls {
  static instances: MockHls[] = [];
  static isSupported = vi.fn(() => true);
  static Events = {
    MANIFEST_PARSED: "hlsManifestParsed",
    ERROR: "hlsError",
  };
  static ErrorTypes = {
    NETWORK_ERROR: "networkError",
    MEDIA_ERROR: "mediaError",
    OTHER_ERROR: "otherError",
  };

  config: Record<string, unknown>;
  handlers = new Map<string, Set<EventHandler>>();
  liveSyncPosition: number | null = 120.0;
  loadSource = vi.fn();
  attachMedia = vi.fn();
  startLoad = vi.fn();
  recoverMediaError = vi.fn();
  swapAudioCodec = vi.fn();
  destroy = vi.fn();

  constructor(config: Record<string, unknown> = {}) {
    this.config = config;
    MockHls.instances.push(this);
  }

  on(event: string, handler: EventHandler) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event)!.add(handler);
  }

  emit(event: string, data?: unknown) {
    for (const handler of this.handlers.get(event) ?? []) {
      handler(event, data);
    }
  }
}

vi.mock("hls.js", () => ({
  default: MockHls,
}));

const STREAMS = [
  {
    id: "stream-1",
    title: "Morning Tech Keynote",
    creator_name: "DevChannel",
    platform: "youtube",
    source_url: "https://youtube.com/@devchannel/live",
    hls_url: "https://cdn.example.com/live/stream1.m3u8",
    status: "live",
  },
  {
    id: "stream-2",
    title: "Evening Speedrun",
    creator_name: "SpeedGamer",
    platform: "twitch",
    source_url: "https://twitch.tv/speedgamer",
    hls_url: "https://cdn.example.com/live/stream2.m3u8",
    status: "live",
  },
];

function renderConsole(initialEntry = "/app/live-console?streamId=stream-1") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/app/live-console" element={<LiveConsole />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  MockHls.instances = [];
  MockHls.isSupported.mockReturnValue(true);

  vi.mocked(apiFetch).mockImplementation(async (url, options) => {
    const method = options?.method ?? "GET";
    if (method === "GET" && url === "/api/live/streams") return STREAMS;
    const stream = STREAMS.find(
      (s) => url === `/api/live/streams/${s.id}/status`,
    );
    if (method === "GET" && stream)
      return fetchLiveStatus(stream.id, options?.signal);
    if (method === "POST" && url === "/api/live/streams/stream-1/clip") {
      return requestLiveClip(JSON.parse(String(options?.body)));
    }
    throw new Error(`Unexpected ${method} ${url}`);
  });
  vi.mocked(fetchLiveStatus).mockResolvedValue({
    jobId: "stream-1",
    state: "recording",
    isRecording: true,
    observedAt: "2026-12-09T02:45:00.000Z",
    elapsedSeconds: 180,
    bufferSeconds: 75,
    analysisEveryMin: 1,
    pendingClips: 0,
    level: [],
    chat: [],
    verdicts: [],
    manualRequests: [],
    checks: 0,
    skipped: 0,
    tokens: 0,
    words: 0,
    limits: {
      maxClipSeconds: 90,
      analysisEveryMinOptions: [1, 2, 5],
    },
  });

  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("LiveConsole", () => {
  it("enables capture again after a failed request", async () => {
    requestLiveClip.mockRejectedValueOnce(new Error("Buffer unavailable"));
    renderConsole();
    fireEvent.click(
      await screen.findByRole("button", { name: "Clip Last 30s" }),
    );
    expect(await screen.findByText("Buffer unavailable")).toBeVisible();
    expect(screen.getByRole("button", { name: "Clip Last 30s" })).toBeEnabled();
  });
  it("routes playbackUrl through proxy.m3u8 with stream_id and tears down on channel switch", async () => {
    renderConsole("/app/live-console?streamId=stream-1");

    await waitFor(() => {
      expect(MockHls.instances).toHaveLength(1);
    });

    const firstHls = MockHls.instances[0];
    expect(firstHls.loadSource).toHaveBeenCalledWith(
      `/api/live/proxy.m3u8?url=${encodeURIComponent(STREAMS[0].hls_url)}&stream_id=stream-1`,
    );
    expect(firstHls.attachMedia).toHaveBeenCalledTimes(1);

    act(() => {
      firstHls.emit(MockHls.Events.MANIFEST_PARSED);
    });
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();

    const secondChannelBtn = await screen.findByRole("button", {
      name: /Evening Speedrun/i,
    });
    fireEvent.click(secondChannelBtn);

    await waitFor(() => {
      expect(MockHls.instances).toHaveLength(2);
    });

    expect(firstHls.destroy).toHaveBeenCalledTimes(1);

    const secondHls = MockHls.instances[1];
    expect(secondHls.loadSource).toHaveBeenCalledWith(
      `/api/live/proxy.m3u8?url=${encodeURIComponent(STREAMS[1].hls_url)}&stream_id=stream-2`,
    );
    expect(
      screen.getByRole("heading", { name: "Evening Speedrun" }),
    ).toBeInTheDocument();
  });

  it("displays live-edge latency, reveals Jump to Live when drift exceeds 5s, and seeks to liveSyncPosition", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { container } = renderConsole("/app/live-console?streamId=stream-1");

    await waitFor(() => {
      expect(MockHls.instances).toHaveLength(1);
    });

    const hls = MockHls.instances[0];
    const video = container.querySelector("video");
    if (!video) throw new Error("Video element not found");
    Object.defineProperty(video, "readyState", {
      value: 4,
      configurable: true,
    });
    video.currentTime = 118.2;
    hls.liveSyncPosition = 120.0;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(await screen.findByText(/LIVE \(1\.8s\)/i)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Jump to Live" }),
    ).not.toBeInTheDocument();

    hls.liveSyncPosition = 132.7;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(await screen.findByText(/14\.5s behind live/i)).toBeInTheDocument();
    const jumpBtn = screen.getByRole("button", { name: "Jump to Live" });
    fireEvent.click(jumpBtn);

    expect(video.currentTime).toBe(132.7);
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: "Jump to Live" }),
    ).not.toBeInTheDocument();
  });

  it("recovers from bounded errors, shows alert overlay on exhaustion, and recovers on Retry Stream", async () => {
    renderConsole("/app/live-console?streamId=stream-1");

    await waitFor(() => {
      expect(MockHls.instances).toHaveLength(1);
    });
    const firstHls = MockHls.instances[0];

    act(() => {
      firstHls.emit(MockHls.Events.ERROR, {
        fatal: false,
        type: MockHls.ErrorTypes.NETWORK_ERROR,
      });
    });
    expect(firstHls.startLoad).not.toHaveBeenCalled();

    act(() => {
      firstHls.emit(MockHls.Events.ERROR, {
        fatal: true,
        type: MockHls.ErrorTypes.MEDIA_ERROR,
      });
    });
    expect(firstHls.recoverMediaError).toHaveBeenCalledTimes(1);

    act(() => {
      for (let i = 0; i < 4; i += 1) {
        firstHls.emit(MockHls.Events.ERROR, {
          fatal: true,
          type: MockHls.ErrorTypes.NETWORK_ERROR,
        });
      }
    });

    expect(firstHls.startLoad).toHaveBeenCalledTimes(3);
    expect(firstHls.destroy).toHaveBeenCalled();
    expect(
      await screen.findByText(/Live stream disconnected or buffer warming up/i),
    ).toBeInTheDocument();

    const retryBtn = screen.getByRole("button", { name: "Retry Stream" });
    fireEvent.click(retryBtn);

    await waitFor(() => {
      expect(MockHls.instances).toHaveLength(2);
    });

    const retriedHls = MockHls.instances[1];
    expect(retriedHls.loadSource).toHaveBeenCalledWith(
      `/api/live/proxy.m3u8?url=${encodeURIComponent(STREAMS[0].hls_url)}&stream_id=stream-1`,
    );
    expect(
      screen.queryByText(/Live stream disconnected or buffer warming up/i),
    ).not.toBeInTheDocument();
  });

  it("handles clip capture loading state, disables buttons while in-flight, and displays confirmation toast", async () => {
    let resolveClip!: (value: {
      job_id: string;
      status: string;
      clip_id: string | null;
      replayed: boolean;
    }) => void;
    vi.mocked(requestLiveClip).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveClip = resolve;
        }),
    );

    renderConsole("/app/live-console?streamId=stream-1");

    const clip30Btn = await screen.findByRole("button", {
      name: "Clip Last 30s",
    });
    const clip60Btn = screen.getByRole("button", { name: "Clip Last 60s" });
    const clip90Btn = screen.getByRole("button", { name: "Clip Last 90s" });

    fireEvent.click(clip60Btn);

    expect(
      await screen.findByRole("button", { name: "Capturing..." }),
    ).toBeDisabled();
    expect(clip30Btn).toBeDisabled();
    expect(clip90Btn).toBeDisabled();

    expect(requestLiveClip).toHaveBeenCalledWith({
      duration_sec: 60,
      request_id: expect.any(String),
    });

    await act(async () => {
      resolveClip({
        job_id: "stream-1",
        status: "completed",
        clip_id: "clip_987",
        replayed: false,
      });
    });

    expect(
      await screen.findByText(/Clip clip_987 created from last 60s!/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clip Last 60s" })).toBeEnabled();
  });

  it("renders the pendingClips badge and metadata counter from fetchLiveStatus", async () => {
    vi.mocked(fetchLiveStatus).mockResolvedValueOnce({
      jobId: "stream-1",
      state: "recording",
      isRecording: true,
      observedAt: "2026-12-09T02:45:00.000Z",
      elapsedSeconds: 240,
      bufferSeconds: 90,
      analysisEveryMin: 1,
      pendingClips: 2,
      level: [],
      chat: [],
      verdicts: [],
      manualRequests: [],
      checks: 0,
      skipped: 0,
      tokens: 0,
      words: 610,
      limits: {
        maxClipSeconds: 90,
        analysisEveryMinOptions: [1, 2, 5],
      },
    });

    renderConsole("/app/live-console?streamId=stream-1");

    expect(await screen.findByText("2 pending clips")).toBeInTheDocument();
    expect(
      screen.getByText(/Buffer: 90s • Words: 610 • AI Checks: 0/i),
    ).toBeInTheDocument();
  });

  it("renders completed manualRequests as Inbox links alongside processing and failed statuses", async () => {
    vi.mocked(fetchLiveStatus).mockResolvedValueOnce({
      jobId: "stream-1",
      state: "recording",
      isRecording: true,
      observedAt: "2026-12-09T02:45:00.000Z",
      elapsedSeconds: 300,
      bufferSeconds: 90,
      analysisEveryMin: 1,
      pendingClips: 1,
      level: [],
      chat: [],
      verdicts: [],
      manualRequests: [
        {
          requestId: "req-1",
          seconds: 30,
          state: "completed",
          clipId: "clip_alpha",
        },
        {
          requestId: "req-2",
          seconds: 60,
          state: "failed",
          clipId: null,
          error: "Encoder timeout",
        },
        {
          requestId: "req-3",
          seconds: 90,
          state: "processing",
          clipId: null,
        },
      ],
      checks: 0,
      skipped: 0,
      tokens: 0,
      words: 890,
      limits: {
        maxClipSeconds: 90,
        analysisEveryMinOptions: [1, 2, 5],
      },
    });

    renderConsole("/app/live-console?streamId=stream-1");

    const section = await screen.findByRole("region", {
      name: "Recent Live Clips",
    });
    expect(section).toBeInTheDocument();
    expect(screen.getByText("Manual Clip Captures (3)")).toBeInTheDocument();

    const clipLink = screen.getByRole("link", {
      name: /Last 30s.*#clip_alpha.*Review/i,
    });
    expect(clipLink).toHaveAttribute("href", "/app/inbox?clipId=clip_alpha");

    expect(
      screen.getByText("Last 60s failed: Encoder timeout"),
    ).toBeInTheDocument();
    expect(screen.getByText("Last 90s (processing)")).toBeInTheDocument();
  });

  it("polls fetchLiveStatus every 4 seconds and dynamically updates pendingClips and manualRequests", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    const baseStatus = {
      jobId: "stream-1",
      state: "recording" as const,
      isRecording: true,
      observedAt: "2026-12-09T02:45:00.000Z",
      elapsedSeconds: 120,
      bufferSeconds: 60,
      analysisEveryMin: 1,
      level: [],
      chat: [],
      verdicts: [],
      checks: 0,
      skipped: 0,
      tokens: 0,
      words: 300,
      limits: {
        maxClipSeconds: 90,
        analysisEveryMinOptions: [1, 2, 5],
      },
    };

    vi.mocked(fetchLiveStatus)
      .mockResolvedValueOnce({
        ...baseStatus,
        pendingClips: 1,
        manualRequests: [
          {
            requestId: "req-live-poll",
            seconds: 45,
            state: "queued",
            clipId: null,
          },
        ],
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        elapsedSeconds: 124,
        bufferSeconds: 64,
        words: 325,
        pendingClips: 1,
        manualRequests: [
          {
            requestId: "req-live-poll",
            seconds: 45,
            state: "processing",
            clipId: null,
          },
        ],
      })
      .mockResolvedValue({
        ...baseStatus,
        elapsedSeconds: 128,
        bufferSeconds: 68,
        words: 350,
        pendingClips: 0,
        manualRequests: [
          {
            requestId: "req-live-poll",
            seconds: 45,
            state: "completed",
            clipId: "clip_poll_42",
          },
        ],
      });

    const { unmount } = renderConsole("/app/live-console?streamId=stream-1");

    expect(await screen.findByText("1 pending clip")).toBeInTheDocument();
    expect(screen.getByText("Last 45s (queued)")).toBeInTheDocument();
    expect(fetchLiveStatus).toHaveBeenCalledTimes(1);
    expect(fetchLiveStatus).toHaveBeenCalledWith(
      "stream-1",
      expect.any(AbortSignal),
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000);
    });

    expect(fetchLiveStatus).toHaveBeenCalledTimes(2);
    expect(
      await screen.findByText("Last 45s (processing)"),
    ).toBeInTheDocument();
    expect(screen.getByText("1 pending clip")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000);
    });

    expect(fetchLiveStatus).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("1 pending clip")).not.toBeInTheDocument();
    expect(
      screen.getByText(/Buffer: 68s • Words: 350 • AI Checks: 0/i),
    ).toBeInTheDocument();

    const reviewLink = await screen.findByRole("link", {
      name: /Last 45s.*#clip_poll_42.*Review/i,
    });
    expect(reviewLink).toHaveAttribute(
      "href",
      "/app/inbox?clipId=clip_poll_42",
    );

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8_000);
    });
    expect(fetchLiveStatus).toHaveBeenCalledTimes(3);
  });
});
