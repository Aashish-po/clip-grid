/* Individual submitted clip row with inline post URL/views editing and OAuth publish trigger. */

import { useState } from "react";
import { Check, ExternalLink, Film, Send, Trash2 } from "lucide-react";
import {
  formatClipDuration,
  moneyFromCents,
  type CampaignSubmission,
} from "../../api/campaigns";

interface SubmissionRowProps {
  submission: CampaignSubmission;
  busy?: boolean;
  onUpdate: (
    subId: string,
    patch: { platform?: string; post_url?: string; views?: number },
  ) => Promise<void>;
  onDelete: (subId: string) => Promise<void>;
  onPublishOAuth?: (submission: CampaignSubmission) => void;
}

const PLATFORMS = [
  { value: "", label: "Platform" },
  { value: "youtube", label: "YouTube" },
  { value: "instagram", label: "Instagram" },
  { value: "tiktok", label: "TikTok" },
] as const;

const STATUS_LABELS: Record<CampaignSubmission["status"], string> = {
  draft: "Draft",
  ready: "Ready",
  posted: "Posted",
  verified: "Verified",
  rejected: "Rejected",
};

export default function SubmissionRow({
  submission,
  busy = false,
  onUpdate,
  onDelete,
  onPublishOAuth,
}: SubmissionRowProps) {
  const [platform, setPlatform] = useState(submission.platform || "");
  const [postUrl, setPostUrl] = useState(submission.post_url || "");
  const [views, setViews] = useState(String(submission.views || 0));
  const [saving, setSaving] = useState(false);

  const canPublish = Boolean(
    submission.job_id && submission.clip_id && onPublishOAuth,
  );
  const aspectText =
    submission.width && submission.height
      ? `${submission.width}×${submission.height}`
      : "";

  const handleSave = async () => {
    setSaving(true);
    try {
      await onUpdate(submission.id, {
        platform: platform || undefined,
        post_url: postUrl.trim(),
        views: Math.max(0, Math.round(Number(views) || 0)),
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <article className="campaign-submission-row">
      <div className="campaign-submission-top">
        <div className="campaign-submission-thumb">
          {submission.video_url ? (
            <video
              src={submission.video_url}
              preload="metadata"
              muted
              playsInline
            />
          ) : (
            <Film size={18} aria-hidden="true" />
          )}
        </div>
        <div className="campaign-submission-info">
          <div className="campaign-submission-badges">
            <span className={`campaign-status-pill status-${submission.status}`}>
              {STATUS_LABELS[submission.status] || submission.status}
            </span>
            <span className="campaign-source-pill">
              {submission.source_kind === "upload"
                ? "Uploaded"
                : submission.source_kind === "auto"
                  ? "Auto-attached"
                  : "ClipGrid render"}
            </span>
            <strong className="campaign-submission-payout">
              {moneyFromCents(submission.estimated_cents)} est.
            </strong>
          </div>
          <div className="campaign-submission-meta">
            <span>{formatClipDuration(submission.duration)}</span>
            {aspectText && <span>{aspectText}</span>}
            {submission.post_url && (
              <a
                href={submission.post_url}
                target="_blank"
                rel="noreferrer"
                className="campaign-inline-link"
              >
                Live post <ExternalLink size={12} aria-hidden="true" />
              </a>
            )}
          </div>
        </div>
        <button
          type="button"
          className="campaign-dismiss"
          aria-label="Remove submission"
          disabled={busy || saving}
          onClick={() => void onDelete(submission.id)}
        >
          <Trash2 size={15} aria-hidden="true" />
        </button>
      </div>

      <div className="campaign-submission-controls">
        <select
          className="input"
          aria-label="Submission platform"
          value={platform}
          onChange={(event) => setPlatform(event.target.value)}
          disabled={busy || saving}
        >
          {PLATFORMS.map((item) => (
            <option key={item.value} value={item.value}>
              {item.label}
            </option>
          ))}
        </select>
        <input
          className="input"
          type="url"
          aria-label="Post URL"
          placeholder="https:// posted clip link"
          value={postUrl}
          onChange={(event) => setPostUrl(event.target.value)}
          disabled={busy || saving}
        />
        <input
          className="input campaign-views-input"
          type="number"
          min="0"
          step="1"
          aria-label="View count"
          placeholder="Views"
          value={views}
          onChange={(event) => setViews(event.target.value)}
          disabled={busy || saving}
        />
      </div>

      <div className="campaign-submission-actions">
        <button
          type="button"
          className="btn-secondary"
          disabled={busy || saving}
          onClick={() => void handleSave()}
        >
          <Check size={14} aria-hidden="true" /> {saving ? "Saving…" : "Save"}
        </button>
        {canPublish && (
          <button
            type="button"
            className="btn-primary"
            disabled={busy || saving}
            onClick={() => onPublishOAuth?.(submission)}
          >
            <Send size={14} aria-hidden="true" /> Publish via OAuth
          </button>
        )}
      </div>
    </article>
  );
}
