/* Manage campaigns and branding.

Creators can edit campaign details, choose logos and review usage.
*/

import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import {
  Check,
  ExternalLink,
  Plus,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { PageHeader } from "../components/ui";
import { apiFetch, usePoll } from "../lib/api";
import "../styles/discover.css";
import "../styles/campaigns.css";

interface Campaign {
  key: string;
  source: "contentrewards" | "own";
  id: string;
  title: string;
  brand: string;
  category: string;
  about: string;
  brief: string;
  rate: number;
  pool: boolean;
  budget: number;
  spent: number;
  left: number;
  creators: number;
  platforms: string[];
  verified: boolean;
  apply: boolean;
  launched: number;
  thumb: string;
  logo: string;
  url: string;
  mine: boolean;
  ready: boolean;
  hashtags: string[];
  color: number;
  imported_id: string;
  pay?: {
    platform: string;
    rate: number;
    min_payout: number;
    max_payout: number;
  }[];
}

interface CampaignList {
  campaigns: Campaign[];
  source: string;
  own: number;
  public: boolean;
}

function getCampaigns(signal?: AbortSignal) {
  return apiFetch<CampaignList>("/api/campaigns", { signal });
}

function getCampaign(key: string, signal?: AbortSignal) {
  return apiFetch<Campaign>(`/api/campaigns/${encodeURIComponent(key)}`, {
    signal,
  });
}

function saveCampaign(
  data: Partial<Campaign> & { name?: string; imported_id?: string },
  key?: string,
) {
  return apiFetch<Campaign>(
    key ? `/api/campaigns/${encodeURIComponent(key)}` : "/api/campaigns",
    {
      method: key ? "PUT" : "POST",
      body: JSON.stringify(data),
    },
  );
}

function deleteCampaign(key: string) {
  return apiFetch<{ ok: boolean }>(
    `/api/campaigns/${encodeURIComponent(key)}`,
    {
      method: "DELETE",
    },
  );
}

function applyCampaign(key: string, creatorId: string) {
  return apiFetch<{ campaign: Campaign; creator: { id: string } }>(
    `/api/campaigns/${encodeURIComponent(key)}/use`,
    {
      method: "POST",
      body: JSON.stringify({ creator_id: creatorId }),
    },
  );
}

async function uploadCampaignLogo(key: string, file: File) {
  const form = new FormData();
  form.set("file", file);
  return apiFetch<Campaign>(`/api/campaigns/${encodeURIComponent(key)}/logo`, {
    method: "POST",
    body: form,
  });
}

interface Creator {
  id: string;
  name: string;
}

interface CampaignForm {
  name: string;
  brand: string;
  url: string;
  rate: string;
  budget: string;
  brief: string;
  hashtags: string;
  color: number;
  ready: boolean;
}

const EMPTY_FORM: CampaignForm = {
  name: "",
  brand: "",
  url: "",
  rate: "",
  budget: "",
  brief: "",
  hashtags: "",
  color: 0,
  ready: false,
};

const SORTS = [
  ["popular", "Popular"],
  ["pay", "Pay"],
  ["left", "Money left"],
  ["newest", "Newest"],
] as const;
const EMPTY_CAMPAIGNS: Campaign[] = [];

function money(value: number) {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: value < 10 ? 2 : 0,
    notation: value >= 10_000 ? "compact" : "standard",
  }).format(value || 0);
}

function payLabel(campaign: Campaign) {
  return campaign.pool
    ? `${money(campaign.budget)} prize pool`
    : `${money(campaign.rate)} per 1K views`;
}

function formFrom(campaign: Campaign): CampaignForm {
  return {
    name: campaign.title,
    brand: campaign.brand,
    url: campaign.url,
    rate: String(campaign.rate || ""),
    budget: String(campaign.budget || ""),
    brief: campaign.brief || campaign.about,
    hashtags: campaign.hashtags.join(" "),
    color: campaign.color || 0,
    ready: campaign.ready,
  };
}

