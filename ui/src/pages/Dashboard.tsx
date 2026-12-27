/* Start clipping jobs and track recent activity.

The dashboard accepts video links and uploads and summarizes clips waiting in
the Inbox. */

import { useCallback, useEffect, useRef, useState } from "react";
import type { ChangeEvent, DragEvent, FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Check, Film, Link2, Upload } from "lucide-react";
import { apiFetch, useSync } from "../lib/api";
import { EmptyState, PageHeader } from "../components/ui";
import {
  ClipDetailModal,
  ClipMediaPreview,
} from "../components/ClipDetailModal";
import { clipKey, type ClipItem } from "../lib/clips";

type SourceKind =
  | "youtube"
  | "twitch"
  | "kick"
  | "tiktok"
  | "instagram"
  | "facebook"
  | "x"
  | "rumble"
  | "vimeo"
  | "direct"
  | "other";

const SOURCE_LABEL: Record<SourceKind, string> = {
  youtube: "YouTube",
  twitch: "Twitch",
  kick: "Kick",
  tiktok: "TikTok",
  instagram: "Instagram",
  facebook: "Facebook",
  x: "X",
  rumble: "Rumble",
  vimeo: "Vimeo",
  direct: "Video file link",
  other: "Link",
};

const SOURCE_HOSTS: [SourceKind, string[]][] = [
  ["youtube", ["youtube.com", "youtu.be"]],
  ["twitch", ["twitch.tv"]],
  ["kick", ["kick.com"]],
  ["tiktok", ["tiktok.com"]],
  ["instagram", ["instagram.com"]],
  ["facebook", ["facebook.com", "fb.watch"]],
  ["x", ["x.com", "twitter.com"]],
  ["rumble", ["rumble.com"]],
  ["vimeo", ["vimeo.com"]],
];

const hostIs = (host: string, domain: string) =>
  host === domain || host.endsWith(`.${domain}`);

/**
 * Validates and classifies what the user pasted. Unknown hosts are still
 * accepted ("other"), because the backend may support more sites than we list.
 */
function parseSource(raw: string): { kind: SourceKind; url: string } | null {
  const text = raw.trim();
  if (!text) return null;
  const candidate = /^https?:\/\//i.test(text) ? text : `https://${text}`;
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    return null;
  }
  const host = parsed.hostname.toLowerCase();
  if (!host.includes(".")) return null;

  let kind: SourceKind = "other";
  for (const [name, domains] of SOURCE_HOSTS) {
    if (domains.some((domain) => hostIs(host, domain))) {
      kind = name;
      break;
    }
  }
  if (
    kind === "other" &&
    VIDEO_EXTENSIONS.some((ext) => parsed.pathname.toLowerCase().endsWith(ext))
  )
    kind = "direct";

  return { kind, url: parsed.toString() };
}

interface InboxResponse {
  clips?: ClipItem[];
}

type Notice = { tone: "ok" | "error"; text: string } | null;
type Busy = "url" | "upload" | null;

const VIDEO_EXTENSIONS = [
  ".mp4",
  ".mov",
  ".mkv",
  ".webm",
  ".m4v",
  ".ts",
  ".flv",
];
const ACCEPT = `video/*,${VIDEO_EXTENSIONS.join(",")}`;

function isVideoFile(file: File): boolean {
  return (
    file.type.startsWith("video/") ||
    VIDEO_EXTENSIONS.some((ext) => file.name.toLowerCase().endsWith(ext))
  );
}

const SETUP_STEPS = [
  {
    label: "Add an AI provider",
    hint: "Used for clip scoring and captions.",
    to: "/app/settings",
    external: false,
  },
  {
    label: "Check your speech models",
    hint: "Transcription languages are managed in Admin → Speech Models.",
    to: "/admin",
    external: true,
  },
];

interface ActiveCampaignContext {
  key: string;
  title?: string;
  brand?: string;
  brief?: string;
  hashtags?: string[];
  aspect?: string;
  source_url?: string;
  creator_id?: string;
  timestamp?: string;
}

const ACTIVE_CAMPAIGN_KEY = "clipgrid.activeCampaign";

