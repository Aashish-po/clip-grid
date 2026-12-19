import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import {
  Plus,
  Edit,
  Trash2,
  Play,
  Settings,
  ExternalLink,
  Loader2,
  AlertCircle,
  CheckCircle,
  Users,
  Eye,
  Radio,
  Video,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import Dialog from "../components/Dialog";

interface CreatorProfile {
  platform?: string;
  name?: string;
  followers?: string;
  pic?: string;
  channel?: string;
  live?: boolean;
  viewers?: number | null;
  title?: string;
  started?: number | null;
  at?: number;
}

interface Creator {
  id: string;
  name: string;
  channel?: string;
  game?: string;
  style?: string;
  layout?: string;
  max_clips?: number;
  min_len?: number;
  max_len?: number;
  auto_watch?: boolean;
  autopost?: boolean;
  channels?: Record<string, string>;
  profiles?: Record<string, CreatorProfile>;
  profile?: CreatorProfile;
  live_job?: string | null;
  live_per_hour?: number;
  trigger_words?: string;
  lang?: string;
}

const PLATFORM_LABELS: Record<string, string> = {
  youtube: "YouTube",
  twitch: "Twitch",
  kick: "Kick",
  tiktok: "TikTok",
};

const platformLabel = (value?: string) =>
  PLATFORM_LABELS[(value || "").toLowerCase()] || value || "";

const createDefaultCreatorFormData = (): Partial<Creator> => ({
  name: "",
  channel: "",
  game: "",
  style: "bounce",
  layout: "blur",
  max_clips: 6,
  min_len: 15,
  max_len: 60,
  auto_watch: false,
  autopost: false,
  live_per_hour: 4,
  trigger_words: "clip that, clip it",
});

export default function CreatorsPage() {
  const navigate = useNavigate();
  const [creators, setCreators] = useState<Creator[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [statusMsg, setStatusMsg] = useState("");
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [formData, setFormData] = useState<Partial<Creator>>(
    createDefaultCreatorFormData,
  );
  const [formError, setFormError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [deduping, setDeduping] = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState<string | null>(null);
  const logoRetries = useRef(0);

  const loadCreators = useCallback(async function loadCreators() {
    try {
      const rows = await apiFetch<Creator[]>("/api/creator-profiles");
      const list = Array.isArray(rows) ? rows : [];
      setCreators(list);
      setError("");
      const missingLogo = list.some(
        (creator) =>
          Object.keys(creator.channels ?? {}).length > 0 &&
          !Object.values(creator.profiles ?? {}).some((profile) => profile.pic),
      );
      if (missingLogo && logoRetries.current < 2) {
        logoRetries.current += 1;
        window.setTimeout(() => void loadCreators(), 3000);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load creators");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadCreators(), 0);
    return () => window.clearTimeout(timer);
  }, [loadCreators]);

  const duplicateIds = useMemo(() => {
    const seen = new Set<string>();
    const dupes: string[] = [];
    for (const c of creators) {
      const key = `${c.name.trim().toLowerCase()}::${(c.channel || "").trim().toLowerCase()}`;
      if (seen.has(key)) {
        dupes.push(c.id);
      } else {
        seen.add(key);
      }
    }
    return dupes;
  }, [creators]);

  const handleRemoveDuplicates = async () => {
    if (duplicateIds.length === 0) return;
    setDeduping(true);
    setError("");
    setStatusMsg("");
    try {
      for (const id of duplicateIds) {
        await apiFetch(`/api/creator-profiles/${encodeURIComponent(id)}`, {
          method: "DELETE",
        });
      }
      setStatusMsg(
        `Removed ${duplicateIds.length} duplicate creator ${duplicateIds.length === 1 ? "entry" : "entries"}.`,
      );
      setLoading(true);
      await loadCreators();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to remove duplicates",
      );
    } finally {
      setDeduping(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError("");
    setStatusMsg("");
    setSubmitting(true);
    try {
      const payload = {
        ...formData,
        name: (formData.name || "").trim(),
        channel: (formData.channel || "").trim(),
      };
      if (!payload.name) throw new Error("Give the creator a name.");
      if (
        !/^https?:\/\/(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|twitch\.tv|kick\.com)\/[^/?#\s]/i.test(
          payload.channel,
        )
      )
        throw new Error("Enter a YouTube, Twitch or Kick channel URL.");
      if (Number(payload.min_len) >= Number(payload.max_len))
        throw new Error("Shortest clip must be shorter than longest clip.");
      if (editing) {
        await apiFetch(`/api/creator-profiles/${encodeURIComponent(editing)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setStatusMsg("Creator updated.");
      } else {
        await apiFetch("/api/creator-profiles", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        setStatusMsg("Creator added.");
      }
      setCreating(false);
      setEditing(null);
      setFormData(createDefaultCreatorFormData());
      setLoading(true);
      await loadCreators();
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : "Failed to save creator",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (id: string) => {
    setStatusMsg("");
    try {
      await apiFetch(`/api/creator-profiles/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      setStatusMsg("Creator deleted.");
      setLoading(true);
      await loadCreators();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete creator");
    } finally {
      setDeleteConfirm(null);
    }
  };

  const handleStartLive = async (creator: Creator) => {
    const channelUrls = creator.channels ? Object.values(creator.channels) : [];
    const targetUrl = creator.channel || channelUrls[0];
    if (!targetUrl) {
      setError("Creator has no channels configured");
      return;
    }
    try {
      const result = await apiFetch<{ jobId: string }>(
        `/api/creators/${encodeURIComponent(creator.id)}/live/start`,
        {
          method: "POST",
          body: JSON.stringify({ url: targetUrl }),
        },
      );
      navigate(`/app/live-console?job=${encodeURIComponent(result.jobId)}`);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to start live recording",
      );
    }
  };

  const openCreate = () => {
    setEditing(null);
    setFormError("");
    setFormData(createDefaultCreatorFormData());
    setCreating(true);
  };

  const openEdit = (creator: Creator) => {
    setCreating(false);
    setFormError("");
    setEditing(creator.id);
    setFormData({
      name: creator.name,
      channel: creator.channel || "",
      game: creator.game || "",
      style: creator.style || "bounce",
      layout: creator.layout || "blur",
      max_clips: creator.max_clips ?? 6,
      min_len: creator.min_len ?? 15,
      max_len: creator.max_len ?? 60,
      auto_watch: creator.auto_watch ?? false,
      autopost: creator.autopost ?? false,
      live_per_hour: creator.live_per_hour ?? 4,
      trigger_words: creator.trigger_words ?? "clip that, clip it",
    });
  };

  return (
    <div className="page">
      <div className="page-head">
        <div className="page-head-text">
          <h1 className="page-title">Creators</h1>
          <p className="page-sub">
            Manage tracked channels, default caption styles, and live recording
            presets.
          </p>
        </div>
        <div className="page-head-actions">
          {duplicateIds.length > 0 && (
            <button
              type="button"
              className="btn-secondary"
              onClick={() => void handleRemoveDuplicates()}
              disabled={deduping || submitting}
            >
              {deduping
                ? "Cleaning up..."
                : `Remove ${duplicateIds.length} duplicate${duplicateIds.length === 1 ? "" : "s"}`}
            </button>
          )}
          <button
            type="button"
            className="btn-primary"
            onClick={openCreate}
            disabled={submitting}
          >
            <Plus size={16} aria-hidden="true" />
            New Creator
          </button>
        </div>
      </div>

      {error && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          <AlertCircle size={16} aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {statusMsg && !error && (
        <div className="notice ok" role="status" style={{ maxWidth: "none" }}>
          <CheckCircle size={16} aria-hidden="true" />
          <span>{statusMsg}</span>
        </div>
      )}

      {loading ? (
        <div className="empty" role="status">
          <Loader2
            size={28}
            className="animate-spin text-primary-400"
            aria-hidden="true"
          />
          <p>Loading creators…</p>
        </div>
      ) : error && creators.length === 0 ? (
        <button className="btn-secondary" type="button" onClick={loadCreators}>
          Retry creators
        </button>
      ) : creators.length === 0 ? (
        <div className="empty">
          <div className="empty-icon">
            <Users size={20} aria-hidden="true" />
          </div>
          <h3>No creators yet</h3>
          <p>
            Add a creator to organize your clips, set default styles, and record
            live streams.
          </p>
          <button type="button" className="btn-primary" onClick={openCreate}>
            <Plus size={16} aria-hidden="true" />
            Add Your First Creator
          </button>
        </div>
      ) : (
        <div className="grid-cards wide">
          {creators.map((creator) => {
            const primaryChannel =
              creator.channel ||
              (creator.channels ? Object.values(creator.channels)[0] : "");
            const hasLiveTarget = Boolean(
              (creator.channels && Object.keys(creator.channels).length > 0) ||
              creator.channel,
            );
            const channelProfiles = Object.values(creator.profiles ?? {});
            const defaultProfile = creator.profile || channelProfiles[0];
            const liveProfile =
              channelProfiles.find((p) => p.live) ||
              (defaultProfile?.live ? defaultProfile : undefined);
            const activeProfile = liveProfile || defaultProfile;
            const isLive = Boolean(liveProfile);
            const channelName = activeProfile?.name || creator.name;
            const platforms = Object.keys(creator.profiles ?? {})
              .map(platformLabel)
              .filter(Boolean);
            const initial = channelName.trim().slice(0, 1).toUpperCase() || "?";
            const hasAvatar = Boolean(primaryChannel);
            const avatarVersion = activeProfile?.at
              ? `?v=${Math.floor(activeProfile.at)}`
              : "";
            const avatarUrl = `/api/creators/${encodeURIComponent(creator.id)}/avatar${avatarVersion}`;

            return (
              <article
                key={creator.id}
                className="card creator-card flex flex-col justify-between gap-4"
              >
                <div className="space-y-3">
                  <div className="creator-card-head">
                    <span className="creator-avatar" aria-hidden="true">
                      <span className="creator-avatar-fallback">{initial}</span>
                      {hasAvatar && (
                        <img
                          src={avatarUrl}
                          alt=""
                          loading="lazy"
                          onError={(e) => e.currentTarget.remove()}
                        />
                      )}
                    </span>

                    <div className="creator-identity">
                      <div className="creator-name-row">
                        <h3 className="card-title truncate">{creator.name}</h3>
                        {isLive && (
                          <span className="creator-live">
                            <span className="creator-live-dot" />
                            Live
                          </span>
                        )}
                      </div>
                      <p className="creator-handle truncate">
                        <span>{channelName}</span>
                        {activeProfile?.platform && (
                          <span className="creator-platform">
                            {platformLabel(activeProfile.platform)}
                          </span>
                        )}
                        {activeProfile?.followers && (
                          <span className="creator-followers">
                            {activeProfile.followers}
                          </span>
                        )}
                      </p>
                      {primaryChannel && (
                        <a
                          href={primaryChannel}
                          target="_blank"
                          rel="noreferrer"
                          className="creator-link"
                          title={primaryChannel}
                        >
                          <ExternalLink
                            size={12}
                            className="shrink-0"
                            aria-hidden="true"
                          />
                          <span className="truncate">{primaryChannel}</span>
                        </a>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        className="btn-secondary btn-sm"
                        onClick={() => openEdit(creator)}
                        aria-label={`Edit ${creator.name}`}
                        title="Edit creator"
                      >
                        <Edit size={14} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className="btn-danger btn-sm"
                        onClick={() => setDeleteConfirm(creator.id)}
                        aria-label={`Delete ${creator.name}`}
                        title="Delete creator"
                      >
                        <Trash2 size={14} aria-hidden="true" />
                      </button>
                    </div>
                  </div>

                  {isLive && (
                    <div className="creator-stream">
                      <Radio size={13} aria-hidden="true" />
                      <span className="truncate">
                        {liveProfile?.title || "Streaming now"}
                      </span>
                      {typeof liveProfile?.viewers === "number" && (
                        <span className="creator-viewers">
                          <Eye size={12} aria-hidden="true" />
                          {liveProfile.viewers.toLocaleString()}
                        </span>
                      )}
                    </div>
                  )}

                  <div className="flex flex-wrap gap-2">
                    {platforms.length > 1 &&
                      platforms.map((platform) => (
                        <span key={platform} className="chip">
                          <Video size={12} aria-hidden="true" />
                          {platform}
                        </span>
                      ))}
                    {creator.game && (
                      <span className="chip">
                        <Settings size={12} aria-hidden="true" />
                        {creator.game}
                      </span>
                    )}
                    <span className="chip">
                      {creator.max_clips ?? 6} clips max
                    </span>
                    <span className="chip">
                      {creator.min_len ?? 15}–{creator.max_len ?? 60}s
                    </span>
                    {creator.style && (
                      <span className="chip selected">{creator.style}</span>
                    )}
                    {creator.lang && (
                      <span className="chip">{creator.lang.toUpperCase()}</span>
                    )}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-3 border-t border-line">
                  {hasLiveTarget && (
                    <button
                      type="button"
                      className="btn-primary btn-sm"
                      onClick={() => void handleStartLive(creator)}
                      disabled={submitting}
                    >
                      <Play size={14} aria-hidden="true" />
                      Record Live
                    </button>
                  )}
                  <NavLink
                    to={`/app/studio?creator=${encodeURIComponent(creator.id)}`}
                    className="btn-secondary btn-sm"
                  >
                    <Edit size={14} aria-hidden="true" />
                    Open in Studio
                  </NavLink>
                  {primaryChannel && (
                    <a
                      href={primaryChannel}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-secondary btn-sm"
                    >
                      <ExternalLink size={14} aria-hidden="true" />
                      Visit Channel
                    </a>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {(creating || editing) && (
        <Dialog
          isOpen
          title={editing ? "Edit Creator" : "New Creator"}
          onClose={() => {
            setCreating(false);
            setEditing(null);
          }}
          size="lg"
        >
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
            {formError && (
              <div
                className="notice error"
                role="alert"
                style={{ maxWidth: "none" }}
              >
                <AlertCircle size={16} aria-hidden="true" />
                <span>{formError}</span>
              </div>
            )}

            <div className="form-grid">
              <div className="field">
                <label htmlFor="creator-name">Name *</label>
                <input
                  id="creator-name"
                  className="input"
                  type="text"
                  value={formData.name ?? ""}
                  onChange={(e) =>
                    setFormData({ ...formData, name: e.target.value })
                  }
                  placeholder="e.g., Ninja"
                  required
                  maxLength={60}
                />
              </div>

              <div className="field">
                <label htmlFor="creator-channel">Channel URL *</label>
                <input
                  id="creator-channel"
                  required
                  maxLength={300}
                  className="input"
                  type="url"
                  value={formData.channel ?? ""}
                  onChange={(e) =>
                    setFormData({ ...formData, channel: e.target.value })
                  }
                  placeholder="https://twitch.tv/... or https://tiktok.com/@..."
                />
              </div>

              <div className="field">
                <label htmlFor="creator-game">Game / Category</label>
                <input
                  id="creator-game"
                  className="input"
                  type="text"
                  value={formData.game ?? ""}
                  onChange={(e) =>
                    setFormData({ ...formData, game: e.target.value })
                  }
                  placeholder="e.g., Valorant"
                />
              </div>

              <div className="field">
                <label htmlFor="creator-style">Caption Style</label>
                <select
                  id="creator-style"
                  className="input"
                  value={formData.style ?? "bounce"}
                  onChange={(e) =>
                    setFormData({ ...formData, style: e.target.value })
                  }
                >
                  <option value="bounce">Bounce</option>
                  <option value="karaoke">Karaoke</option>
                  <option value="pop">Pop</option>
                  <option value="minimal">Minimal</option>
                </select>
              </div>

              <div className="field">
                <label htmlFor="creator-layout">Layout</label>
                <select
                  id="creator-layout"
                  className="input"
                  value={formData.layout ?? "blur"}
                  onChange={(e) =>
                    setFormData({ ...formData, layout: e.target.value })
                  }
                >
                  <option value="blur">Blur</option>
                  <option value="crop">Crop</option>
                  <option value="fit">Fit</option>
                  <option value="split">Split</option>
                  <option value="left">Left</option>
                  <option value="right">Right</option>
                </select>
              </div>

              <div className="field">
                <label htmlFor="creator-max-clips">Max Clips per Video</label>
                <input
                  id="creator-max-clips"
                  className="input"
                  type="number"
                  min="1"
                  max="20"
                  value={formData.max_clips ?? ""}
                  onChange={(e) =>
                    setFormData({
                      ...formData,
                      max_clips:
                        e.target.value === ""
                          ? undefined
                          : Number(e.target.value),
                    })
                  }
                />
              </div>

              <div className="field">
                <label htmlFor="creator-min-len">Min Clip Length (s)</label>
                <input
                  id="creator-min-len"
                  className="input"
                  type="number"
                  min="5"
                  max="120"
                  value={formData.min_len ?? ""}
                  onChange={(e) =>
                    setFormData({
                      ...formData,
                      min_len:
                        e.target.value === ""
                          ? undefined
                          : Number(e.target.value),
                    })
                  }
                />
              </div>

              <div className="field">
                <label htmlFor="creator-max-len">Max Clip Length (s)</label>
                <input
                  id="creator-max-len"
                  className="input"
                  type="number"
                  min="10"
                  max="180"
                  value={formData.max_len ?? ""}
                  onChange={(e) =>
                    setFormData({
                      ...formData,
                      max_len:
                        e.target.value === ""
                          ? undefined
                          : Number(e.target.value),
                    })
                  }
                />
              </div>

              <div className="field">
                <label htmlFor="creator-live-per-hour">
                  Live Clips per Hour
                </label>
                <input
                  id="creator-live-per-hour"
                  className="input"
                  type="number"
                  min="1"
                  max="20"
                  value={formData.live_per_hour ?? ""}
                  onChange={(e) =>
                    setFormData({
                      ...formData,
                      live_per_hour:
                        e.target.value === ""
                          ? undefined
                          : Number(e.target.value),
                    })
                  }
                />
              </div>

              <div className="field">
                <label htmlFor="creator-trigger-words">Trigger Words</label>
                <input
                  id="creator-trigger-words"
                  className="input"
                  type="text"
                  value={formData.trigger_words ?? ""}
                  onChange={(e) =>
                    setFormData({ ...formData, trigger_words: e.target.value })
                  }
                  placeholder="clip that, clip it"
                />
              </div>
            </div>

            <div className="flex flex-wrap gap-6 pt-1">
              <label className="inline-flex items-center gap-2 text-sm text-fg-secondary cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(formData.auto_watch)}
                  onChange={(e) =>
                    setFormData({ ...formData, auto_watch: e.target.checked })
                  }
                />
                Auto-watch new uploads
              </label>

              <label className="inline-flex items-center gap-2 text-sm text-fg-secondary cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(formData.autopost)}
                  onChange={(e) =>
                    setFormData({ ...formData, autopost: e.target.checked })
                  }
                />
                Auto-post clips
              </label>
            </div>

            <div className="flex justify-end gap-3 pt-4 border-t border-line">
              <button
                type="button"
                className="btn-secondary"
                onClick={() => {
                  setCreating(false);
                  setEditing(null);
                }}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="btn-primary"
                disabled={submitting}
              >
                {submitting ? (
                  <>
                    <Loader2
                      size={16}
                      className="animate-spin"
                      aria-hidden="true"
                    />
                    Saving...
                  </>
                ) : (
                  <>
                    <CheckCircle size={16} aria-hidden="true" />
                    {editing ? "Save Changes" : "Create Creator"}
                  </>
                )}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {deleteConfirm && (
        <Dialog
          isOpen
          title="Delete Creator"
          description="Are you sure you want to delete this creator? This action cannot be undone."
          onClose={() => setDeleteConfirm(null)}
          confirmLabel="Delete"
          destructive
          onConfirm={() => void handleDelete(deleteConfirm)}
          size="sm"
        >
          <p className="text-sm text-fg-secondary">
            This will remove the creator and all their settings.
          </p>
        </Dialog>
      )}
    </div>
  );
}
