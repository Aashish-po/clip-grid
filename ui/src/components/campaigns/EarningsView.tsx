/* Campaign earnings dashboard with KPI summary cards, 30/90-day chart, filters, CSV export, and interactive ledger table. */

import { useMemo, useState } from "react";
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
  const [rangeDays, setRangeDays] = useState<30 | 90>(30);
  const currency = earnings?.currency || "USD";
  const csvUrl = getCampaignEarningsCsvUrl(filters);
  const campaignOptions = campaigns.filter((c) => c.mine);

  const chartPoints = useMemo(() => {
    const series = earnings?.daily_series ?? [];
    if (series.length === 0) return [];
    return series.slice(-rangeDays);
  }, [earnings?.daily_series, rangeDays]);

  const maxChartCents = useMemo(
    () =>
      Math.max(
        100,
        ...chartPoints.map((pt) => pt.amount_cents + pt.estimated_cents),
      ),
    [chartPoints],
  );

  return (
    <div className="campaign-earnings">
      <div className="campaign-kpi-grid" aria-label="Earnings summary">
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Total Earned</span>
            {(earnings?.total_earned_cents ?? 0) === 0 &&
              (earnings?.total_estimated_cents ?? 0) > 0 && (
                <span className="campaign-source-pill">Estimated</span>
              )}
          </div>
          <strong>
            {moneyFromCents(
              (earnings?.total_earned_cents ?? 0) > 0
                ? earnings?.total_earned_cents || 0
                : earnings?.total_estimated_cents || 0,
              currency,
            )}
          </strong>
          <small>
            {(earnings?.total_earned_cents ?? 0) > 0
              ? `Confirmed earnings · ${moneyFromCents(earnings?.total_estimated_cents || 0, currency)} total accrued`
              : "Based on self-reported views × campaign RPM"}
          </small>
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
            <span>Available to Withdraw</span>
          </div>
          <strong>
            {moneyFromCents(
              earnings?.available_cents ?? earnings?.payable_cents ?? 0,
              currency,
            )}
          </strong>
          <small>Approved amounts ready for payout</small>
        </article>
        <article className="campaign-kpi-card">
          <div className="campaign-kpi-head">
            <span>Effective RPM</span>
          </div>
          <strong>
            {moneyFromCents(earnings?.effective_rpm_cents || 0, currency)}
          </strong>
          <small>
            Paid out: {moneyFromCents(earnings?.paid_cents || 0, currency)}
          </small>
        </article>
      </div>

      {chartPoints.length > 0 && (
        <section className="campaign-chart-card" aria-label="Earnings over time">
          <div className="campaign-chart-head">
            <strong>Earnings trend</strong>
            <div className="campaign-subtabs">
              <button
                type="button"
                aria-selected={rangeDays === 30}
                onClick={() => setRangeDays(30)}
              >
                30 days
              </button>
              <button
                type="button"
                aria-selected={rangeDays === 90}
                onClick={() => setRangeDays(90)}
              >
                90 days
              </button>
            </div>
          </div>
          <div className="campaign-chart-bars" role="img" aria-label={`Earnings for last ${rangeDays} days`}>
            {chartPoints.map((pt) => {
              const total = pt.amount_cents + pt.estimated_cents;
              const pct = Math.max(4, Math.round((total / maxChartCents) * 100));
              const isEstimated = pt.amount_cents === 0 && pt.estimated_cents > 0;
              return (
                <div
                  key={pt.date}
                  className="campaign-chart-col"
                  title={`${pt.date}: ${moneyFromCents(total, currency)}${isEstimated ? " (Estimated)" : ""}`}
                >
                  <div
                    className={`campaign-chart-bar${isEstimated ? " estimated" : ""}`}
                    style={{ height: `${pct}%` }}
                  />
                  <span>{pt.date.slice(5)}</span>
                </div>
              );
            })}
          </div>
        </section>
      )}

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
                      {moneyFromCents(entry.amount_cents, entry.currency || currency)}
                    </strong>
                    {entry.estimated && (
                      <span
                        className="campaign-source-pill"
                        style={{ marginLeft: 6 }}
                      >
                        Estimated
                      </span>
                    )}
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
