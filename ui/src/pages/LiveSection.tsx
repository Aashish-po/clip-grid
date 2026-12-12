import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { LiveStream } from "../types/live";

export function LiveSection() {  const navigate = useNavigate();
  const [streams, setStreams] = useState<LiveStream[]>([]);
  const [loading, setLoading] = useState(true);
  const [newUrl, setNewUrl] = useState("");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    const syncStreams = async () => {
      try {
        const res = await fetch("/api/live/streams");
        if (!res.ok) throw new Error(`Failed to fetch streams (${res.status})`);
        const data: LiveStream[] = await res.json();
        if (cancelled) return;
        setStreams(data);
        setError(null);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load live streams");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void syncStreams();
    const interval = window.setInterval(() => void syncStreams(), 10000);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, []);

  const handleOpenConsole = (stream: LiveStream) => {
    navigate(`/app/live-console?streamId=${encodeURIComponent(stream.id)}`, {
      state: { stream },
    });
  };

  const handleRemoveStream = async (stream: LiveStream) => {
    try {
      const res = await fetch(
        `/api/live/streams/${encodeURIComponent(stream.id)}`,
        { method: "DELETE" },
      );
      if (!res.ok) throw new Error(await res.text());
      setStreams((prev) => prev.filter((s) => s.id !== stream.id));
      setError(null);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to remove live stream",
      );
    }
  };

  const handleClearAll = async () => {
    try {
      const res = await fetch("/api/live/streams", { method: "DELETE" });
      if (!res.ok) throw new Error(await res.text());
      setStreams([]);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear live streams");
    }
  };

  const handleStartLiveIngest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newUrl.trim()) return;
    setAdding(true);
    setError(null);
    try {
      const res = await fetch("/api/live/streams", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: newUrl.trim() }),
      });
      if (!res.ok) throw new Error(await res.text());
      const created: LiveStream = await res.json();
      setNewUrl("");
      handleOpenConsole(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to connect live stream");
    } finally {
      setAdding(false);
    }
  };

  return (
    <div className="min-h-screen bg-zinc-950 text-zinc-100 p-6">
      <div className="max-w-7xl mx-auto space-y-6">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-zinc-800 pb-5">
          <div>
            <h1 className="text-2xl font-bold text-white">Live Streams</h1>
            <p className="text-sm text-zinc-400 mt-1">
              Select an active stream to monitor and clip in real time inside the Live Console.
            </p>
          </div>

          <form onSubmit={handleStartLiveIngest} className="flex gap-2 w-full md:w-auto">
            <input
              type="url"
              required
              placeholder="Paste YouTube / Twitch / Kick live URL..."
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
              className="w-full md:w-80 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-sm text-white placeholder-zinc-500 focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={adding}
              className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-sm font-medium text-white whitespace-nowrap"
            >
              {adding ? "Connecting..." : "Watch & Clip"}
            </button>
          </form>
          {streams.length > 0 && (
            <button
              type="button"
              onClick={() => void handleClearAll()}
              className="px-4 py-2 rounded-lg border border-zinc-700 bg-zinc-900 hover:border-red-500 text-sm text-zinc-300 whitespace-nowrap"
            >
              Clear All
            </button>
          )}
        </div>

        {error && (
          <div className="rounded-xl border border-red-800 bg-red-950/50 px-4 py-3 text-sm text-red-200">
            {error}
          </div>
        )}

        {loading ? (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {[1, 2, 3].map((i) => (
              <div key={i} className="h-56 rounded-2xl border border-zinc-800 bg-zinc-900 animate-pulse" />
            ))}
          </div>
        ) : streams.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-zinc-800 bg-zinc-900/40 p-12 text-center text-sm text-zinc-400">
            No active streams found. Paste a live URL above or enable Auto-Live on a creator in the Creators page.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
            {streams.map((stream) => (
              <div
                key={stream.id}
                onClick={() => handleOpenConsole(stream)}
                className="group cursor-pointer rounded-2xl border border-zinc-800 bg-zinc-900 overflow-hidden hover:border-indigo-500/70 transition"
              >
                <div className="relative aspect-video bg-black">
                  {stream.thumbnail_url ? (
                    <img
                      src={stream.thumbnail_url}
                      alt={stream.title}
                      className="h-full w-full object-cover group-hover:scale-105 transition-transform duration-200"
                    />
                  ) : (
                    <div className="h-full w-full flex items-center justify-center text-xs text-zinc-500">
                      Live HLS Feed
                    </div>
                  )}
                  <span className="absolute top-2.5 left-2.5 inline-flex items-center gap-1.5 rounded bg-red-600 px-2 py-0.5 text-[11px] font-bold uppercase text-white">
                    <span className="h-1.5 w-1.5 rounded-full bg-white animate-ping" />
                    LIVE
                  </span>
                  <span className="absolute top-2.5 right-2.5 rounded bg-black/75 px-2 py-0.5 text-[11px] uppercase text-zinc-200 border border-zinc-700">
                    {stream.platform}
                  </span>
                </div>

                <div className="p-4 space-y-2">
                  <h3 className="text-sm font-semibold text-white line-clamp-1">
                    {stream.title}
                  </h3>
                  <div className="flex items-center justify-between gap-2 text-xs text-zinc-400">
                    <span>{stream.creator_name}</span>
                    <span className="flex items-center gap-3">
                      <span className="text-indigo-400 font-medium group-hover:underline">
                        Open Live Console →
                      </span>
                      <button
                        type="button"
                        aria-label={`Remove ${stream.title}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleRemoveStream(stream);
                        }}
                        className="rounded border border-zinc-700 bg-zinc-900 px-2 py-1 text-xs text-zinc-300 hover:border-red-500 hover:text-red-200 transition"
                      >
                        Remove
                      </button>
                    </span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default LiveSection;
