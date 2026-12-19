/* Monitor live streams and capture recent footage.

The player tracks playback delay while status updates show which clips are ready
for review. */

import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import type Hls from "hls.js";
import {
  Activity,
  BarChart3,
  Bot,
  Flame,
  MessageSquare,
  Sparkles,
} from "lucide-react";
import { apiFetch } from "../lib/api";

interface LiveStream {
  id: string;
  title: string;
  creator_id?: string | number | null;
  creator_name: string;
  platform: "youtube" | "twitch" | "kick" | "tiktok" | "custom";
  source_url: string;
  hls_url: string;
  thumbnail_url?: string;
  viewer_count?: number;
  status: "live" | "starting" | "offline";
  started_at?: string;
}

function CreatorLogo({
  stream,
  size = "sm",
}: {
  stream: LiveStream;
  size?: "sm" | "md";
}) {
  const initial = stream.creator_name.trim().slice(0, 1).toUpperCase() || "?";
  const avatar = stream.creator_id
    ? `/api/creators/${encodeURIComponent(String(stream.creator_id))}/avatar`
    : "";
  return (
    <span
      className={`relative grid shrink-0 place-items-center overflow-hidden rounded-full bg-surface-2 font-bold text-fg-muted ${
        size === "md" ? "h-11 w-11 text-sm" : "h-9 w-9 text-xs"
      }`}
    >
      <span>{initial}</span>
      {avatar && (
        <img
          src={avatar}
          alt=""
          loading="lazy"
          className="absolute inset-0 h-full w-full object-cover"
          onError={(e) => e.currentTarget.remove()}
        />
      )}
    </span>
  );
}

const PLATFORM_LABELS: Record<string, string> = {
  youtube: "YouTube",
  twitch: "Twitch",
  kick: "Kick",
  tiktok: "TikTok",
  custom: "Custom",
  hls: "HLS",
};

const platformLabel = (value: string) =>
  PLATFORM_LABELS[value.toLowerCase()] ?? value;

type ManualRequestState = "queued" | "processing" | "completed" | "failed";

interface LiveVerdict {
  /** Stream time (seconds) the check judged. */
  t: number;
  /** e.g. "Clipped: both judges agreed", "Skipped: nobody talking". */
  result: string;
  /** Words-judge score (0-100), when the check got that far. */
  transcript?: number | null;
  /** Reaction-judge score (0-100), when the check got that far. */
  reaction?: number | null;
  trigger?: string | null;
}

interface LiveManualRequest {
  requestId: string;
  seconds: number;
  state: ManualRequestState;
  clipId: string | null;
  error?: string | null;
}

interface LiveStatus {
  jobId: string;
  state: "recording" | "stopped" | "ended";
  isRecording: boolean;
  observedAt: string;
  elapsedSeconds: number;
  bufferSeconds: number;
  analysisEveryMin: number;
  autoClip?: boolean;
  pendingClips: number;
  level: number[];
  chat: number[];
  verdicts: LiveVerdict[];
  manualRequests: LiveManualRequest[];
  checks: number;
  skipped: number;
  tokens: number;
  words: number;
  limits: {
    maxClipSeconds: number;
    analysisEveryMinOptions: number[];
  };
}

function fetchLiveStatus(
  streamId: string,
  signal?: AbortSignal,
): Promise<LiveStatus> {
  return apiFetch(`/api/live/streams/${encodeURIComponent(streamId)}/status`, {
    signal,
  });
}

function requestLiveClip(
  jobId: string,
  seconds: number,
  requestId: string,
): Promise<{
  jobId: string;
  requestId: string;
  state: ManualRequestState;
  clipId: string | null;
  replayed: boolean;
}> {
  return apiFetch(`/api/live/streams/${encodeURIComponent(jobId)}/clip`, {
    method: "POST",
    body: JSON.stringify({ duration_sec: seconds, request_id: requestId }),
  }).then((data: any) => ({
    jobId: data?.job_id ?? data?.jobId ?? jobId,
    requestId,
    state: data?.status ?? data?.state ?? "queued",
    clipId: data?.clip_id ?? data?.clipId ?? null,
    replayed: Boolean(data?.replayed),
  }));
}

const LIVE_DRIFT_THRESHOLD_SECONDS = 5;

interface VerdictEntry {
  t?: number;
  transcript?: number | null;
  reaction?: number | null;
  trigger?: string | null;
  note?: string;
  reason?: string;
  title?: string;
  accepted?: boolean;
  clipped?: boolean;
}

