/* Campaign detail drawer with participation banner, compliance checklist, dual-source clip adder, and submissions list. */

import { useEffect, useRef, useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import {
  membershipLabel,
  money,
  payLabel,
  sourceLabel,
  type CampaignDetail,
  type CampaignSubmission,
  type CreatorProfile,
} from "../../api/campaigns";
import ClipSubmissionDropzone, {
  type SelectedClipMetadata,
} from "./ClipSubmissionDropzone";
import SubmissionRow from "./SubmissionRow";

interface CampaignDrawerProps {
  detail: CampaignDetail;
  creators: CreatorProfile[];
  creatorId: string;
  maxClipMb: number;
  uploadProgress: Record<string, number>;
  focusUpload?: boolean;
  drawerLogoBusy?: boolean;
  pending?: string;
  onCreatorChange: (id: string) => void;
  onAssignCreator: () => void;
  onUploadLogo: (file: File) => void;
  onEdit: () => void;
  onRemove: () => void;
  onJoin: () => void;
  onLeave: () => void;
  onUploadClip: (file: File, tempId: string) => Promise<void>;
  onAttachJobClip: (jobId: string, clipId: string) => Promise<void>;
  onUpdateSubmission: (
    subId: string,
    patch: { platform?: string; post_url?: string; views?: number },
  ) => Promise<void>;
  onDeleteSubmission: (subId: string) => Promise<void>;
  onPublishOAuth?: (submission: CampaignSubmission) => void;
  onSubModalChange?: (active: boolean) => void;
  onClose: () => void;
}

export default function CampaignDrawer({
  detail,
  creators,
  creatorId,
  maxClipMb,
  uploadProgress,
  focusUpload = false,
  drawerLogoBusy = false,
  pending = "",
  onCreatorChange,
  onAssignCreator,
  onUploadLogo,
  onEdit,
  onRemove,
  onJoin,
  onLeave,
  onUploadClip,
  onAttachJobClip,
  onUpdateSubmission,
  onDeleteSubmission,
  onPublishOAuth,
  onSubModalChange,
  onClose,
}: CampaignDrawerProps) {
  const [selectedMeta, setSelectedMeta] =
    useState<SelectedClipMetadata | null>(null);
  const [hashtagsCopied, setHashtagsCopied] = useState(false);
  const dropzoneRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (focusUpload && dropzoneRef.current) {
      dropzoneRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [focusUpload, detail.key, detail.membership]);

  const requirements = detail.requirements;
  const minDur = requirements?.min_duration_sec ?? 15;
  const maxDur = requirements?.max_duration_sec ?? 60;
  const requiredTags =
    requirements?.required_hashtags?.length
      ? requirements.required_hashtags
      : detail.hashtags;

  const isVertical =
    selectedMeta?.width && selectedMeta?.height
      ? Math.abs(selectedMeta.width / selectedMeta.height - 9 / 16) < 0.08
      : null;
  const isDurationOk =
    selectedMeta?.duration !== undefined
      ? selectedMeta.duration >= minDur && selectedMeta.duration <= maxDur
      : null;

  const copyHashtags = async () => {
    const text = requiredTags.join(" ");
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setHashtagsCopied(true);
      window.setTimeout(() => setHashtagsCopied(false), 2500);
    } catch {
      setHashtagsCopied(false);
    }
  };

  const membership = detail.membership;
  const submissions = membership?.submissions ?? [];
  const busy = pending === detail.key;

  return (
    <div
      className="campaign-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="campaign-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="campaign-detail-title"
      >
        <header className="campaign-drawer-head">
          <div className="campaign-drawer-head-meta">
            <span>
              {detail.brand || (detail.mine ? "My campaign" : "Content Rewards")}
            </span>
            <span className="campaign-source-pill">
              {sourceLabel(detail.source)}
            </span>
          </div>
          <button
            type="button"
            className="campaign-dismiss"
            aria-label="Close details"
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </header>

        {detail.thumb && (
          <img className="campaign-detail-cover" src={detail.thumb} alt="" />
        )}

        <div className="campaign-detail-body">
          <div className="campaign-pay">{payLabel(detail)}</div>
          <h2 id="campaign-detail-title">{detail.title}</h2>
          <p className="campaign-detail-summary">{detail.about}</p>

          {membership ? (
            <section className="campaign-participation" aria-label="Participation">
              <div className="campaign-participation-head">
                <div>
                  <h3>Participation</h3>
                  <span
                    className={`campaign-status-pill status-${membership.status}`}
                  >
                    {membershipLabel(membership.status, submissions.length)}
                  </span>
                </div>
                {submissions.length === 0 && (
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy}
                    onClick={onLeave}
                  >
                    Leave
                  </button>
                )}
              </div>

              <div className="campaign-checklist" aria-label="Compliance checklist">
                <span
                  className={`campaign-check-pill${
                    isVertical === true
                      ? " pass"
                      : isVertical === false
                        ? " fail"
                        : ""
                  }`}
                >
                  <Check size={12} aria-hidden="true" /> 9:16 aspect
                </span>
                <span
                  className={`campaign-check-pill${
                    isDurationOk === true
                      ? " pass"
                      : isDurationOk === false
                        ? " fail"
                        : ""
                  }`}
                >
                  <Check size={12} aria-hidden="true" /> {minDur}–{maxDur}s
                  duration
                </span>
                {requiredTags.length > 0 && (
                  <button
                    type="button"
                    className={`campaign-check-pill${hashtagsCopied ? " pass" : ""}`}
                    onClick={() => void copyHashtags()}
                  >
                    {hashtagsCopied ? (
                      <Check size={12} aria-hidden="true" />
                    ) : (
                      <Copy size={12} aria-hidden="true" />
                    )}
                    {hashtagsCopied ? "Hashtags copied" : "Copy hashtags"}
                  </button>
                )}
              </div>

              <div ref={dropzoneRef}>
                <ClipSubmissionDropzone
                  maxClipMb={maxClipMb}
                  uploadProgress={uploadProgress}
                  busy={busy}
                  onUploadFile={onUploadClip}
                  onAttachJobClip={onAttachJobClip}
                  onMetadataChange={setSelectedMeta}
                  onSubModalChange={onSubModalChange}
                />
              </div>

              <div className="campaign-submissions">
                <h4>Submitted clips ({submissions.length})</h4>
                {submissions.length === 0 ? (
                  <p className="campaign-muted-note">
                    No clips submitted yet. Upload a clip or pick one from your
                    ClipGrid renders above.
                  </p>
                ) : (
                  <div className="campaign-submission-list">
                    {submissions.map((submission) => (
                      <SubmissionRow
                        key={submission.id}
                        submission={submission}
                        busy={busy}
                        onUpdate={onUpdateSubmission}
                        onDelete={onDeleteSubmission}
                        onPublishOAuth={onPublishOAuth}
                      />
                    ))}
                  </div>
                )}
              </div>
            </section>
          ) : (
            <div className="campaign-join-banner">
              <div>
                <strong>Ready to clip for this campaign?</strong>
                <p>
                  {detail.mine
                    ? "Join to attach clips, track compliance, and log earnings."
                    : "Save this campaign and join to upload clips and track earnings."}
                </p>
              </div>
              <button
                type="button"
                className="btn-primary"
                disabled={busy}
                onClick={onJoin}
              >
                {busy
                  ? "Joining…"
                  : detail.mine
                    ? "Join Campaign"
                    : "Save & Join"}
              </button>
            </div>
          )}

          <h3>Campaign brief</h3>
          <p className="campaign-brief">
            {detail.brief || detail.about || "No brief provided."}
          </p>

          {detail.pay?.length ? (
            <div className="campaign-pay-table">
              <h3>Pay by platform</h3>
              {detail.pay.map((pay) => (
                <div key={pay.platform}>
                  <span>{pay.platform}</span>
                  <strong>{money(pay.rate)} per 1K views</strong>
                </div>
              ))}
            </div>
          ) : null}

          {detail.hashtags.length > 0 && (
            <p className="campaign-hashtags">{detail.hashtags.join(" ")}</p>
          )}

          <div className="campaign-platforms">
            {detail.platforms.map((platform) => (
              <span key={platform}>{platform}</span>
            ))}
          </div>

          {detail.mine ? (
            <>
              <label className="campaign-field">
                <span>Campaign logo</span>
                <span className="campaign-file">
                  <Upload size={15} />{" "}
                  {drawerLogoBusy ? "Uploading…" : "Choose an image"}
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp,image/gif"
                    disabled={drawerLogoBusy}
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (file) onUploadLogo(file);
                      event.currentTarget.value = "";
                    }}
                  />
                </span>
              </label>

              <label className="campaign-field">
                <span>Use this campaign for a streamer</span>
                <select
                  className="input"
                  value={creatorId}
                  onChange={(event) => onCreatorChange(event.target.value)}
                >
                  <option value="">Choose a streamer</option>
                  {creators.map((creator) => (
                    <option key={creator.id} value={creator.id}>
                      {creator.name}
                    </option>
                  ))}
                </select>
              </label>

              <button
                type="button"
                className="btn-primary full"
                onClick={onAssignCreator}
                disabled={!creatorId || Boolean(pending)}
              >
                <Check size={16} />{" "}
                {busy ? "Saving…" : "Use for this streamer"}
              </button>

              <div className="campaign-drawer-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={onEdit}
                >
                  Edit
                </button>
                <button
                  type="button"
                  className="btn-danger"
                  onClick={onRemove}
                  disabled={Boolean(pending)}
                >
                  <Trash2 size={15} /> Remove
                </button>
              </div>
            </>
          ) : (
            <div className="campaign-drawer-actions">
              {detail.url && (
                <a
                  className="btn-secondary"
                  href={detail.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open campaign <ExternalLink size={15} />
                </a>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
