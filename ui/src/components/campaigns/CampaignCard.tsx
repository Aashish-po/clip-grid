/* Campaign card with source badge and status-aware participation CTA. */

import { ExternalLink, Upload } from "lucide-react";
import {
  membershipLabel,
  money,
  payLabel,
  sourceLabel,
  type Campaign,
  type MembershipStatus,
} from "../../api/campaigns";

interface CampaignCardProps {
  campaign: Campaign;
  membershipStatus?: MembershipStatus;
  submissionCount?: number;
  joining?: boolean;
  onOpen: (options?: { focusUpload?: boolean }) => void;
  onEdit: () => void;
  onJoin: () => void;
}

export default function CampaignCard({
  campaign,
  membershipStatus,
  submissionCount = 0,
  joining = false,
  onOpen,
  onEdit,
  onJoin,
}: CampaignCardProps) {
  const spent =
    campaign.budget > 0
      ? Math.max(0, Math.min(100, (campaign.spent / campaign.budget) * 100))
      : 0;
  const effectiveStatus = membershipStatus ?? campaign.membership?.status;
  const count = submissionCount || campaign.membership?.submission_count || 0;
  const showSourcePill = Boolean(campaign.source);

  return (
    <article className={`campaign-card tone-${campaign.color || 0}`}>
      <button
        type="button"
        className="campaign-card-open"
        onClick={() => onOpen()}
        aria-label={`Open ${campaign.title}`}
      >
        <span className="campaign-card-cover">
          {campaign.thumb ? (
            <img src={campaign.thumb} alt="" loading="lazy" />
          ) : (
            <span className="campaign-cover-placeholder">
              {campaign.brand || campaign.title.slice(0, 1)}
            </span>
          )}
          <span className="campaign-pay">{payLabel(campaign)}</span>
        </span>
        <span className="campaign-card-meta">
          <strong>
            {campaign.brand ||
              (campaign.mine ? "My campaign" : "Brand campaign")}
          </strong>
          {campaign.verified && (
            <span className="campaign-verified" aria-label="Verified">
              Verified
            </span>
          )}
          {showSourcePill && (
            <span className="campaign-source-pill">
              {sourceLabel(campaign.source)}
            </span>
          )}
          {campaign.category && (
            <span className="campaign-category">{campaign.category}</span>
          )}
        </span>
        <span className="campaign-card-title">{campaign.title}</span>
        <span className="campaign-card-about">
          {campaign.about || "Open for campaign details."}
        </span>
        {campaign.budget > 0 && (
          <span className="campaign-budget">
            <span className="campaign-progress">
              <span style={{ width: `${spent}%` }} />
            </span>
            <span>
              {money(campaign.left)} left of {money(campaign.budget)}
            </span>
          </span>
        )}
        <span className="campaign-platforms">
          {campaign.platforms.slice(0, 4).map((platform) => (
            <span key={platform}>{platform}</span>
          ))}
        </span>
      </button>

      <div className="campaign-card-actions">
        {campaign.mine && (
          <button type="button" className="btn-secondary" onClick={onEdit}>
            {campaign.ready ? "Edit" : "Set it up"}
          </button>
        )}

        {!effectiveStatus ? (
          <>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => onOpen()}
            >
              Details
            </button>
            {!campaign.mine && campaign.url && (
              <a
                className="btn-secondary"
                href={campaign.url}
                target="_blank"
                rel="noreferrer"
              >
                Open <ExternalLink size={14} />
              </a>
            )}
            <button
              type="button"
              className="btn-primary"
              onClick={onJoin}
              disabled={joining}
            >
              {joining
                ? "Joining…"
                : campaign.mine
                  ? "Join"
                  : "Save & Join"}
            </button>
          </>
        ) : effectiveStatus === "joined" ? (
          <>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => onOpen()}
            >
              Details
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => onOpen({ focusUpload: true })}
            >
              <Upload size={14} aria-hidden="true" /> Upload Clip
            </button>
          </>
        ) : (
          <>
            <span
              className={`campaign-status-pill status-${effectiveStatus}`}
            >
              {membershipLabel(effectiveStatus, count)}
            </span>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => onOpen()}
            >
              Details
            </button>
          </>
        )}
      </div>
    </article>
  );
}