export function LiveConsole() {
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const routedStream = (location.state as { stream?: LiveStream } | null)
    ?.stream;

  const activeStreamId = searchParams.get("streamId");
  const activeStreamIdRef = useRef(activeStreamId);

  const [streams, setStreams] = useState<LiveStream[]>(
    routedStream ? [routedStream] : [],
  );
  const [liveStatusState, setLiveStatusState] = useState<{
    streamId: string;
    data: LiveStatus & { verdicts?: VerdictEntry[] };
  } | null>(null);
  const [playerErrorState, setPlayerErrorState] = useState<{
    key: string;
    message: string;
  } | null>(null);
  const [retryState, setRetryState] = useState<{
    streamId: string | null;
    count: number;
  }>({ streamId: null, count: 0 });
  const [liveLatencyState, setLiveLatencyState] = useState<{
    streamId: string;
    value: number;
  } | null>(null);
  const [clippingWindow, setClippingWindow] = useState<number | null>(null);
  const [savingAiFreq, setSavingAiFreq] = useState(false);
  const [statusToastState, setStatusToastState] = useState<{
    streamId: string;
    message: string;
  } | null>(null);
  const [newUrl, setNewUrl] = useState("");
  const [adding, setAdding] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [nativeHlsSupported] = useState(
    () =>
      typeof document !== "undefined" &&
      document
        .createElement("video")
        .canPlayType("application/vnd.apple.mpegurl") !== "",
  );
  const [hlsSupported, setHlsSupported] = useState<boolean | null>(null);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const hlsRef = useRef<Hls | null>(null);

  useEffect(() => {
    let cancelled = false;
    const fetchStreams = async () => {
      try {
        const data = await apiFetch<LiveStream[]>("/api/live/streams");
        if (cancelled) return;
        const list = Array.isArray(data) ? data : [];
        setStreams(list);
        if (!activeStreamIdRef.current && list.length > 0) {
          setSearchParams({ streamId: list[0].id }, { replace: true });
        }
      } catch {
        // Keep routedStream fallback
      }
    };

    void fetchStreams();
    const timer = window.setInterval(() => void fetchStreams(), 6000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [setSearchParams]);

  const currentStream =
    streams.find((s) => s.id === activeStreamId) ??
    (routedStream?.id === activeStreamId ? routedStream : streams[0]);

  const currentStreamId = currentStream?.id ?? null;

  useEffect(() => {
    activeStreamIdRef.current = currentStreamId;
  }, [currentStreamId]);

  const retryCount =
    retryState.streamId === currentStreamId ? retryState.count : 0;
  const setRetryCount = (updater: number | ((prev: number) => number)) =>
    setRetryState((prev) => {
      const base = prev.streamId === currentStreamId ? prev.count : 0;
      const count = typeof updater === "function" ? updater(base) : updater;
      return { streamId: currentStreamId, count };
    });

  const liveStatus =
    liveStatusState && liveStatusState.streamId === currentStream?.id
      ? liveStatusState.data
      : null;

  // Fall back to local rolling buffer HLS playlist once segments exist
  const effectiveHlsUrl =
    currentStream?.hls_url ||
    (currentStream?.id && (liveStatus?.bufferSeconds ?? 0) >= 6
      ? `/api/live/streams/${encodeURIComponent(currentStream.id)}/buffer.m3u8`
      : "");

  const playbackKey = `${currentStream?.id ?? ""}|${effectiveHlsUrl}|${retryCount}`;
  const unsupportedError =
    effectiveHlsUrl && hlsSupported === false && !nativeHlsSupported
      ? "HLS playback is not supported in this browser."
      : null;
  const playerError =
    unsupportedError ??
    (playerErrorState?.key === playbackKey ? playerErrorState.message : null);
  const liveLatency =
    liveLatencyState &&
    liveLatencyState.streamId === currentStream?.id &&
    effectiveHlsUrl &&
    !playerError
      ? liveLatencyState.value
      : null;
  const statusToast =
    statusToastState && statusToastState.streamId === currentStream?.id
      ? statusToastState.message
      : null;

  useEffect(() => {
    const streamId = currentStream?.id;
    if (!streamId) return;
    const controller = new AbortController();
    const poll = () => {
      void fetchLiveStatus(streamId, controller.signal)
        .then((data) => setLiveStatusState({ streamId, data }))
        .catch(() => {});
    };
    poll();
    const timer = window.setInterval(poll, 3000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [currentStream?.id]);

  useEffect(() => {
    const streamId = currentStream?.id;
    if (!streamId || !effectiveHlsUrl || playerError) return;

    const measureLatency = () => {
      const video = videoRef.current;
      if (!video || video.readyState < 2) return;

      const syncPos = hlsRef.current?.liveSyncPosition;
      if (typeof syncPos === "number" && Number.isFinite(syncPos)) {
        setLiveLatencyState({
          streamId,
          value: Math.max(0, syncPos - video.currentTime),
        });
        return;
      }

      if (video.seekable.length > 0) {
        const edge = video.seekable.end(video.seekable.length - 1);
        setLiveLatencyState({
          streamId,
          value: Math.max(0, edge - video.currentTime),
        });
      }
    };

    const timer = window.setInterval(measureLatency, 500);
    return () => window.clearInterval(timer);
  }, [currentStream?.id, effectiveHlsUrl, playerError, retryCount]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !effectiveHlsUrl || !currentStream?.id) return;

    if (hlsRef.current) {
      hlsRef.current.destroy();
      hlsRef.current = null;
    }

    const setupKey = `${currentStream.id}|${effectiveHlsUrl}|${retryCount}`;
    const encodedStreamId = encodeURIComponent(currentStream.id);
    const playbackUrl = effectiveHlsUrl.startsWith("/api/live/")
      ? effectiveHlsUrl.includes("buffer.m3u8") ||
        effectiveHlsUrl.includes("stream_id=")
        ? effectiveHlsUrl
        : `${effectiveHlsUrl}${effectiveHlsUrl.includes("?") ? "&" : "?"}stream_id=${encodedStreamId}`
      : `/api/live/proxy.m3u8?url=${encodeURIComponent(effectiveHlsUrl)}&stream_id=${encodedStreamId}`;

    let cancelled = false;
    let hls: Hls | null = null;
    let nativeCleanup: (() => void) | undefined;

    const startNativePlayback = () => {
      const onNativeError = () =>
        setPlayerErrorState({
          key: setupKey,
          message: "Live stream disconnected or buffer warming up.",
        });
      video.addEventListener("error", onNativeError);
      video.src = playbackUrl;
      video.play().catch(() => {});

      return () => {
        video.removeEventListener("error", onNativeError);
        video.pause();
        video.removeAttribute("src");
        video.load();
      };
    };

    void import("hls.js")
      .then(({ default: HlsCtor }) => {
        if (cancelled) return;
        const supported = HlsCtor.isSupported();
        setHlsSupported(supported);
        if (!supported) {
          nativeCleanup = startNativePlayback();
          return;
        }

        let networkRetries = 0;
        let mediaRetries = 0;

        const hlsInstance = new HlsCtor({
          enableWorker: true,
          lowLatencyMode: true,
          backBufferLength: 90,
          liveSyncDurationCount: 3,
          liveMaxLatencyDurationCount: 6,
          maxLiveSyncPlaybackRate: 1.5,
        });
        hls = hlsInstance;
        hlsRef.current = hlsInstance;

        hlsInstance.loadSource(playbackUrl);
        hlsInstance.attachMedia(video);

        hlsInstance.on(HlsCtor.Events.MANIFEST_PARSED, () => {
          networkRetries = 0;
          setPlayerErrorState(null);
          video.play().catch(() => {
            video.muted = true;
            video.play().catch(() => {});
          });
        });

        hlsInstance.on(HlsCtor.Events.ERROR, (_event, data) => {
          if (!data.fatal) return;
          if (
            data.type === HlsCtor.ErrorTypes.NETWORK_ERROR &&
            networkRetries < 3
          ) {
            networkRetries += 1;
            hlsInstance.startLoad();
          } else if (
            data.type === HlsCtor.ErrorTypes.MEDIA_ERROR &&
            mediaRetries < 2
          ) {
            mediaRetries += 1;
            if (mediaRetries === 2) hlsInstance.swapAudioCodec();
            hlsInstance.recoverMediaError();
          } else {
            setPlayerErrorState({
              key: setupKey,
              message: "Live stream disconnected or buffer warming up.",
            });
            hlsInstance.destroy();
            hlsRef.current = null;
            if (hls === hlsInstance) hls = null;
          }
        });
      })
      .catch(() => {
        if (cancelled) return;
        setHlsSupported(false);
        nativeCleanup = startNativePlayback();
      });

    return () => {
      cancelled = true;
      hls?.destroy();
      if (hlsRef.current === hls) hlsRef.current = null;
      nativeCleanup?.();
    };
  }, [currentStream?.id, effectiveHlsUrl, retryCount]);

  const handleRetryStream = () => setRetryCount((prev) => prev + 1);

  const handleJumpToLive = () => {
    const video = videoRef.current;
    if (!video) return;
    const syncPos = hlsRef.current?.liveSyncPosition;
    if (typeof syncPos === "number" && Number.isFinite(syncPos)) {
      video.currentTime = syncPos;
    } else if (video.seekable.length > 0) {
      video.currentTime = video.seekable.end(video.seekable.length - 1);
    }
    setLiveLatencyState((prev) => (prev ? { ...prev, value: 0 } : prev));
    video.play().catch(() => {});
  };

  const handleUpdateAiInterval = async (minutes: number) => {
    if (!currentStream || savingAiFreq) return;
    setSavingAiFreq(true);
    try {
      await apiFetch(
        `/api/live/${encodeURIComponent(currentStream.id)}/settings`,
        {
          method: "PATCH",
          body: JSON.stringify({ analysisEveryMin: minutes }),
        },
      );
      setStatusToastState({
        streamId: currentStream.id,
        message: `AI auto-clipper will evaluate transcript & loudness spikes every ${minutes} min.`,
      });
    } catch (err) {
      setStatusToastState({
        streamId: currentStream.id,
        message:
          err instanceof Error ? err.message : "Could not update AI interval.",
      });
    } finally {
      setSavingAiFreq(false);
    }
  };

  const handleClipLastSeconds = async (seconds: number) => {
    if (!currentStream) return;
    const targetStreamId = currentStream.id;
    setClippingWindow(seconds);
    setStatusToastState(null);
    try {
      const requestId =
        typeof crypto !== "undefined" && crypto.randomUUID
          ? crypto.randomUUID()
          : `req-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      const res = await requestLiveClip(targetStreamId, seconds, requestId);
      if (activeStreamIdRef.current !== targetStreamId) return;
      setStatusToastState({
        streamId: targetStreamId,
        message: res.clipId
          ? `Clip ${res.clipId} created from last ${seconds}s! Open Inbox to review.`
          : `Queued last ${seconds}s from rolling buffer (${res.state}).`,
      });
    } catch (err) {
      if (activeStreamIdRef.current !== targetStreamId) return;
      setStatusToastState({
        streamId: targetStreamId,
        message:
          err instanceof Error ? err.message : "Failed to capture live clip.",
      });
    } finally {
      setClippingWindow(null);
    }
  };

  const handleAddStream = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newUrl.trim()) return;
    setAdding(true);
    setErrorMsg("");
    try {
      const res = await apiFetch<LiveStream>("/api/live/streams", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: newUrl.trim() }),
      });
      setNewUrl("");
      setSearchParams({ streamId: res.id }, { replace: true });
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Failed to connect live stream",
      );
    } finally {
      setAdding(false);
    }
  };

  const handleRemoveStream = async (stream: LiveStream) => {
    try {
      await apiFetch(`/api/live/streams/${encodeURIComponent(stream.id)}`, {
        method: "DELETE",
      });
      setStreams((prev) => prev.filter((s) => s.id !== stream.id));
      setErrorMsg("");
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Failed to remove live stream",
      );
    }
  };

  const handleClearAll = async () => {
    try {
      await apiFetch("/api/live/streams", { method: "DELETE" });
      setStreams([]);
      setErrorMsg("");
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Failed to clear live streams",
      );
    }
  };

  const isBehindLive =
    liveLatency !== null && liveLatency > LIVE_DRIFT_THRESHOLD_SECONDS;

  const recentManualRequests = (liveStatus?.manualRequests ?? [])
    .slice(-5)
    .reverse();
  const pendingClipsCount = liveStatus?.pendingClips ?? 0;

  // Telemetry series from backend
  const levelSeries = liveStatus?.level ?? [];
  const chatSeries = liveStatus?.chat ?? [];
  const verdicts = (liveStatus?.verdicts ?? []) as VerdictEntry[];
  const latestDb =
    levelSeries.length > 0 ? levelSeries[levelSeries.length - 1] : null;
  const latestChat =
    chatSeries.length > 0 ? chatSeries[chatSeries.length - 1] : 0;
  const loudSpikeCount = levelSeries.filter((db) => db >= -18).length;
  const aiFreqOptions = liveStatus?.limits?.analysisEveryMinOptions ?? [
    1, 3, 5, 10,
  ];
  const currentAiEvery = liveStatus?.analysisEveryMin ?? 3;

  return (
    <div className="min-h-screen bg-bg text-fg p-6">
      <div className="max-w-7xl mx-auto space-y-6">
        {/* Header + Add Stream Form */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-line pb-5">
          <div>
            <h1 className="text-2xl font-bold text-fg">Live</h1>
            <p className="text-sm text-fg-secondary mt-1">
              Monitor live audio/chat spikes and auto-cut AI clips in real time.
            </p>
          </div>

          <form
            onSubmit={handleAddStream}
            className="flex gap-2 w-full md:w-auto"
          >
            <input
              type="url"
              required
              placeholder="Paste YouTube / Twitch / Kick / TikTok live URL..."
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
              className="w-full md:w-80 rounded-lg border border-line bg-surface-1 px-3 py-2 text-sm text-fg placeholder-fg-muted focus:border-primary-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={adding}
              className="px-4 py-2 rounded-lg bg-primary-400 hover:bg-primary-hover disabled:opacity-50 text-sm font-semibold text-ink whitespace-nowrap transition-colors"
            >
              {adding ? "Connecting..." : "Watch & Clip"}
            </button>
          </form>
        </div>

        {errorMsg && (
          <div className="rounded-xl border border-danger bg-surface-2 px-4 py-3 text-sm text-danger">
            {errorMsg}
          </div>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          {/* LEFT SIDEBAR: Active Channels + Audio Loudness Graph + Live Chat Graph */}
          <aside className="lg:col-span-3 space-y-4">
            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
                  Live Channels ({streams.length})
                </h2>
                {streams.length > 0 && (
                  <button
                    type="button"
                    onClick={() => void handleClearAll()}
                    className="px-3 py-1 rounded-lg border border-line bg-surface-1 text-[11px] font-medium text-fg-secondary hover:border-danger hover:text-danger transition"
                  >
                    Clear All
                  </button>
                )}
              </div>

              <div className="space-y-2 max-h-[38vh] overflow-y-auto pr-1">
                {streams.map((s) => {
                  const selected = s.id === currentStream?.id;
                  return (
                    <div key={s.id} className="flex items-stretch gap-1.5">
                      <button
                        type="button"
                        onClick={() => setSearchParams({ streamId: s.id })}
                        className={`flex-1 text-left p-3 rounded-xl border-2 transition ${
                          selected
                            ? "border-primary-500 bg-surface-2"
                            : "border-line bg-surface-1 hover:border-line-input"
                        }`}
                      >
                        <div className="flex items-center gap-2.5">
                          <CreatorLogo stream={s} />
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center justify-between text-[11px] mb-1">
                              <span className="uppercase font-semibold text-fg-muted">
                                {platformLabel(s.platform)}
                              </span>
                              <span className="text-danger font-bold">
                                ● LIVE
                              </span>
                            </div>
                            <p className="text-sm font-medium text-fg truncate">
                              {s.title}
                            </p>
                            <p className="text-xs text-fg-secondary truncate">
                              {s.creator_name}
                            </p>
                          </div>
                        </div>
                      </button>
                      <button
                        type="button"
                        aria-label="Remove stream"
                        title="Remove"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleRemoveStream(s);
                        }}
                        className="shrink-0 self-center rounded-xl border border-line bg-surface-1 px-2 text-fg-muted hover:border-danger hover:text-danger transition"
                      >
                        ✕
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Audio Loudness & Live Chat Velocity Graphs */}
            {currentStream && (
              <div className="rounded-2xl border border-line bg-surface-2 p-4 space-y-4">
                {/* Loudness Chart */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-fg-secondary">
                      <Activity size={13} className="text-primary-400" />
                      Loudness (dB)
                    </span>
                    <span className="font-mono text-[11px] text-primary-400">
                      {latestDb !== null ? `${latestDb} dB` : "Listening…"}
                    </span>
                  </div>
                  <div className="h-20 flex items-end gap-0.5 rounded-xl bg-bg border border-line p-2">
                    {(levelSeries.length > 0
                      ? levelSeries.slice(-36)
                      : Array(24).fill(-52)
                    ).map((db, idx) => {
                      const normalized = Math.max(
                        8,
                        Math.min(100, Math.round(((db + 60) / 60) * 100)),
                      );
                      const isSpike = db >= -18;
                      return (
                        <div
                          key={idx}
                          title={`${db} dB${isSpike ? " (Spike — AI trigger)" : ""}`}
                          style={{ height: `${normalized}%` }}
                          className={`flex-1 rounded-t-xs transition-all duration-150 ${
                            isSpike ? "bg-amber" : "bg-primary-400/80"
                          }`}
                        />
                      );
                    })}
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-fg-muted">
                    <span>-60 dB</span>
                    <span className="text-amber">Spike ≥ -18 dB</span>
                    <span>0 dB</span>
                  </div>
                </div>

                {/* Live Chat Chart */}
                <div className="space-y-1.5 pt-2 border-t border-line">
                  <div className="flex items-center justify-between text-xs">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-fg-secondary">
                      <MessageSquare size={13} className="text-primary-400" />
                      Live Chat Activity
                    </span>
                    <span className="font-mono text-[11px] text-primary-400">
                      {latestChat} msg/s
                    </span>
                  </div>
                  <div className="h-20 flex items-end gap-0.5 rounded-xl bg-bg border border-line p-2">
                    {(() => {
                      const series =
                        chatSeries.length > 0
                          ? chatSeries.slice(-36)
                          : Array(24).fill(0);
                      const maxVal = Math.max(4, ...series);
                      return series.map((val, idx) => {
                        const pct = Math.max(
                          6,
                          Math.round((val / maxVal) * 100),
                        );
                        const isSurge = val > 0 && val >= maxVal * 0.75;
                        return (
                          <div
                            key={idx}
                            title={`${val} msgs/s`}
                            style={{ height: `${pct}%` }}
                            className={`flex-1 rounded-t-xs transition-all duration-150 ${
                              isSurge ? "bg-lime" : "bg-primary-500/75"
                            }`}
                          />
                        );
                      });
                    })()}
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-fg-muted">
                    <span>60s ago</span>
                    <span>Chat surges trigger AI</span>
                    <span>Now</span>
                  </div>
                </div>
              </div>
            )}
          </aside>

          {/* MAIN WORKSPACE: Video Player + Manual Cut + AI Auto-Clipper & Observation Report */}
          <main className="lg:col-span-9 space-y-4">
            {currentStream ? (
              <>
                {effectiveHlsUrl ? (
                  <div className="relative rounded-2xl overflow-hidden border border-line bg-black aspect-video">
                    <video
                      ref={videoRef}
                      controls
                      playsInline
                      muted
                      className="h-full w-full object-contain"
                    />

                    {!playerError && liveLatency !== null && (
                      <div className="absolute top-3 left-3 flex items-center gap-2">
                        <span
                          className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold backdrop-blur-sm ${
                            isBehindLive
                              ? "bg-surface-1/90 text-amber border border-amber"
                              : "bg-surface-1/90 text-primary-400 border border-primary-500/50"
                          }`}
                        >
                          <span
                            className={`h-1.5 w-1.5 rounded-full ${
                              isBehindLive
                                ? "bg-amber"
                                : "bg-danger animate-pulse"
                            }`}
                          />
                          {isBehindLive
                            ? `${liveLatency.toFixed(1)}s behind live`
                            : `LIVE (${liveLatency.toFixed(1)}s)`}
                        </span>

                        {isBehindLive && (
                          <button
                            type="button"
                            onClick={handleJumpToLive}
                            className="rounded-full bg-primary-400 hover:bg-primary-hover px-3 py-1 text-[11px] font-semibold text-ink transition"
                          >
                            Jump to Live
                          </button>
                        )}
                      </div>
                    )}

                    {playerError && (
                      <div
                        role="alert"
                        className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/85 p-6 text-center"
                      >
                        <p className="text-sm text-danger">{playerError}</p>
                        <button
                          type="button"
                          onClick={handleRetryStream}
                          className="px-4 py-2 rounded-lg bg-primary-400 hover:bg-primary-hover text-xs font-semibold text-ink transition"
                        >
                          Retry Stream
                        </button>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="relative rounded-2xl border border-line bg-surface-2 aspect-video flex items-center justify-center">
                    <div className="text-center text-fg-secondary p-6 space-y-1">
                      <p className="font-medium text-fg">
                        Warming up rolling video buffer (
                        {Math.round(liveStatus?.bufferSeconds ?? 0)}s / 6s)…
                      </p>
                      <p className="text-xs text-fg-muted">
                        Video playback and AI loudness auto-clipping start
                        automatically as segments arrive.
                      </p>
                    </div>
                  </div>
                )}

                {/* Stream Bar + Instant Cut Buttons */}
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 rounded-2xl border border-line bg-surface-2 p-4">
                  <div className="flex min-w-0 items-center gap-3">
                    <CreatorLogo stream={currentStream} size="md" />
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-base font-semibold text-fg">
                          {currentStream.title}
                        </h2>
                        {pendingClipsCount > 0 && (
                          <span className="inline-flex items-center gap-1.5 rounded-full border border-primary-500/60 bg-surface-1 px-2.5 py-0.5 text-[11px] font-semibold text-primary-400">
                            <span className="h-1.5 w-1.5 rounded-full bg-primary-400 animate-pulse" />
                            {pendingClipsCount} pending{" "}
                            {pendingClipsCount === 1 ? "clip" : "clips"}
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-fg-secondary mt-0.5">
                        {currentStream.creator_name} •{" "}
                        {platformLabel(currentStream.platform).toUpperCase()}
                        {liveStatus
                          ? ` • Buffer: ${Math.round(liveStatus.bufferSeconds)}s • Words: ${liveStatus.words} • AI Checks: ${liveStatus.checks ?? 0}`
                          : ""}
                      </p>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {[30, 60, 90].map((sec) => (
                      <button
                        key={sec}
                        type="button"
                        disabled={clippingWindow !== null}
                        onClick={() => handleClipLastSeconds(sec)}
                        className="px-3.5 py-2 rounded-lg bg-primary-400 hover:bg-primary-hover disabled:opacity-50 text-xs font-semibold text-ink transition"
                      >
                        {clippingWindow === sec
                          ? "Capturing..."
                          : `Clip Last ${sec}s`}
                      </button>
                    ))}
                  </div>
                </div>

                {statusToast && (
                  <div className="rounded-xl border border-primary-500/60 bg-surface-2 px-4 py-3 text-xs text-primary-400">
                    {statusToast}
                  </div>
                )}

                {/* AI Auto-Clipper & Signal Observation Report */}
                <section className="rounded-2xl border border-line bg-surface-2 p-4 space-y-4">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-line pb-3">
                    <div className="flex items-center gap-2">
                      <Bot size={16} className="text-primary-400" />
                      <div>
                        <h3 className="text-sm font-semibold text-fg">
                          AI Auto-Clipper &amp; Signal Observation Report
                        </h3>
                        <p className="text-xs text-fg-muted">
                          Automatically cuts clips on loudness spikes, chat
                          surges, or &ldquo;clip it&rdquo; voice triggers and
                          sends them to Inbox.
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5">
                      <span className="text-xs text-fg-secondary mr-1">
                        AI scan:
                      </span>
                      {aiFreqOptions.slice(0, 4).map((min) => (
                        <button
                          key={min}
                          type="button"
                          disabled={savingAiFreq}
                          onClick={() => void handleUpdateAiInterval(min)}
                          className={`px-2.5 py-1 rounded-md text-xs font-medium border transition ${
                            currentAiEvery === min
                              ? "bg-primary-400 text-ink border-primary-400 font-semibold"
                              : "bg-surface-1 text-fg-secondary border-line hover:border-line-input"
                          }`}
                        >
                          {min}m
                        </button>
                      ))}
                    </div>
                  </div>

                  {/* 4 Observation Metric Cards */}
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                    <div className="rounded-xl border border-line bg-surface-1 p-3">
                      <div className="text-[11px] uppercase text-fg-muted flex items-center gap-1">
                        <Sparkles size={11} className="text-primary-400" /> AI
                        Checks
                      </div>
                      <div className="text-lg font-bold text-fg mt-0.5 font-mono">
                        {liveStatus?.checks ?? 0}
                      </div>
                      <div className="text-[11px] text-fg-muted">
                        {liveStatus?.skipped ?? 0} quiet windows skipped
                      </div>
                    </div>

                    <div className="rounded-xl border border-line bg-surface-1 p-3">
                      <div className="text-[11px] uppercase text-fg-muted flex items-center gap-1">
                        <Flame size={11} className="text-amber" /> Loudness
                        Spikes
                      </div>
                      <div className="text-lg font-bold text-amber mt-0.5 font-mono">
                        {loudSpikeCount}
                      </div>
                      <div className="text-[11px] text-fg-muted">
                        Peaks ≥ -18 dB in last 60s
                      </div>
                    </div>

                    <div className="rounded-xl border border-line bg-surface-1 p-3">
                      <div className="text-[11px] uppercase text-fg-muted flex items-center gap-1">
                        <BarChart3 size={11} className="text-primary-400" />{" "}
                        Words Indexed
                      </div>
                      <div className="text-lg font-bold text-fg mt-0.5 font-mono">
                        {liveStatus?.words ?? 0}
                      </div>
                      <div className="text-[11px] text-fg-muted">
                        Live ASR transcript stream
                      </div>
                    </div>

                    <div className="rounded-xl border border-line bg-surface-1 p-3">
                      <div className="text-[11px] uppercase text-fg-muted">
                        AI Tokens Used
                      </div>
                      <div className="text-lg font-bold text-primary-400 mt-0.5 font-mono">
                        {(liveStatus?.tokens ?? 0).toLocaleString()}
                      </div>
                      <div className="text-[11px] text-fg-muted">
                        Dual-judge scoring budget
                      </div>
                    </div>
                  </div>

                  {/* Dual-Judge AI Decision & Score Graph */}
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
                        AI Judge Evaluations ({verdicts.length})
                      </span>
                      <Link
                        to="/app/inbox"
                        className="text-xs text-primary-400 hover:underline"
                      >
                        Review Auto-Cut Clips in Inbox →
                      </Link>
                    </div>

                    {verdicts.length > 0 ? (
                      <div className="space-y-2">
                        {verdicts.map((v, i) => {
                          const tScore = Math.round(v.transcript ?? 0);
                          const rScore = Math.round(v.reaction ?? 0);
                          const isCut = rScore >= 50 && tScore >= 50;
                          return (
                            <div
                              key={i}
                              className="rounded-xl border border-line bg-surface-1 p-3 space-y-2"
                            >
                              <div className="flex items-center justify-between gap-2 text-xs">
                                <div className="flex items-center gap-2">
                                  <span
                                    className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                                      isCut
                                        ? "bg-primary-400 text-ink"
                                        : "bg-surface-2 text-fg-secondary border border-line"
                                    }`}
                                  >
                                    {isCut ? "AUTO-CUT" : "OBSERVED"}
                                  </span>
                                  <span className="font-medium text-fg">
                                    {v.trigger ||
                                      v.note ||
                                      "Scheduled AI Window"}
                                  </span>
                                </div>
                                <span className="font-mono text-[11px] text-fg-muted">
                                  Words: {tScore}/100 • Reaction: {rScore}/100
                                </span>
                              </div>

                              {/* Dual-Score Visual Progress Bars */}
                              <div className="grid grid-cols-2 gap-2">
                                <div>
                                  <div className="h-1.5 rounded-full bg-bg overflow-hidden">
                                    <div
                                      style={{
                                        width: `${Math.min(100, tScore)}%`,
                                      }}
                                      className="h-full bg-primary-400"
                                    />
                                  </div>
                                </div>
                                <div>
                                  <div className="h-1.5 rounded-full bg-bg overflow-hidden">
                                    <div
                                      style={{
                                        width: `${Math.min(100, rScore)}%`,
                                      }}
                                      className="h-full bg-amber"
                                    />
                                  </div>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="rounded-xl border border-dashed border-line bg-surface-1/60 p-4 text-xs text-fg-muted text-center">
                        AI scout is monitoring transcript &amp; loudness spikes.
                        Evaluations appear here automatically every{" "}
                        {currentAiEvery}m or whenever a loudness/chat jump
                        occurs.
                      </div>
                    )}
                  </div>
                </section>

                {/* Manual Clip Captures */}
                {recentManualRequests.length > 0 && (
                  <section
                    aria-label="Recent Live Clips"
                    className="rounded-2xl border border-line bg-surface-2 p-4 space-y-2.5"
                  >
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
                        Manual Clip Captures ({recentManualRequests.length})
                      </h3>
                      <Link
                        to="/app/inbox"
                        className="text-xs text-primary-400 hover:underline"
                      >
                        Open Inbox →
                      </Link>
                    </div>

                    <div className="flex flex-wrap gap-2">
                      {recentManualRequests.map((req) => {
                        if (req.state === "completed" && req.clipId) {
                          return (
                            <Link
                              key={req.requestId}
                              to={`/app/inbox?clipId=${encodeURIComponent(req.clipId)}`}
                              className="inline-flex items-center gap-2 rounded-lg border border-primary-500/60 bg-surface-1 hover:bg-surface-2 px-3 py-1.5 text-xs text-primary-400 transition"
                            >
                              <span className="font-semibold">
                                Last {req.seconds}s
                              </span>
                              <span className="font-mono">#{req.clipId}</span>
                              <span className="underline">Review</span>
                            </Link>
                          );
                        }
                        if (req.state === "failed") {
                          return (
                            <span
                              key={req.requestId}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-danger bg-surface-1 px-3 py-1.5 text-xs text-danger"
                            >
                              Last {req.seconds}s failed
                              {req.error ? `: ${req.error}` : ""}
                            </span>
                          );
                        }
                        return (
                          <span
                            key={req.requestId}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface-1 px-3 py-1.5 text-xs text-fg-secondary"
                          >
                            <span className="h-1.5 w-1.5 rounded-full bg-amber animate-pulse" />
                            Last {req.seconds}s ({req.state})
                          </span>
                        );
                      })}
                    </div>
                  </section>
                )}
              </>
            ) : (
              <div className="rounded-2xl border border-line bg-surface-2 p-16 text-center text-sm text-fg-secondary">
                No live stream selected. Choose a channel from the left or add
                one using the form above.
              </div>
            )}
          </main>
        </div>
      </div>
    </div>
  );
}

export default LiveConsole;
