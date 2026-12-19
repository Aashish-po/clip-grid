/* Find channels to clip.

Browse live streams, search for a channel and save a selection to Creators. */

import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, RefObject } from "react";
import { Plus, RefreshCw, Search, Users, PlayCircle } from "lucide-react";
import { PageHeader } from "../components/ui";
import { apiFetch, usePoll } from "../lib/api";
import { useNavigate } from "react-router-dom";
import "../styles/discover.css";

interface Stream {
  key: string;
  name: string;
  platform: "twitch" | "youtube" | "kick" | "tiktok";
  channels: Record<string, string>;
  viewers: number;
  title: string;
  game: string;
  lang: string;
  thumb: string;
  pic: string;
  followers: number;
  gated: boolean;
  /** HLS address for a platform without an embeddable player (TikTok live). */
  hls?: string;
}

interface FamousStreamer {
  key: string;
  name: string;
  channels: Record<string, string>;
  cover: string;
  pic: string;
  live: {
    platform: string;
    viewers: number;
    embed: string;
    thumb: string;
    gated: boolean;
  } | null;
  followers: number;
  group: string;
}

interface LiveResponse {
  streams: Stream[];
  langs: Record<string, string>;
  /** One sentence per platform that is not answering. Empty when every platform replied. */
  notes?: string[];
}

interface FamousResponse {
  streamers: FamousStreamer[];
  groups: Record<string, string>;
  max_live: number;
}

function getLive(lang: string, kind: string, signal?: AbortSignal) {
  const query = new URLSearchParams({ lang, kind });
  return apiFetch<LiveResponse>(`/api/discover/live?${query}`, { signal });
}

function getFamous(signal?: AbortSignal) {
  return apiFetch<FamousResponse>("/api/discover/famous", { signal });
}

function searchStreams(q: string, signal?: AbortSignal) {
  const query = new URLSearchParams({ q });
  return apiFetch<{ streams: Stream[]; q: string }>(
    `/api/discover/search?${query}`,
    { signal },
  );
}

const EMPTY_STREAMS: Stream[] = [];

const PLATFORM_NAMES: Record<string, string> = {
  twitch: "Twitch",
  youtube: "YouTube",
  kick: "Kick",
  tiktok: "TikTok",
};

function platformName(platform: string) {
  return PLATFORM_NAMES[platform] || platform;
}

interface PlayerSelection {
  key: string;
  name: string;
  platform: string;
  channel: string;
  embed: string;
  title: string;
  thumb: string;
  viewers: number;
  gated: boolean;
  hls?: string;
}

function playerFor(stream: Stream): PlayerSelection {
  return {
    key: stream.key,
    name: stream.name,
    platform: stream.platform,
    channel: stream.channels[stream.platform] || "",
    embed: stream.key.slice(stream.key.indexOf(":") + 1),
    title: stream.title,
    thumb: stream.thumb,
    viewers: stream.viewers,
    gated: stream.gated,
    hls: stream.hls,
  };
}

function playerForFamous(streamer: FamousStreamer): PlayerSelection | null {
  if (!streamer.live) return null;
  const platform = streamer.live.platform.toLowerCase();
  return {
    key: `${streamer.key}:${platform}:${streamer.live.embed}`,
    name: streamer.name,
    platform,
    channel: streamer.channels[platform] || "",
    embed: streamer.live.embed,
    title: "",
    thumb: streamer.live.thumb || streamer.cover,
    viewers: streamer.live.viewers,
    gated: streamer.live.gated,
  };
}

function formatViewers(value: number) {
  return new Intl.NumberFormat(undefined, { notation: "compact" }).format(
    value || 0,
  );
}

function playerUrl(selection: PlayerSelection) {
  if (selection.platform === "twitch") {
    return `https://player.twitch.tv/?${new URLSearchParams({
      channel: selection.embed,
      parent: window.location.hostname,
      muted: "true",
      autoplay: "true",
    })}`;
  }
  if (selection.platform === "youtube") {
    return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(selection.embed)}?autoplay=1&mute=1&playsinline=1&controls=0&rel=0`;
  }
  if (selection.platform === "kick") {
    return `https://player.kick.com/${encodeURIComponent(selection.embed)}?muted=true&autoplay=true`;
  }
  // TikTok has no embeddable live player; its HLS address plays in a <video> instead.
  return "";
}