export default function Campaigns() {
  const [tab, setTab] = useState<"find" | "mine">("find");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<(typeof SORTS)[number][0]>("popular");
  const [campaignOverrides, setCampaignOverrides] = useState<{
    source: CampaignList | null;
    rows: Campaign[];
  } | null>(null);
  const [active, setActive] = useState<Campaign | null>(null);
  const [editor, setEditor] = useState<Campaign | null | false>(false);
  const [form, setForm] = useState<CampaignForm>(EMPTY_FORM);
  const [logoFile, setLogoFile] = useState<File | null>(null);
  const [drawerLogoBusy, setDrawerLogoBusy] = useState(false);
  const [creators, setCreators] = useState<Creator[]>([]);
  const [creatorId, setCreatorId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState("");
  const {
    data,
    loading,
    error: loadError,
    reload,
  } = usePoll(getCampaigns, 60_000);
  const rows =
    campaignOverrides?.source === data
      ? campaignOverrides.rows
      : (data?.campaigns ?? EMPTY_CAMPAIGNS);

  useEffect(() => {
    if (!active && editor === false) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (editor !== false) setEditor(false);
        else setActive(null);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [active, editor]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const visible = rows.filter((campaign) => {
      if (tab === "mine" && !campaign.mine) return false;
      return (
        !needle ||
        [
          campaign.title,
          campaign.brand,
          campaign.category,
          campaign.about,
        ].some((value) => value.toLowerCase().includes(needle))
      );
    });
    return visible.sort((a, b) => {
      if (a.mine !== b.mine) return a.mine ? -1 : 1;
      if (sort === "pay") return b.rate - a.rate;
      if (sort === "left") return b.left - a.left;
      if (sort === "newest") return b.launched - a.launched;
      return b.creators - a.creators;
    });
  }, [query, rows, sort, tab]);

  const refresh = () => {
    setCampaignOverrides(null);
    reload();
  };

  const openCampaign = async (campaign: Campaign) => {
    setActive(campaign);
    setError("");
    setNotice("");
    setCreatorId("");
    if (campaign.mine) {
      void loadCreators();
    }
    try {
      const detail = await getCampaign(campaign.key);
      setActive(detail);
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't load the campaign details.",
      );
      setNotice("");
    }
  };

  const openEditor = (campaign: Campaign | null) => {
    setEditor(campaign);
    setForm(campaign ? formFrom(campaign) : EMPTY_FORM);
    setLogoFile(null);
    setError("");
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      let saved = await saveCampaign(
        {
          name: form.name,
          brand: form.brand,
          url: form.url,
          rate: Number(form.rate) || 0,
          budget: Number(form.budget) || 0,
          brief: form.brief,
          hashtags: form.hashtags.split(/[\s,]+/).filter(Boolean),
          color: form.color,
          ready: form.ready,
        },
        editor ? editor.key : undefined,
      );
      if (logoFile) saved = await uploadCampaignLogo(saved.key, logoFile);
      setCampaignOverrides({
        source: data,
        rows: [saved, ...rows.filter((row) => row.key !== saved.key)],
      });
      setActive((current) => (current?.key === saved.key ? saved : current));
      setEditor(false);
      setNotice("Campaign saved.");
      setError("");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't save the campaign.",
      );
    } finally {
      setBusy(false);
    }
  };

  const importCampaign = async (campaign: Campaign) => {
    setPending(campaign.key);
    setError("");
    setNotice("");
    try {
      const saved = await saveCampaign({ imported_id: campaign.id });
      setCampaignOverrides({
        source: data,
        rows: [
          saved,
          ...rows.filter(
            (row) => row.key !== saved.key && row.id !== campaign.id,
          ),
        ],
      });
      setNotice("Campaign added to My campaigns.");
      setActive(saved);
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't add that campaign.",
      );
    } finally {
      setPending("");
    }
  };

  const removeCampaign = async (campaign: Campaign) => {
    if (!window.confirm(`Remove "${campaign.title}" from your campaigns?`))
      return;
    setPending(campaign.key);
    setError("");
    setNotice("");
    try {
      await deleteCampaign(campaign.key);
      setCampaignOverrides({
        source: data,
        rows: rows.filter((row) => row.key !== campaign.key),
      });
      setActive(null);
      setNotice("Campaign removed.");
      setError("");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't remove the campaign.",
      );
    } finally {
      setPending("");
    }
  };

  const loadCreators = async () => {
    try {
      const rows = await apiFetch<Creator[]>("/api/creator-profiles");
      setCreators(rows);
      if (rows.length) setCreatorId((current) => current || rows[0].id);
      setError("");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't load your creators.",
      );
    }
  };

  const assignCampaign = async (campaign: Campaign) => {
    if (!campaign.mine || !creatorId) return;
    setPending(campaign.key);
    setError("");
    setNotice("");
    try {
      await applyCampaign(campaign.key, creatorId);
      setNotice(
        "Campaign linked. New videos and recordings for this streamer will carry it.",
      );
      setError("");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't link that campaign.",
      );
    } finally {
      setPending("");
    }
  };

  const uploadDrawerLogo = async (file: File) => {
    if (!active?.mine) return;
    setDrawerLogoBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await uploadCampaignLogo(active.key, file);
      setActive(saved);
      setCampaignOverrides({
        source: data,
        rows: [saved, ...rows.filter((row) => row.key !== saved.key)],
      });
      setNotice("Campaign logo updated.");
      setError("");
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "Couldn't upload that logo.",
      );
    } finally {
      setDrawerLogoBusy(false);
    }
  };

  return (
    <div className="page campaigns-page">
      <PageHeader
        title="Campaigns"
        subtitle="Find brand briefs or keep your own campaign details together."
        actions={
          <button
            type="button"
            className="btn-primary"
            onClick={() => openEditor(null)}
          >
            <Plus size={17} aria-hidden="true" /> New campaign
          </button>
        }
      />

      <div className="campaign-tabs" role="tablist" aria-label="Campaigns">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "find"}
          onClick={() => setTab("find")}
        >
          Find
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "mine"}
          onClick={() => setTab("mine")}
        >
          My campaigns
        </button>
      </div>

      <div className="campaign-toolbar">
        <label className="campaign-search">
          <Search size={16} aria-hidden="true" />
          <span className="sr-only">Search campaigns</span>
          <input
            className="input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search title, brand or brief"
          />
        </label>
        <label className="campaign-sort">
          <span>Sort by</span>
          <select
            className="input"
            value={sort}
            onChange={(event) => setSort(event.target.value as typeof sort)}
          >
            {SORTS.map(([value, label]) => (
              <option value={value} key={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {(error || loadError || notice) && (
        <div
          className={`campaign-notice${notice ? " success" : ""}`}
          role="status"
        >
          {error || notice || loadError}
          {loadError && !error && !notice && (
            <button type="button" className="text-button" onClick={refresh}>
              Retry
            </button>
          )}
          {notice && (
            <button
              type="button"
              aria-label="Dismiss"
              className="campaign-dismiss"
              onClick={() => setNotice("")}
            >
              <X size={15} />
            </button>
          )}
        </div>
      )}

      {tab === "mine" && (
        <div className="campaign-source-note">
          Your campaign details stay on this ClipGrid account.
        </div>
      )}
      {!data && loading ? (
        <div className="campaign-grid" aria-label="Loading campaigns">
          {Array.from({ length: 6 }, (_, index) => (
            <div className="campaign-skeleton" key={index} />
          ))}
        </div>
      ) : filtered.length ? (
        <div className="campaign-grid">
          {filtered.map((campaign) => (
            <CampaignCard
              key={campaign.key}
              campaign={campaign}
              onOpen={() => void openCampaign(campaign)}
              onEdit={() => openEditor(campaign)}
              onImport={() => void importCampaign(campaign)}
              importing={pending === campaign.key}
            />
          ))}
        </div>
      ) : (
        <div className="campaign-empty">
          <h2>
            {tab === "mine" ? "No campaigns saved yet" : "No campaigns found"}
          </h2>
          <p>
            {tab === "mine"
              ? "Create your own campaign or save one from Find."
              : "Try a different search, or make a campaign of your own."}
          </p>
          {tab === "mine" && (
            <button
              type="button"
              className="btn-primary"
              onClick={() => openEditor(null)}
            >
              <Plus size={16} /> Create campaign
            </button>
          )}
        </div>
      )}

      {active && (
        <div
          className="campaign-overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setActive(null);
          }}
        >
          <section
            className="campaign-drawer"
            role="dialog"
            aria-modal="true"
            aria-labelledby="campaign-detail-title"
          >
            <header className="campaign-drawer-head">
              <span>
                {active.brand ||
                  (active.mine ? "My campaign" : "Content Rewards")}
              </span>
              <button
                type="button"
                className="campaign-dismiss"
                aria-label="Close details"
                onClick={() => setActive(null)}
              >
                <X size={18} />
              </button>
            </header>
            {active.thumb && (
              <img
                className="campaign-detail-cover"
                src={active.thumb}
                alt=""
              />
            )}
            <div className="campaign-detail-body">
              <div className="campaign-pay">{payLabel(active)}</div>
              <h2 id="campaign-detail-title">{active.title}</h2>
              <p className="campaign-detail-summary">{active.about}</p>
              <h3>Campaign brief</h3>
              <p className="campaign-brief">
                {active.brief || active.about || "No brief provided."}
              </p>
              {active.pay?.length ? (
                <div className="campaign-pay-table">
                  <h3>Pay by platform</h3>
                  {active.pay.map((pay) => (
                    <div key={pay.platform}>
                      <span>{pay.platform}</span>
                      <strong>{money(pay.rate)} per 1K views</strong>
                    </div>
                  ))}
                </div>
              ) : null}
              {active.hashtags.length > 0 && (
                <p className="campaign-hashtags">{active.hashtags.join(" ")}</p>
              )}
              <div className="campaign-platforms">
                {active.platforms.map((platform) => (
                  <span key={platform}>{platform}</span>
                ))}
              </div>
              {active.mine ? (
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
                          if (file) void uploadDrawerLogo(file);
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
                      onChange={(event) => setCreatorId(event.target.value)}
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
                    onClick={() => void assignCampaign(active)}
                    disabled={!creatorId || Boolean(pending)}
                  >
                    <Check size={16} />{" "}
                    {pending === active.key
                      ? "Saving…"
                      : "Use for this streamer"}
                  </button>
                  <div className="campaign-drawer-actions">
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => openEditor(active)}
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn-danger"
                      onClick={() => void removeCampaign(active)}
                      disabled={Boolean(pending)}
                    >
                      <Trash2 size={15} /> Remove
                    </button>
                  </div>
                </>
              ) : (
                <div className="campaign-drawer-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => void importCampaign(active)}
                    disabled={Boolean(pending)}
                  >
                    {pending === active.key ? "Saving…" : "Add to My campaigns"}
                  </button>
                  {active.url && (
                    <a
                      className="btn-primary"
                      href={active.url}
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
      )}

      {editor !== false && (
        <div
          className="campaign-overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !busy) setEditor(false);
          }}
        >
          <section
            className="campaign-editor"
            role="dialog"
            aria-modal="true"
            aria-labelledby="campaign-editor-title"
          >
            <header className="campaign-drawer-head">
              <h2 id="campaign-editor-title">
                {editor ? "Edit campaign" : "New campaign"}
              </h2>
              <button
                type="button"
                className="campaign-dismiss"
                aria-label="Close editor"
                onClick={() => setEditor(false)}
              >
                <X size={18} />
              </button>
            </header>
            <form onSubmit={(event) => void save(event)}>
              <label className="campaign-field">
                <span>Name</span>
                <input
                  className="input"
                  required
                  maxLength={120}
                  value={form.name}
                  onChange={(event) =>
                    setForm({ ...form, name: event.target.value })
                  }
                />
              </label>
              <label className="campaign-field">
                <span>Brand</span>
                <input
                  className="input"
                  maxLength={120}
                  value={form.brand}
                  onChange={(event) =>
                    setForm({ ...form, brand: event.target.value })
                  }
                />
              </label>
              <label className="campaign-field">
                <span>Campaign link</span>
                <input
                  className="input"
                  type="url"
                  maxLength={500}
                  value={form.url}
                  onChange={(event) =>
                    setForm({ ...form, url: event.target.value })
                  }
                  placeholder="https://"
                />
              </label>
              <div className="campaign-number-row">
                <label className="campaign-field">
                  <span>Pay per 1K views ($)</span>
                  <input
                    className="input"
                    type="number"
                    min="0"
                    step="0.01"
                    value={form.rate}
                    onChange={(event) =>
                      setForm({ ...form, rate: event.target.value })
                    }
                  />
                </label>
                <label className="campaign-field">
                  <span>Budget ($)</span>
                  <input
                    className="input"
                    type="number"
                    min="0"
                    step="0.01"
                    value={form.budget}
                    onChange={(event) =>
                      setForm({ ...form, budget: event.target.value })
                    }
                  />
                </label>
              </div>
              <label className="campaign-field">
                <span>Brief</span>
                <textarea
                  className="input"
                  rows={5}
                  maxLength={5000}
                  value={form.brief}
                  onChange={(event) =>
                    setForm({ ...form, brief: event.target.value })
                  }
                />
              </label>
              <label className="campaign-field">
                <span>Hashtags</span>
                <input
                  className="input"
                  value={form.hashtags}
                  onChange={(event) =>
                    setForm({ ...form, hashtags: event.target.value })
                  }
                  placeholder="#yourbrand #campaign"
                />
              </label>
              <div className="campaign-number-row">
                <label className="campaign-field">
                  <span>Colour</span>
                  <select
                    className="input"
                    value={form.color}
                    onChange={(event) =>
                      setForm({ ...form, color: Number(event.target.value) })
                    }
                  >
                    {["Emerald", "Blue", "Amber", "Pink", "Violet", "Lime"].map(
                      (name, index) => (
                        <option value={index} key={name}>
                          {name}
                        </option>
                      ),
                    )}
                  </select>
                </label>
                <label className="campaign-check">
                  <input
                    type="checkbox"
                    checked={form.ready}
                    onChange={(event) =>
                      setForm({ ...form, ready: event.target.checked })
                    }
                  />
                  <span>Ready to use</span>
                </label>
              </div>
              <article
                className={`campaign-preview tone-${form.color}`}
                aria-label="Campaign card preview"
              >
                <span>Preview</span>
                <strong>{form.brand || "Brand name"}</strong>
                <h3>{form.name || "Campaign name"}</h3>
                <p>{form.brief || "Your campaign brief will appear here."}</p>
                <b>
                  {Number(form.rate) > 0
                    ? `${money(Number(form.rate))} per 1K views`
                    : "Pay details"}
                </b>
              </article>
              <label className="campaign-field">
                <span>Logo or cover</span>
                <span className="campaign-file">
                  <Upload size={15} /> {logoFile?.name || "Choose an image"}
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp,image/gif"
                    onChange={(event) =>
                      setLogoFile(event.target.files?.[0] || null)
                    }
                  />
                </span>
                <small>
                  JPG, PNG, WEBP or GIF. Up to the configured size limit.
                </small>
              </label>
              {error && (
                <p className="campaign-form-error" role="alert">
                  {error}
                </p>
              )}
              <div className="campaign-form-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setEditor(false)}
                  disabled={busy}
                >
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busy}>
                  {busy ? "Saving…" : "Save campaign"}
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
    </div>
  );
}

function CampaignCard({
  campaign,
  onOpen,
  onEdit,
  onImport,
  importing,
}: {
  campaign: Campaign;
  onOpen: () => void;
  onEdit: () => void;
  onImport: () => void;
  importing: boolean;
}) {
  const spent =
    campaign.budget > 0
      ? Math.max(0, Math.min(100, (campaign.spent / campaign.budget) * 100))
      : 0;
  return (
    <article className={`campaign-card tone-${campaign.color || 0}`}>
      <button
        type="button"
        className="campaign-card-open"
        onClick={onOpen}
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
        {campaign.mine ? (
          <>
            <button type="button" className="btn-secondary" onClick={onEdit}>
              {campaign.ready ? "Edit" : "Set it up"}
            </button>
            <button type="button" className="btn-secondary" onClick={onOpen}>
              Details
            </button>
          </>
        ) : (
          <>
            <button type="button" className="btn-secondary" onClick={onOpen}>
              Details
            </button>
            {campaign.url && (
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
              onClick={onImport}
              disabled={importing}
            >
              {importing ? "Saving…" : "Save"}
            </button>
          </>
        )}
      </div>
    </article>
  );
}
