/* Manage campaigns, participation, clip submissions, and earnings.

Keeps catalogue polling isolated from active drawer edits, uploads, and lazy earnings views.
*/

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { Plus, Search, Upload, X } from "lucide-react";
import { PageHeader } from "../components/ui";
import PostClipsDialog from "../components/PostClipsDialog";
import CampaignCard from "../components/campaigns/CampaignCard";
import CampaignDrawer from "../components/campaigns/CampaignDrawer";
import EarningsView from "../components/campaigns/EarningsView";
import {
  applyCampaign,
  attachJobClipSubmission,
  deleteCampaign,
  deleteCampaignSubmission,
  getCampaign,
  getCampaignEarnings,
  getCampaigns,
  getCreatorProfiles,
  getServerLimits,
  joinCampaign,
  leaveCampaign,
  money,
  saveCampaign,
  sourceLabel,
  updateCampaignSubmission,
  uploadCampaignLogo,
  uploadCampaignSubmission,
  type Campaign,
  type CampaignDetail,
  type CampaignList,
  type CampaignSubmission,
  type CampaignTab,
  type CreatorProfile,
  type EarningsFilters,
  type EarningsSummary,
  type MembershipStatus,
} from "../api/campaigns";
import type { ClipItem } from "../lib/clips";
import { usePoll } from "../lib/api";
import "../styles/discover.css";
import "../styles/campaigns.css";

export type {
  Campaign,
  CampaignDetail,
  CampaignSubmission,
  CampaignTab,
  EarningsSummary,
  MembershipStatus,
};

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

const VALID_TABS: readonly CampaignTab[] = [
  "find",
  "mine",
  "joined",
  "earnings",
];

const SORTS = [
  ["popular", "Popular"],
  ["pay", "Pay"],
  ["left", "Money left"],
  ["newest", "Newest"],
] as const;

const EMPTY_CAMPAIGNS: Campaign[] = [];