function useLazyVisible(ref: RefObject<HTMLElement | null>) {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "120px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [ref]);
  return visible;
}

function StreamPlayer({
  selection,
  gatedStarted,
  onPlayGated,
}: {
  selection: PlayerSelection;
  gatedStarted: boolean;
  onPlayGated: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const visible = useLazyVisible(ref);
  const src = playerUrl(selection);
  // The page's CSP only allows media from this server, so TikTok's HLS goes through the live proxy.
  const hlsUrl = src || !selection.hls
    ? ""
    : `/api/live/proxy.m3u8?url=${encodeURIComponent(selection.hls)}`;
  const canPlay = !selection.gated || gatedStarted;

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !visible || !hlsUrl || !canPlay) return;
    let hls: { destroy: () => void } | null = null;
    let cancelled = false;
    if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = hlsUrl;
      void video.play().catch(() => {});
    } else {
      void import("hls.js").then(({ default: HlsCtor }) => {
        if (cancelled || !HlsCtor.isSupported()) return;
        const instance = new HlsCtor();
        instance.loadSource(hlsUrl);
        instance.attachMedia(video);
        instance.on(HlsCtor.Events.MANIFEST_PARSED, () => {
          void video.play().catch(() => {});
        });
        hls = instance;
      });
    }
    return () => {
      cancelled = true;
      hls?.destroy();
      video.removeAttribute("src");
      video.load();
    };
  }, [hlsUrl, visible, canPlay]);

  return (
    <div className="discover-player" ref={ref}>
      {visible && canPlay && src ? (
        <iframe
          key={selection.key}
          src={src}
          title={`${selection.name} live stream`}
          allow="autoplay; fullscreen; picture-in-picture"
          allowFullScreen
        />
      ) : visible && canPlay && hlsUrl ? (
        <video
          key={selection.key}
          ref={videoRef}
          controls
          autoPlay
          muted
          playsInline
        />
      ) : (
        <div
          className="discover-player-poster"
          style={
            selection.thumb
              ? { backgroundImage: `url("${selection.thumb}")` }
              : undefined
          }
        >
          <div className="discover-player-overlay">
            {selection.gated && !gatedStarted ? (
              <button
                type="button"
                className="btn-primary"
                onClick={onPlayGated}
              >
                Play {selection.name}
              </button>
            ) : !src && !hlsUrl && selection.channel ? (
              <a
                className="btn-primary"
                href={selection.channel}
                target="_blank"
                rel="noreferrer"
              >
                Open {selection.name} on {platformName(selection.platform)}
              </a>
            ) : (
              <span>
                {visible ? "Stream unavailable" : "Player loads when visible"}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

interface Creator {
  id: string | number;
  name: string;
  channels?: Record<string, string>;
}

async function ensureCreator(stream: Stream): Promise<{
  id: string;
  channels: Record<string, string>;
}> {
  const raw = await apiFetch<unknown>("/api/creator-profiles");
  if (!Array.isArray(raw)) {
    throw new Error("Unexpected creators response");
  }
  const creators = raw as Creator[];
  const existing = creators.find(
    (c) => c.name?.toLowerCase() === stream.name.toLowerCase(),
  );
  const channel = stream.channels[stream.platform];
  const mergedChannels = {
    ...(existing?.channels ?? {}),
    ...stream.channels,
  };
  const path = existing
    ? `/api/creator-profiles/${encodeURIComponent(existing.id)}`
    : "/api/creator-profiles";
  const profile = await apiFetch<Creator>(path, {
    method: existing ? "PUT" : "POST",
    body: JSON.stringify({
      name: existing?.name ?? stream.name,
      channel,
      channels: mergedChannels,
      lang: stream.lang || "en",
    }),
  });
  return { id: String(profile.id), channels: mergedChannels };
}

export default function Discover() {
  const [kind, setKind] = useState("gaming");
  const [lang, setLang] = useState("en");
  const [platformFilter, setPlatformFilter] = useState("all");
  const [selectedKey, setSelectedKey] = useState("");
  const [gatedKey, setGatedKey] = useState("");
  const [searchText, setSearchText] = useState("");
  const [searchRows, setSearchRows] = useState<Stream[] | null>(null);
  const [searchError, setSearchError] = useState("");
  const [famousGroup, setFamousGroup] = useState("all");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [adding, setAdding] = useState("");
  const [startingLive, setStartingLive] = useState<string | null>(null);
  const navigate = useNavigate();
  const live = usePoll((signal) => getLive(lang, kind, signal), 120_000);
  const famous = usePoll(getFamous, 120_000);

  const startLiveRecording = async (stream: Stream) => {
    setStartingLive(stream.key);
    setNotice("");
    setError("");
    try {
      const { id: creatorId } = await ensureCreator(stream);
      const result = await apiFetch<{
        jobId?: string;
        streamId?: string;
        alreadyRecording?: boolean;
      }>(`/api/creators/${encodeURIComponent(creatorId)}/live/start`, {
        method: "POST",
        body: JSON.stringify({ url: stream.channels[stream.platform] }),
      });

      if (result.alreadyRecording) {
        setNotice(`${stream.name} is already being recorded.`);
      } else {
        setNotice(`Started recording ${stream.name}.`);
      }
      const id = result.streamId || result.jobId;
      if (id) {
        navigate(`/app/live-console?streamId=${encodeURIComponent(id)}`);
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Couldn't start live recording.",
      );
    } finally {
      setStartingLive(null);
    }
  };

  const rows = (live.data?.streams ?? EMPTY_STREAMS).filter(
    (row) => platformFilter === "all" || row.platform === platformFilter,
  );
  const selected = useMemo(() => {
    const stream = [...rows, ...(searchRows ?? [])].find(
      (row) => row.key === selectedKey,
    );
    if (stream) return playerFor(stream);
    const streamers = famous.data?.streamers || [];
    const chosen = streamers.find((person) => person.key === selectedKey);
    if (chosen) return playerForFamous(chosen);
    if (rows[0]) return playerFor(rows[0]);
    const fallback = streamers.find((person) => person.live);
    return fallback ? playerForFamous(fallback) : null;
  }, [famous.data, rows, searchRows, selectedKey]);

  const selectStream = (stream: Stream) => {
    setSelectedKey(stream.key);
    setGatedKey("");
  };

  const selectFamous = (streamer: FamousStreamer) => {
    setSelectedKey(streamer.key);
    setGatedKey("");
  };

  const search = async (event: FormEvent) => {
    event.preventDefault();
    const query = searchText.trim();
    if (!query) {
      setSearchRows(null);
      setSearchError("");
      return;
    }
    try {
      const result = await searchStreams(query);
      setSearchRows(result.streams);
      setSearchError("");
    } catch (error) {
      setSearchError(
        error instanceof Error
          ? error.message
          : "Search didn't work. Try again.",
      );
    }
  };

  const addCreator = async (stream: Stream) => {
    setAdding(stream.key);
    setNotice("");
    setError("");
    try {
      await ensureCreator(stream);
      setNotice(`${stream.name} was added to your creators.`);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Couldn't add that streamer.",
      );
    } finally {
      setAdding("");
    }
  };

  const visibleFamous = (famous.data?.streamers || []).filter(
    (person) =>
      !person.live && (famousGroup === "all" || person.group === famousGroup),
  );
  const liveFamous = (famous.data?.streamers || []).filter(
    (person) => person.live,
  );
  const visibleSearch = searchRows || [];
  const languageOptions = live.data?.langs || {
    en: "English",
    any: "Any language",
  };
  // One sentence per platform that did not answer. Streams from the platforms that did are still shown.
  const quiet = (live.data?.notes || []).join(" ");

  return (
    <div className="page discover-page">
      <PageHeader
        title="Live now"
        subtitle="Find a stream and add its channel to your creators."
        actions={
          <button
            type="button"
            className="btn-secondary"
            onClick={live.reload}
            disabled={live.loading}
          >
            <RefreshCw size={16} aria-hidden="true" /> Refresh
          </button>
        }
      />

      <div className="discover-toolbar">
        <div
          className="discover-chips"
          role="group"
          aria-label="Stream category"
        >
          {[
            ["gaming", "Gaming"],
            ["all", "Everything"],
          ].map(([value, label]) => (
            <button
              type="button"
              key={value}
              className={`discover-chip${kind === value ? " active" : ""}`}
              aria-pressed={kind === value}
              onClick={() => {
                setKind(value);
                setSelectedKey("");
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="discover-chips" role="group" aria-label="Platform">
          {[
            ["all", "All platforms"],
            ["twitch", "Twitch"],
            ["youtube", "YouTube"],
            ["kick", "Kick"],
            ["tiktok", "TikTok"],
          ].map(([value, label]) => (
            <button
              type="button"
              key={value}
              className={`discover-chip${platformFilter === value ? " active" : ""}`}
              aria-pressed={platformFilter === value}
              onClick={() => setPlatformFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <label className="discover-language">
          <span>Language</span>
          <select
            className="input"
            value={lang}
            onChange={(event) => setLang(event.target.value)}
          >
            {Object.entries(languageOptions).map(([code, label]) => (
              <option value={code} key={code}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <form
          className="discover-search"
          onSubmit={(event) => void search(event)}
        >
          <label className="sr-only" htmlFor="discover-search">
            Search streams
          </label>
          <input
            id="discover-search"
            className="input"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            placeholder="Search a channel, game or title"
            maxLength={60}
          />
          <button type="submit" className="btn-secondary" aria-label="Search">
            <Search size={17} aria-hidden="true" />
          </button>
        </form>
      </div>

      {error && (
        <div className="discover-notice notice error" role="alert">
          {error}
        </div>
      )}
      {(live.error || famous.error || searchError || notice || quiet) && (
        <div
          className={`discover-notice${notice ? " success" : ""}`}
          role="status"
        >
          {notice || searchError || live.error || famous.error || quiet}
          {(live.error || famous.error) && !notice && (
            <button
              type="button"
              className="text-button"
              onClick={() => {
                if (live.error) live.reload();
                if (famous.error) famous.reload();
              }}
            >
              Retry
            </button>
          )}
        </div>
      )}

      {searchRows !== null ? (
        <section
          className="discover-section"
          aria-labelledby="search-results-title"
        >
          <div className="discover-section-head">
            <h2 id="search-results-title">Search results</h2>
            <button
              type="button"
              className="text-button"
              onClick={() => setSearchRows(null)}
            >
              Clear
            </button>
          </div>
          {visibleSearch.length ? (
            <div className="discover-grid">
              {visibleSearch.map((stream) => (
                <StreamCard
                  key={stream.key}
                  stream={stream}
                  onSelect={() => selectStream(stream)}
                  onAdd={() => void addCreator(stream)}
                  onStartLive={() => void startLiveRecording(stream)}
                  adding={adding === stream.key}
                  startingLive={startingLive === stream.key}
                />
              ))}
            </div>
          ) : (
            <p className="discover-empty">
              No matching streams. Try a channel name or game.
            </p>
          )}
        </section>
      ) : (
        <>
          {selected && (
            <section
              className="discover-stage"
              aria-label="Featured live stream"
            >
              <div className="discover-stage-main">
                <StreamPlayer
                  selection={selected}
                  gatedStarted={gatedKey === selected.key}
                  onPlayGated={() => setGatedKey(selected.key)}
                />
                <div className="discover-stage-caption">
                  <div>
                    <span className="live-pill">LIVE</span>
                    <h2>{selected.name}</h2>
                    {selected.title && <p>{selected.title}</p>}
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="discover-viewers">
                      {formatViewers(selected.viewers)} watching on{" "}
                      {platformName(selected.platform)}
                    </span>
                    {(() => {
                      const stream = rows.find(
                        (row) => row.key === selected.key,
                      );
                      if (!stream) return null;
                      return (
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => void startLiveRecording(stream)}
                          disabled={startingLive === stream.key}
                        >
                          <PlayCircle size={16} aria-hidden="true" />{" "}
                          {startingLive === stream.key
                            ? "Starting…"
                            : "Record Live"}
                        </button>
                      );
                    })()}
                  </div>
                </div>
              </div>
              <div
                className="discover-stage-rail"
                aria-label="Other live streams"
              >
                {rows
                  .filter((row) => row.key !== selected.key)
                  .slice(0, 5)
                  .map((stream) => (
                    <button
                      type="button"
                      className="discover-rail-row"
                      key={stream.key}
                      onClick={() => selectStream(stream)}
                      aria-label={`Watch ${stream.name}`}
                    >
                      <span className="discover-rail-thumb">
                        {stream.thumb && (
                          <img src={stream.thumb} alt="" loading="lazy" />
                        )}
                        <span className="live-pill">LIVE</span>
                      </span>
                      <span className="discover-rail-copy">
                        <strong>{stream.name}</strong>
                        <span>
                          {stream.game || platformName(stream.platform)}
                        </span>
                        <small>{formatViewers(stream.viewers)} watching</small>
                      </span>
                    </button>
                  ))}
                {!rows.length &&
                  visibleFamous.slice(0, 3).map((person) => (
                    <div className="discover-rail-row quiet" key={person.key}>
                      <span className="discover-rail-thumb">
                        <Users size={20} />
                      </span>
                      <span className="discover-rail-copy">
                        <strong>{person.name}</strong>
                        <span>Followed creator</span>
                      </span>
                    </div>
                  ))}
              </div>
            </section>
          )}

          <section
            className="discover-section"
            aria-labelledby="live-list-title"
          >
            <div className="discover-section-head">
              <div>
                <h2 id="live-list-title">Live streams</h2>
                {live.error ? (
                  <p>
                    {rows.length
                      ? "Showing the last available streams."
                      : "Live listings are unavailable. Try again when connected."}
                  </p>
                ) : (
                  live.data && (
                    <p>
                      {rows.length} channels streaming now on Twitch, YouTube and TikTok
                    </p>
                  )
                )}
              </div>
            </div>
            {live.loading && !live.data ? (
              <div className="discover-grid" aria-label="Loading streams">
                {Array.from({ length: 6 }, (_, index) => (
                  <div className="discover-skeleton" key={index} />
                ))}
              </div>
            ) : rows.length ? (
              <div className="discover-grid">
                {rows.map((stream) => (
                  <StreamCard
                    key={stream.key}
                    stream={stream}
                    onSelect={() => selectStream(stream)}
                    onAdd={() => void addCreator(stream)}
                    onStartLive={() => void startLiveRecording(stream)}
                    adding={adding === stream.key}
                    startingLive={startingLive === stream.key}
                  />
                ))}
              </div>
            ) : live.error ? null : (
              <p className="discover-empty">
                Nobody is live in this language right now.
              </p>
            )}
          </section>

          {liveFamous.length > 0 && (
            <section
              className="discover-section"
              aria-labelledby="tracked-live-title"
            >
              <div className="discover-section-head">
                <div>
                  <h2 id="tracked-live-title">Your streamers live now</h2>
                  <p>
                    Tracked Twitch, YouTube and Kick channels that are live.
                  </p>
                </div>
                <button
                  type="button"
                  className="text-button"
                  onClick={famous.reload}
                >
                  Refresh
                </button>
              </div>
              <div className="discover-famous-grid">
                {liveFamous.map((person) => (
                  <article className="discover-famous-card" key={person.key}>
                    {person.cover && (
                      <img src={person.cover} alt="" loading="lazy" />
                    )}
                    <div>
                      <strong>{person.name}</strong>
                      <span>
                        {formatViewers(person.live?.viewers || 0)} watching ·{" "}
                        {person.live?.platform}
                      </span>
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => selectFamous(person)}
                      >
                        Watch
                      </button>
                      {person.live && (
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => {
                            const live = person.live!;
                            const stream: Stream = {
                              key: person.key,
                              name: person.name,
                              platform: live.platform.toLowerCase() as
                                | "kick"
                                | "twitch"
                                | "youtube"
                                | "tiktok",
                              channels: person.channels,
                              viewers: live.viewers,
                              title: "",
                              game: "",
                              lang: "",
                              thumb: live.thumb || person.cover,
                              pic: person.cover,
                              followers: person.followers ?? 0,
                              gated: live.gated,
                            };
                            void startLiveRecording(stream);
                          }}
                          disabled={startingLive === person.key}
                        >
                          <PlayCircle size={16} aria-hidden="true" />{" "}
                          {startingLive === person.key
                            ? "Starting…"
                            : "Record Live"}
                        </button>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          )}

          {visibleFamous.length > 0 && (
            <section
              className="discover-section"
              aria-labelledby="famous-title"
            >
              <div className="discover-section-head">
                <div>
                  <h2 id="famous-title">Creators to check out</h2>
                  <p>
                    Hand-picked channels. Their live status may take a moment to
                    update.
                  </p>
                </div>
                <button
                  type="button"
                  className="text-button"
                  onClick={famous.reload}
                >
                  Refresh
                </button>
              </div>
              <div
                className="discover-chips"
                role="group"
                aria-label="Featured creator group"
              >
                {[
                  ["all", "All"],
                  ...Object.entries(famous.data?.groups || {}),
                ].map(([value, label]) => (
                  <button
                    type="button"
                    key={value}
                    className={`discover-chip${famousGroup === value ? " active" : ""}`}
                    aria-pressed={famousGroup === value}
                    onClick={() => setFamousGroup(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="discover-famous-grid">
                {visibleFamous.map((person) => {
                  const channel = Object.values(person.channels)[0];
                  return (
                    <article className="discover-famous-card" key={person.key}>
                      {person.cover && (
                        <img src={person.cover} alt="" loading="lazy" />
                      )}
                      <div>
                        <strong>{person.name}</strong>
                        <span>
                          {person.live ? "Live now" : "Not live right now"}
                        </span>
                      </div>
                      {channel && (
                        <a
                          className="btn-secondary"
                          href={channel}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Visit
                        </a>
                      )}
                    </article>
                  );
                })}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}

function StreamCard({
  stream,
  onSelect,
  onAdd,
  onStartLive,
  adding,
  startingLive,
}: {
  stream: Stream;
  onSelect: () => void;
  onAdd: () => void;
  onStartLive: () => void;
  adding: boolean;
  startingLive: boolean;
}) {
  return (
    <article className="discover-card">
      <button type="button" className="discover-card-select" onClick={onSelect}>
        <span className="discover-card-cover">
          {stream.thumb && <img src={stream.thumb} alt="" loading="lazy" />}
          <span className="live-pill">LIVE</span>
          <span className="discover-viewers">
            {formatViewers(stream.viewers)} watching
          </span>
        </span>
        <span className="discover-card-details">
          <span className="discover-avatar">
            {stream.pic && <img src={stream.pic} alt="" loading="lazy" />}
            {!stream.pic && stream.name.slice(0, 1)}
          </span>
          <span className="discover-card-text">
            <strong>{stream.name}</strong>
            <span>
              {stream.game
                ? `${platformName(stream.platform)} · ${stream.game}`
                : platformName(stream.platform)}
            </span>
            <small>{stream.title || "Live now"}</small>
          </span>
        </span>
      </button>
      <div className="discover-actions">
        <button
          type="button"
          className="discover-add"
          onClick={onAdd}
          disabled={adding}
          aria-label={`Add ${stream.name} to your creators`}
        >
          <Plus size={16} aria-hidden="true" /> {adding ? "Adding…" : "Add"}
        </button>
        <button
          type="button"
          className="discover-add btn-primary"
          onClick={onStartLive}
          disabled={startingLive}
          aria-label={`Start live recording for ${stream.name}`}
        >
          <PlayCircle size={16} aria-hidden="true" />{" "}
          {startingLive ? "Starting…" : "Record Live"}
        </button>
      </div>
    </article>
  );
}