function readCampaignContext(
  searchParams: URLSearchParams,
): ActiveCampaignContext | null {
  const key = searchParams.get("campaign_key") || "";
  const sourceUrl = searchParams.get("source_url") || "";
  const creatorId = searchParams.get("creator_id") || "";
  const rawTags = searchParams.get("hashtags") || "";
  const aspect = searchParams.get("aspect") || "";
  const timestamp = searchParams.get("t") || "";
  try {
    const raw = window.sessionStorage.getItem(ACTIVE_CAMPAIGN_KEY);
    const stored = raw ? (JSON.parse(raw) as ActiveCampaignContext) : null;
    if (key) {
      const merged: ActiveCampaignContext = {
        ...(stored && stored.key === key ? stored : {}),
        key,
        source_url: sourceUrl || stored?.source_url || "",
        creator_id: creatorId || stored?.creator_id || "",
        hashtags: rawTags
          ? rawTags.split(/[\s,]+/).filter(Boolean)
          : stored?.hashtags || [],
        aspect: aspect || stored?.aspect || "9:16",
        timestamp: timestamp || stored?.timestamp || "",
      };
      window.sessionStorage.setItem(
        ACTIVE_CAMPAIGN_KEY,
        JSON.stringify(merged),
      );
      return merged;
    }
    return stored?.key ? stored : null;
  } catch {
    return key
      ? {
          key,
          source_url: sourceUrl,
          creator_id: creatorId,
          hashtags: rawTags ? rawTags.split(/[\s,]+/).filter(Boolean) : [],
          aspect: aspect || "9:16",
          timestamp,
        }
      : null;
  }
}