function parseTab(raw: string | null): CampaignTab {
  if (raw && VALID_TABS.includes(raw as CampaignTab)) {
    return raw as CampaignTab;
  }
  return "find";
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

function deriveMembershipStatus(
  submissions: CampaignSubmission[],
): MembershipStatus {
  if (submissions.length === 0) return "joined";
  if (submissions.some((s) => s.earnings_status === "paid")) return "paid";
  if (
    submissions.some(
      (s) => s.status === "verified" || s.earnings_status === "payable",
    )
  ) {
    return "approved";
  }
  return "submitted";
}

export default function Campaigns() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = parseTab(searchParams.get("tab"));

  const [query, setQuery] = useState("");
  const [sourceFilter, setSourceFilter] = useState<string>("all");
  const [sort, setSort] = useState<(typeof SORTS)[number][0]>("popular");

  const [campaignOverrides, setCampaignOverrides] = useState<{
    source: CampaignList | null;
    rows: Campaign[];
  } | null>(null);
  const [joinedOverrides, setJoinedOverrides] = useState<
    Record<string, MembershipStatus>
  >({});

  const [activeDetail, setActiveDetail] = useState<CampaignDetail | null>(null);
  const [focusUpload, setFocusUpload] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<Record<string, number>>(
    {},
  );
  const [clipPickerActive, setClipPickerActive] = useState(false);
  const [publishTarget, setPublishTarget] = useState<ClipItem | null>(null);

  const [editor, setEditor] = useState<Campaign | null | false>(false);
  const [form, setForm] = useState<CampaignForm>(EMPTY_FORM);
  const [logoFile, setLogoFile] = useState<File | null>(null);
  const [drawerLogoBusy, setDrawerLogoBusy] = useState(false);

  const [creators, setCreators] = useState<CreatorProfile[]>([]);
  const [creatorId, setCreatorId] = useState("");
  const [maxClipMb, setMaxClipMb] = useState(100);

  const [earnings, setEarnings] = useState<EarningsSummary | null>(null);
  const [earningsLoading, setEarningsLoading] = useState(false);
  const [earningsFilters, setEarningsFilters] = useState<EarningsFilters>({});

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

  const prevDataRef = useRef<CampaignList | null>(null);
  useEffect(() => {
    if (data && data !== prevDataRef.current) {
      prevDataRef.current = data;
      // Clear optimistic join states once a fresh catalogue poll lands.
      setJoinedOverrides({});
    }
  }, [data]);

  const rows =
    campaignOverrides?.source === data
      ? campaignOverrides.rows
      : (data?.campaigns ?? EMPTY_CAMPAIGNS);

  const setTab = useCallback(
    (next: CampaignTab) => {
      setSearchParams(
        (current) => {
          const params = new URLSearchParams(current);
          if (next === "find") params.delete("tab");
          else params.set("tab", next);
          return params;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  useEffect(() => {
    const controller = new AbortController();
    void getServerLimits(controller.signal)
      .then((limits) => {
        if (!controller.signal.aborted && typeof limits?.max_clip_mb === "number") {
          setMaxClipMb(limits.max_clip_mb);
        }
      })
      .catch(() => {
        // Non-fatal: keep default 100 MB cap hint.
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (tab !== "earnings") return;
    const controller = new AbortController();
    let active = true;
    const loadEarnings = async () => {
      setEarningsLoading(true);
      setError("");
      try {
        const summary = await getCampaignEarnings(
          earningsFilters,
          controller.signal,
        );
        if (active && !controller.signal.aborted) setEarnings(summary);
      } catch (reason: unknown) {
        if (active && !controller.signal.aborted) {
          setError(
            reason instanceof Error
              ? reason.message
              : "Couldn't load your earnings.",
          );
        }
      } finally {
        if (active && !controller.signal.aborted) setEarningsLoading(false);
      }
    };
    const timer = window.setTimeout(() => void loadEarnings(), 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [tab, earningsFilters]);

  // Guardrail: never let Escape skip past higher-priority modals.
  // Priority: Editor Modal -> Clip Picker / Upload Confirm (or OAuth Dialog) -> Campaign Drawer.
  useEffect(() => {
    if (!activeDetail && editor === false && !publishTarget) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (editor !== false) {
        if (!busy) setEditor(false);
      } else if (publishTarget) {
        setPublishTarget(null);
      } else if (clipPickerActive) {
        setClipPickerActive(false);
      } else {
        setActiveDetail(null);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [activeDetail, busy, clipPickerActive, editor, publishTarget]);

  const availableSources = useMemo(() => {
    const seen = new Set<string>(["contentrewards", "own"]);
    for (const row of rows) {
      if (row.source) seen.add(row.source);
    }
    return ["all", ...Array.from(seen)];
  }, [rows]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const visible = rows.filter((campaign) => {
      const effectiveMembership =
        joinedOverrides[campaign.key] ?? campaign.membership?.status;
      if (tab === "mine" && !campaign.mine) return false;
      if (tab === "joined" && !effectiveMembership) return false;
      if (sourceFilter !== "all" && campaign.source !== sourceFilter) {
        return false;
      }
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
  }, [joinedOverrides, query, rows, sort, sourceFilter, tab]);

  const hasActiveUploads = Object.keys(uploadProgress).length > 0;

  const refresh = () => {
    setCampaignOverrides(null);
    reload();
  };

  const loadCreators = async () => {
    try {
      const list = await getCreatorProfiles();
      setCreators(list);
      if (list.length) setCreatorId((current) => current || list[0].id);
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't load your creators.",
      );
    }
  };

  const openCampaign = async (
    campaign: Campaign,
    options?: { focusUpload?: boolean },
  ) => {
    setActiveDetail((current) =>
      current?.key === campaign.key && hasActiveUploads
        ? current
        : {
            ...campaign,
            membership:
              current?.key === campaign.key ? current.membership : undefined,
          },
    );
    setFocusUpload(Boolean(options?.focusUpload));
    setError("");
    setNotice("");
    setCreatorId("");
    if (campaign.mine) {
      void loadCreators();
    }
    if (hasActiveUploads && activeDetail?.key === campaign.key) return;
    try {
      const detail = await getCampaign(campaign.key);
      // Ignore stale detail overwrites while an upload is actively in flight for this drawer.
      setActiveDetail((current) => {
        if (current && current.key !== campaign.key) return current;
        if (Object.keys(uploadProgress).length > 0 && current) return current;
        return detail;
      });
      if (detail.mine && !campaign.mine) {
        void loadCreators();
      }
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't load the campaign details.",
      );
      setNotice("");
    }
  };

  const openCampaignByKey = async (campaignKey: string) => {
    const found = rows.find((row) => row.key === campaignKey);
    if (found) {
      await openCampaign(found);
      return;
    }
    try {
      const detail = await getCampaign(campaignKey);
      setActiveDetail(detail);
      if (detail.mine) void loadCreators();
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't load the campaign details.",
      );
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
      setActiveDetail((current) =>
        current?.key === saved.key
          ? { ...current, ...saved, membership: current.membership }
          : current,
      );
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

  const handleJoin = async (campaign: Campaign) => {
    setPending(campaign.key);
    setError("");
    setNotice("");
    // Optimistically reflect Joined state immediately while request runs.
    setJoinedOverrides((prev) => ({ ...prev, [campaign.key]: "joined" }));
    try {
      const result = await joinCampaign(campaign.key, {
        auto_import: !campaign.mine,
      });
      const updatedKey = result.campaign_key;
      const mergedCampaign: CampaignDetail = result.campaign ?? {
        ...campaign,
        key: updatedKey,
        id: campaign.mine ? campaign.id : updatedKey,
        mine: true,
        source: "own",
        membership: result.membership,
      };

      setJoinedOverrides((prev) => {
        const next = { ...prev };
        delete next[campaign.key];
        next[updatedKey] = result.membership.status;
        return next;
      });
      setCampaignOverrides({
        source: data,
        rows: [
          {
            ...mergedCampaign,
            membership: {
              status: result.membership.status,
              joined_at: result.membership.joined_at,
              submission_count: result.membership.submissions.length,
            },
          },
          ...rows.filter(
            (row) => row.key !== campaign.key && row.key !== updatedKey,
          ),
        ],
      });
      setActiveDetail((current) =>
        current &&
        (current.key === campaign.key || current.key === updatedKey)
          ? mergedCampaign
          : current,
      );
      setNotice(
        campaign.mine
          ? "You joined this campaign."
          : "Campaign saved and joined.",
      );
    } catch (reason) {
      setJoinedOverrides((prev) => {
        const next = { ...prev };
        delete next[campaign.key];
        return next;
      });
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't join that campaign.",
      );
    } finally {
      setPending("");
    }
  };

  const handleLeave = async (detail: CampaignDetail) => {
    setPending(detail.key);
    setError("");
    setNotice("");
    try {
      await leaveCampaign(detail.key);
      setJoinedOverrides((prev) => {
        const next = { ...prev };
        delete next[detail.key];
        return next;
      });
      setCampaignOverrides({
        source: data,
        rows: rows.map((row) =>
          row.key === detail.key ? { ...row, membership: undefined } : row,
        ),
      });
      setActiveDetail({ ...detail, membership: undefined });
      setNotice("You left this campaign.");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't leave this campaign.",
      );
    } finally {
      setPending("");
    }
  };

  const mutateDetailSubmissions = (
    campaignKey: string,
    updater: (existing: CampaignSubmission[]) => CampaignSubmission[],
  ) => {
    setActiveDetail((current) => {
      if (!current || current.key !== campaignKey || !current.membership) {
        return current;
      }
      const nextSubs = updater(current.membership.submissions);
      const nextStatus = deriveMembershipStatus(nextSubs);
      setJoinedOverrides((prev) => ({ ...prev, [campaignKey]: nextStatus }));
      return {
        ...current,
        membership: {
          ...current.membership,
          status: nextStatus,
          submissions: nextSubs,
        },
      };
    });
  };

  const handleUploadClip = async (file: File, tempId: string) => {
    if (!activeDetail) return;
    const key = activeDetail.key;
    setError("");
    setNotice("");
    setUploadProgress((prev) => ({ ...prev, [tempId]: 0 }));
    try {
      const created = await uploadCampaignSubmission(
        key,
        file,
        {},
        (percent) => {
          setUploadProgress((prev) => ({ ...prev, [tempId]: percent }));
        },
      );
      mutateDetailSubmissions(key, (list) => [created, ...list]);
      setNotice("Clip uploaded to this campaign.");
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "Couldn't upload that clip.",
      );
    } finally {
      setUploadProgress((prev) => {
        const next = { ...prev };
        delete next[tempId];
        return next;
      });
    }
  };

  const handleAttachJobClip = async (jobId: string, clipId: string) => {
    if (!activeDetail) return;
    const key = activeDetail.key;
    setError("");
    setNotice("");
    try {
      const created = await attachJobClipSubmission(key, {
        job_id: jobId,
        clip_id: clipId,
      });
      mutateDetailSubmissions(key, (list) => [
        created,
        ...list.filter((item) => item.id !== created.id),
      ]);
      setNotice("Rendered clip attached.");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't attach that clip.",
      );
    }
  };

  const handleUpdateSubmission = async (
    subId: string,
    patch: { platform?: string; post_url?: string; views?: number },
  ) => {
    if (!activeDetail) return;
    const key = activeDetail.key;
    setError("");
    setNotice("");
    try {
      const updated = await updateCampaignSubmission(key, subId, patch);
      mutateDetailSubmissions(key, (list) =>
        list.map((item) => (item.id === updated.id ? updated : item)),
      );
      setNotice("Submission updated.");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't update that submission.",
      );
    }
  };

  const handleDeleteSubmission = async (subId: string) => {
    if (!activeDetail) return;
    const key = activeDetail.key;
    setError("");
    setNotice("");
    try {
      await deleteCampaignSubmission(key, subId);
      mutateDetailSubmissions(key, (list) =>
        list.filter((item) => item.id !== subId),
      );
      setNotice("Submission removed.");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't remove that submission.",
      );
    }
  };

  const handlePublishOAuth = (submission: CampaignSubmission) => {
    if (!submission.job_id || !submission.clip_id) return;
    setPublishTarget({
      jobId: submission.job_id,
      clipId: submission.clip_id,
      clipVersion: 0,
      clip: {
        id: submission.clip_id,
        start: 0,
        end: submission.duration || 0,
        file: submission.video_url || undefined,
      },
      creator: null,
      title: activeDetail?.title || "Campaign clip",
      score: 0,
      duration: submission.duration || 0,
      start: 0,
      end: submission.duration || 0,
    });
  };

  const removeCampaign = async (campaign: Campaign) => {
    if (!window.confirm(`Remove "${campaign.title}" from your campaigns?`)) {
      return;
    }
    setPending(campaign.key);
    setError("");
    setNotice("");
    try {
      await deleteCampaign(campaign.key);
      setCampaignOverrides({
        source: data,
        rows: rows.filter((row) => row.key !== campaign.key),
      });
      setActiveDetail(null);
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
    if (!activeDetail?.mine) return;
    setDrawerLogoBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await uploadCampaignLogo(activeDetail.key, file);
      setActiveDetail((current) =>
        current?.key === saved.key
          ? { ...current, ...saved, membership: current.membership }
          : current,
      );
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
        subtitle="Find brand briefs, join campaigns, submit clips, and track estimated earnings."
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
        <button
          type="button"
          role="tab"
          aria-selected={tab === "joined"}
          onClick={() => setTab("joined")}
        >
          Joined
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "earnings"}
          onClick={() => setTab("earnings")}
        >
          Earnings
        </button>
      </div>

      {tab !== "earnings" && (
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
          <div className="campaign-toolbar-selects">
            <label className="campaign-sort">
              <span>Source</span>
              <select
                className="input"
                value={sourceFilter}
                onChange={(event) => setSourceFilter(event.target.value)}
              >
                {availableSources.map((src) => (
                  <option value={src} key={src}>
                    {src === "all" ? "All sources" : sourceLabel(src)}
                  </option>
                ))}
              </select>
            </label>
            <label className="campaign-sort">
              <span>Sort by</span>
              <select
                className="input"
                value={sort}
                onChange={(event) =>
                  setSort(event.target.value as typeof sort)
                }
              >
                {SORTS.map(([value, label]) => (
                  <option value={value} key={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </div>
      )}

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

      {tab === "earnings" ? (
        <EarningsView
          earnings={earnings}
          loading={earningsLoading}
          campaigns={rows}
          filters={earningsFilters}
          onFiltersChange={setEarningsFilters}
          onOpenCampaign={(key) => void openCampaignByKey(key)}
        />
      ) : !data && loading ? (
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
              membershipStatus={
                joinedOverrides[campaign.key] ?? campaign.membership?.status
              }
              submissionCount={campaign.membership?.submission_count ?? 0}
              joining={pending === campaign.key}
              onOpen={(options) => void openCampaign(campaign, options)}
              onEdit={() => openEditor(campaign)}
              onJoin={() => void handleJoin(campaign)}
            />
          ))}
        </div>
      ) : (
        <div className="campaign-empty">
          <h2>
            {tab === "mine"
              ? "No campaigns saved yet"
              : tab === "joined"
                ? "No joined campaigns yet"
                : "No campaigns found"}
          </h2>
          <p>
            {tab === "mine"
              ? "Create your own campaign or save one from Find."
              : tab === "joined"
                ? "Join a campaign from Find or My campaigns to start submitting clips."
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

      {activeDetail && (
        <CampaignDrawer
          detail={activeDetail}
          creators={creators}
          creatorId={creatorId}
          maxClipMb={maxClipMb}
          uploadProgress={uploadProgress}
          focusUpload={focusUpload}
          drawerLogoBusy={drawerLogoBusy}
          pending={pending}
          onCreatorChange={setCreatorId}
          onAssignCreator={() => void assignCampaign(activeDetail)}
          onUploadLogo={(file) => void uploadDrawerLogo(file)}
          onEdit={() => openEditor(activeDetail)}
          onRemove={() => void removeCampaign(activeDetail)}
          onJoin={() => void handleJoin(activeDetail)}
          onLeave={() => void handleLeave(activeDetail)}
          onUploadClip={handleUploadClip}
          onAttachJobClip={handleAttachJobClip}
          onUpdateSubmission={handleUpdateSubmission}
          onDeleteSubmission={handleDeleteSubmission}
          onPublishOAuth={handlePublishOAuth}
          onSubModalChange={setClipPickerActive}
          onClose={() => {
            setActiveDetail(null);
            setFocusUpload(false);
          }}
        />
      )}

      {publishTarget && (
        <PostClipsDialog
          clips={[publishTarget]}
          onCancel={() => setPublishTarget(null)}
          onComplete={(_keys, summary, failures) => {
            setPublishTarget(null);
            if (failures.length) setError(failures.join(" "));
            else setNotice(summary);
          }}
        />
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
