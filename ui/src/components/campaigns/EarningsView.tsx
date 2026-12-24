/* Campaign earnings dashboard with KPI summary cards, filters, CSV export, and interactive ledger table. */

import { Download, ExternalLink } from "lucide-react";
import {
  getCampaignEarningsCsvUrl,
  moneyFromCents,
  type Campaign,
  type EarningsFilters,
  type EarningsStatus,
  type EarningsSummary,
} from "../../api/campaigns";

interface EarningsViewProps {
  earnings: EarningsSummary | null;
  loading: boolean;
  campaigns: Campaign[];
  filters: EarningsFilters;
  onFiltersChange: (next: EarningsFilters) => void;
  onOpenCampaign: (campaignKey: string) => void;
}

const STATUS_FILTERS: Array<{ value: "" | EarningsStatus; label: string }> = [
  { value: "", label: "All" },
  { value: "estimated", label: "Estimated" },
  { value: "pending_review", label: "Pending" },
  { value: "payable", label: "Payable" },
  { value: "paid", label: "Paid" },
];

const ENTRY_STATUS_LABEL: Record<EarningsStatus, string> = {
  estimated: "Estimated",
  pending_review: "Pending review",
  payable: "Payable",
  paid: "Paid",
};

export default function EarningsView({
  earnings,
  loading,
  campaigns,
  filters,
  onFiltersChange,
  onOpenCampaign,
}: EarningsViewProps) {
  const currency = earnings?.currency || "USD";
  const csvUrl = getCampaignEarningsCsvUrl(filters);
  const campaignOptions = campaigns.filter((c) => c.mine);

  return (
    <div className="campaign-earnings">
      <div className="campaign-kpi-grid" aria-label="Earnings summary">
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Estimated Total</span>
            <span className="campaign-source-pill">Estimated</span>
          </div>
          <strong>
            {moneyFromCents(earnings?.total_estimated_cents || 0, currency)}
          </strong>
          <small>Based on self-reported views × campaign RPM</small>
        </article>
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Pending Review</span>
          </div>
          <strong>
            {moneyFromCents(earnings?.pending_cents || 0, currency)}
          </strong>
          <small>Submitted clips awaiting verification</small>
        </article>
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Ready / Payable</span>
          </div>
          <strong>
            {moneyFromCents(earnings?.payable_cents || 0, currency)}
          </strong>
          <small>Approved amounts ready for payout</small>
        </article>
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Paid Out</span>
          </div>
          <strong>{moneyFromCents(earnings?.paid_cents || 0, currency)}</strong>
          <small>Completed campaign payouts</small>
        </article>
      </div>

      <div className="campaign-earnings-toolbar">
        <div className="campaign-earnings-filters">
          <label className="campaign-sort">
            <span>Status</span>
            <select
              className="input"
              value={filters.status || ""}
              onChange={(event) =>
                onFiltersChange({
                  ...filters,
                  status: event.target.value as "" | EarningsStatus,
                })
              }
            >
              {STATUS_FILTERS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <label className="campaign-sort">
            <span>Campaign</span>
            <select
              className="input"
              value={filters.campaign_key || ""}
              onChange={(event) =>
                onFiltersChange({
                  ...filters,
                  campaign_key: event.target.value,
                })
              }
            >
              <option value="">All campaigns</option>
              {campaignOptions.map((campaign) => (
                <option key={campaign.key} value={campaign.key}>
                  {campaign.title}
                </option>
              ))}
            </select>
          </label>
        </div>

        <a
          className="btn-secondary"
          href={csvUrl}
          download="clipgrid-earnings.csv"
        >
          <Download size={15} aria-hidden="true" /> Export CSV
        </a>
      </div>

      {loading && !earnings ? (
        <div className="campaign-empty">
          <p>Loading earnings ledger…</p>
        </div>
      ) : !earnings || earnings.entries.length === 0 ? (
        <div className="campaign-empty">
          <h2>No earnings recorded yet</h2>
          <p>
            Join a campaign, submit a clip, and log its posted link and views to
            estimate your earnings.
          </p>
        </div>
      ) : (
        <div className="campaign-ledger-wrap">
          <table className="campaign-ledger">
            <thead>
              <tr>
                <th>Campaign</th>
                <th>Clip / Post</th>
                <th>Platform</th>
                <th>Views</th>
                <th>RPM</th>
                <th>Amount</th>
                <th>Status</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody>
              {earnings.entries.map((entry) => (
                <tr
                  key={entry.id}
                  onClick={() => onOpenCampaign(entry.campaign_key)}
                >
                  <td>
                    <button
                      type="button"
                      className="campaign-ledger-link"
                      onClick={(event) => {
                        event.stopPropagation();
                        onOpenCampaign(entry.campaign_key);
                      }}
                    >
                      <strong>{entry.campaign_title}</strong>
                      {entry.brand && <span>{entry.brand}</span>}
                    </button>
                  </td>
                  <td>
                    {entry.post_url ? (
                      <a
                        href={entry.post_url}
                        target="_blank"
                        rel="noreferrer"
                        className="campaign-inline-link"
                        onClick={(event) => event.stopPropagation()}
                      >
                        View post <ExternalLink size={12} aria-hidden="true" />
                      </a>
                    ) : (
                      <span className="campaign-muted-note">
                        {entry.submission_id}
                      </span>
                    )}
                  </td>
                  <td className="campaign-cap">{entry.platform || "—"}</td>
                  <td>{entry.views.toLocaleString()}</td>
                  <td>
                    {entry.rpm_cents !== undefined
                      ? moneyFromCents(entry.rpm_cents, currency)
                      : "—"}
                  </td>
                  <td>
                    <strong>
                      {moneyFromCents(entry.amount_cents, currency)}
                    </strong>
                  </td>
                  <td>
                    <span className={`campaign-status-pill status-${entry.status}`}>
                      {ENTRY_STATUS_LABEL[entry.status] || entry.status}
                    </span>
                  </td>
                  <td>
                    <span className="campaign-source-pill">
                      {entry.source === "manual" ? "Manual" : "Synced"}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