export default function Dashboard() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [campaignCtx, setCampaignCtx] = useState<ActiveCampaignContext | null>(
    () => readCampaignContext(searchParams),
  );
  const [autoSubmit, setAutoSubmit] = useState(false);
  const [reviewBeforeSubmit, setReviewBeforeSubmit] = useState(true);
  const [url, setUrl] = useState(
    () => searchParams.get("source_url") || campaignCtx?.source_url || "",
  );
  const [busy, setBusy] = useState<Busy>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const [touched, setTouched] = useState(false);
  const [aiSetup, setAiSetup] = useState({ has_key: false, provider: "" });
  const [speechSetup, setSpeechSetup] = useState({
    defaultInstalled: false,
    admin: false,
  });
  const [recentClips, setRecentClips] = useState<ClipItem[]>([]);
  const [previewClip, setPreviewClip] = useState<ClipItem | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const urlInputRef = useRef<HTMLInputElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const sync = useSync();
  const syncVersion = typeof sync?.v === "string" ? sync.v : "";

  const source = parseSource(url);
  const showInvalid = touched && url.trim() !== "" && source === null;
  const canSubmit = source !== null && busy === null;

  const loadData = useCallback(async () => {
    try {
      const [inbox, status] = await Promise.all([
        apiFetch<InboxResponse>("/api/inbox"),
        apiFetch<any>("/api/status"),
      ]);
      setRecentClips((inbox?.clips ?? []).slice(0, 4));

      setAiSetup({
        has_key: status?.ai?.has_key ?? false,
        provider: status?.ai?.provider ?? "",
      });
      setSpeechSetup({
        admin: status?.user?.is_admin === true,
        defaultInstalled:
          status?.speech?.en?.state === "ready" ||
          status?.speech?.en?.state === "installed",
      });
    } catch {
      // Dashboard degrades gracefully when offline or unauthenticated.
    }
  }, []);

  useEffect(() => {
    (async () => {
      await loadData();
    })();
  }, [loadData, syncVersion]);

  const uploadVideoFile = useCallback(
    async (file: File) => {
      setBusy("upload");
      setNotice(null);
      try {
        const formData = new FormData();
        formData.append("file", file);
        formData.append("options", "{}");
        formData.append("creator", "");
        await apiFetch("/api/upload", { method: "POST", body: formData });
        setNotice({
          tone: "ok",
          text: `Uploaded "${file.name}". Clipping has started.`,
        });
        await loadData();
      } catch (err: unknown) {
        setNotice({
          tone: "error",
          text: err instanceof Error ? err.message : "Upload failed",
        });
      } finally {
        setBusy(null);
      }
    },
    [loadData],
  );

  const handleIngest = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setTouched(true);
    if (!source || busy) return;
    setBusy("url");
    setNotice(null);
    try {
      const payload: Record<string, unknown> = { url: source.url };
      if (campaignCtx?.key) {
        payload.options = {
          aspectRatio: campaignCtx.aspect || "9:16",
          campaign: {
            key: campaignCtx.key,
            title: campaignCtx.title || "",
            brand: campaignCtx.brand || "",
            hashtags: campaignCtx.hashtags || [],
            source_url: source.url,
            creator_id: campaignCtx.creator_id || undefined,
            auto_submit: {
              enabled: autoSubmit,
              review_before_submit: reviewBeforeSubmit,
              target_platforms: ["youtube", "tiktok", "instagram"],
            },
          },
        };
      }
      await apiFetch("/api/jobs", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setUrl("");
      setTouched(false);
      setNotice({
        tone: "ok",
        text: campaignCtx?.key
          ? `Job started for campaign "${campaignCtx.title || campaignCtx.key}". Clips will appear in your Inbox.`
          : "Job started. Clips will appear in your Inbox.",
      });
      await loadData();
    } catch (err: unknown) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : "Failed to start job",
      });
    } finally {
      setBusy(null);
    }
  };

  const acceptFiles = useCallback(
    async (files: File[]) => {
      if (files.length === 0) return;
      const video = files.find(isVideoFile);
      if (!video) {
        setNotice({
          tone: "error",
          text: "That file type isn't supported. Use mp4, mov, mkv, webm, m4v or flv.",
        });
        return;
      }
      await uploadVideoFile(video);
    },
    [uploadVideoFile],
  );

  const hasFiles = (e: DragEvent<HTMLElement>) =>
    Array.from(e.dataTransfer.types).includes("Files");

  const handleDrop = async (e: DragEvent<HTMLDivElement>) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    setDragActive(false);
    await acceptFiles(Array.from(e.dataTransfer.files));
  };

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    setDragActive(true);
  };

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    const next = e.relatedTarget as Node | null;
    if (!next || !e.currentTarget.contains(next)) setDragActive(false);
  };

  const handleFileChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    await acceptFiles(files);
  };

  const steps = [
    !aiSetup.has_key,
    !speechSetup.defaultInstalled,
    recentClips.length === 0,
  ];
  const isFirstRun = steps.some(Boolean);

  return (
    <div
      className="page"
      onDrop={(e) => void handleDrop(e)}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept={ACCEPT}
        onChange={(e) => void handleFileChange(e)}
        hidden
      />

      {dragActive && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay-box">
            <p className="strong">Drop your video to start clipping</p>
            <p className="muted small">mp4, mov, mkv, webm, m4v, flv</p>
          </div>
        </div>
      )}

      <PageHeader
        title="Dashboard"
        subtitle="Turn long videos and streams into vertical clips."
      />

      {campaignCtx?.key && (
        <aside
          className="campaign-brief-bar"
          aria-label="Active campaign context"
        >
          <div>
            <strong>
              Campaign: {campaignCtx.title || campaignCtx.key}
              {campaignCtx.brand ? ` · ${campaignCtx.brand}` : ""}
            </strong>
            {campaignCtx.hashtags && campaignCtx.hashtags.length > 0 && (
              <p className="muted small">
                Hashtags: {campaignCtx.hashtags.join(" ")} · Aspect:{" "}
                {campaignCtx.aspect || "9:16"}
              </p>
            )}
            <div className="campaign-brief-toggles">
              <label className="campaign-check">
                <input
                  type="checkbox"
                  checked={autoSubmit}
                  onChange={(e) => setAutoSubmit(e.target.checked)}
                />
                <span>Auto-submit top clips to campaign</span>
              </label>
              {autoSubmit && (
                <label className="campaign-check">
                  <input
                    type="checkbox"
                    checked={reviewBeforeSubmit}
                    onChange={(e) => setReviewBeforeSubmit(e.target.checked)}
                  />
                  <span>Review before auto-submit</span>
                </label>
              )}
            </div>
          </div>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => {
              setCampaignCtx(null);
              try {
                window.sessionStorage.removeItem(ACTIVE_CAMPAIGN_KEY);
              } catch {
                // ignore
              }
              setSearchParams(
                (current) => {
                  const next = new URLSearchParams(current);
                  next.delete("campaign_key");
                  next.delete("creator_id");
                  next.delete("hashtags");
                  next.delete("aspect");
                  return next;
                },
                { replace: true },
              );
            }}
          >
            Clear campaign
          </button>
        </aside>
      )}

      <section className="card hero" aria-labelledby="ingest-title">
        <div>
          <h1
            id="ingest-title"
            className="page-title"
            style={{ fontSize: "var(--text-3xl)" }}
          >
            Create AI-powered clips in minutes
          </h1>
          <p className="hero-sub">
            Paste a YouTube, TikTok, Instagram, Twitch, Kick, X or other video
            link, or drop a video file, to extract vertical clips.
          </p>
        </div>

        <form
          className="ingest"
          onSubmit={(e) => void handleIngest(e)}
          noValidate
        >
          <label htmlFor="source-url" className="sr-only">
            Video link
          </label>
          <input
            id="source-url"
            ref={urlInputRef}
            className="input"
            type="text"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            onBlur={() => setTouched(true)}
            placeholder="https://youtu.be/…"
            aria-invalid={showInvalid}
            aria-describedby="source-hint"
          />
          <button
            type="submit"
            className="btn-primary lg"
            disabled={!canSubmit}
          >
            <Link2 size={18} aria-hidden="true" />
            {busy === "url" ? "Starting…" : "Ingest & clip"}
          </button>
        </form>

        <div className="ingest-meta" id="source-hint">
          {showInvalid ? (
            <span className="field-error">
              Enter a valid link, for example https://youtu.be/…
            </span>
          ) : source ? (
            <span className="chip ok">
              <Check size={12} aria-hidden="true" />
              {SOURCE_LABEL[source.kind]} detected
            </span>
          ) : (
            <span className="muted small">
              YouTube, TikTok, Instagram, Twitch, Kick, X, Rumble, Vimeo, or a
              direct video link
            </span>
          )}
        </div>

        <button
          type="button"
          className="dropzone"
          onClick={() => fileInputRef.current?.click()}
          disabled={busy !== null}
        >
          <Upload size={20} aria-hidden="true" />
          <span className="strong">
            {busy === "upload"
              ? "Uploading…"
              : "Drop a video here or click to browse"}
          </span>
          <span className="muted small">mp4, mov, mkv, webm, m4v, flv</span>
        </button>

        {notice && (
          <div
            className={`notice ${notice.tone}`}
            role={notice.tone === "error" ? "alert" : "status"}
          >
            <span>{notice.text}</span>
            {notice.tone === "ok" && (
              <Link
                to="/app/inbox"
                className="nowrap"
                style={{ marginLeft: "auto" }}
              >
                Open Inbox →
              </Link>
            )}
          </div>
        )}
      </section>

      {isFirstRun && (
        <section className="card stack" aria-labelledby="setup-title">
          <h2 id="setup-title" className="card-title">
            Get set up
          </h2>
          <ol className="checklist">
            {SETUP_STEPS.map((step, i) => (
              <li key={step.label}>
                <span className="check-dot" aria-hidden="true">
                  {steps[i] ? String(i + 1) : <Check size={12} />}
                </span>
                <div>
                  {step.to === "/admin" && !speechSetup.admin ? (
                    <span className="strong">Speech models</span>
                  ) : step.external ? (
                    <a href={step.to} className="strong">
                      {step.label}
                    </a>
                  ) : (
                    <Link to={step.to} className="strong">
                      {step.label}
                    </Link>
                  )}
                  <p className="muted small">
                    {step.to === "/admin" && !speechSetup.admin
                      ? "Ask your administrator to install any missing languages before uploading a video."
                      : step.hint}
                  </p>
                </div>
              </li>
            ))}
            <li>
              <span className="check-dot" aria-hidden="true">
                {steps[2] ? "3" : <Check size={12} />}
              </span>
              <div>
                <span className="strong">Create your first clip</span>
                <p className="muted small">
                  Paste a link or drop a file above.
                </p>
              </div>
            </li>
          </ol>
        </section>
      )}

      <section className="stack" aria-labelledby="recent-title">
        <div className="row between">
          <h2 id="recent-title" className="card-title">
            Recent activity
          </h2>
          {!isFirstRun && <Link to="/app/library">View library →</Link>}
        </div>

        {recentClips.length > 0 ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {recentClips.map((item) => {
              const key = clipKey(item.jobId, item.clipId);
              const status = item.clip?.status || "done";
              const isReady = status === "Ready" || status === "done";
              const score = Math.round(item.clip?.score ?? item.score ?? 0);

              return (
                <div
                  key={key}
                  className="bg-surface-2 border border-line rounded-xl overflow-hidden flex flex-col hover:border-primary-500 transition-colors"
                >
                  <ClipMediaPreview
                    item={item}
                    heightClass="h-48"
                    onOpenModal={(c) => setPreviewClip(c)}
                  >
                    <div className="absolute inset-x-0 top-0 z-10 p-2.5 flex items-center justify-between pointer-events-none">
                      <span className="badge-solid">
                        <span className={`dot${isReady ? " ready" : ""}`} />
                        {status}
                      </span>
                      {score > 0 && (
                        <span className="badge-solid mono">{score}</span>
                      )}
                    </div>
                    <div className="absolute inset-x-0 bottom-0 z-10 p-3 bg-linear-to-t from-black/90 via-black/50 to-transparent pointer-events-none">
                      <div className="text-sm font-semibold text-white truncate">
                        {item.title || item.clip?.title || "Clip"}
                      </div>
                    </div>
                  </ClipMediaPreview>
                </div>
              );
            })}
          </div>
        ) : isFirstRun ? (
          <EmptyState
            icon={<Film size={20} />}
            title="No clips yet"
            action={
              <button
                type="button"
                className="btn-primary"
                onClick={() => urlInputRef.current?.focus()}
              >
                Paste a link
              </button>
            }
          >
            Clips from your videos and streams show up here once they're
            generated.
          </EmptyState>
        ) : (
          <EmptyState
            icon={<Film size={20} />}
            title="Your jobs are still processing"
            action={
              <Link to="/app/inbox" className="btn-secondary">
                Open Inbox
              </Link>
            }
          >
            New clips appear in the Inbox as soon as they're ready for review.
          </EmptyState>
        )}
      </section>

      <ClipDetailModal
        item={previewClip}
        onClose={() => setPreviewClip(null)}
      />
    </div>
  );
}
