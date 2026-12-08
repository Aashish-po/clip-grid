import React, { useEffect, useMemo, useState } from "react";
import { estimateRowCostUsd, formatUsd } from "../lib/ai-pricing";

export type UsageTaskFilter = "all" | "scoring" | "captions" | "chat";

export interface ModelUsageSummary {
  provider: string;
  model_id: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  avg_latency_ms: number;
}

interface UsageApiResponse {
  task?: string;
  usage: ModelUsageSummary[];
}

export interface AIUsageSummaryCardProps {
  refreshKey?: number;
}

const TASK_FILTER_OPTIONS: Array<{ value: UsageTaskFilter; label: string }> = [
  { value: "all", label: "All Tasks" },
  { value: "scoring", label: "Scoring" },
  { value: "captions", label: "Captions" },
  { value: "chat", label: "Chat" },
];

function formatCompactNumber(num: number): string {
  const safeNum = Number.isFinite(num) ? num : 0;
  return new Intl.NumberFormat("en-US", {
    notation: safeNum >= 100_000 ? "compact" : "standard",
    maximumFractionDigits: 1,
  }).format(safeNum);
}

function formatLatency(ms: number): { label: string; badgeClass: string } {
  const safeMs = Number.isFinite(ms) && ms >= 0 ? ms : 0;
  const formatted =
    safeMs >= 1000
      ? `${(safeMs / 1000).toFixed(2)}s`
      : `${Math.round(safeMs)}ms`;

  if (safeMs < 1500) {
    return {
      label: formatted,
      badgeClass: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    };
  }
  if (safeMs < 4000) {
    return {
      label: formatted,
      badgeClass: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    };
  }
  return {
    label: formatted,
    badgeClass: "border-red-500/30 bg-red-500/10 text-red-300",
  };
}

export const AIUsageSummaryCard: React.FC<AIUsageSummaryCardProps> = ({
  refreshKey = 0,
}) => {
  const [selectedTask, setSelectedTask] = useState<UsageTaskFilter>("all");
  const [manualRefreshCount, setManualRefreshCount] = useState<number>(0);
  const [prevRefreshKey, setPrevRefreshKey] = useState<number>(refreshKey);
  const [rows, setRows] = useState<ModelUsageSummary[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  if (refreshKey !== prevRefreshKey) {
    setPrevRefreshKey(refreshKey);
    setLoading(true);
    setError(null);
  }

  const handleSelectTask = (task: UsageTaskFilter) => {
    if (task === selectedTask) return;
    setSelectedTask(task);
    setLoading(true);
    setError(null);
  };

  const handleManualRefresh = () => {
    setLoading(true);
    setError(null);
    setManualRefreshCount((c) => c + 1);
  };

  useEffect(() => {
    const controller = new AbortController();

    const query =
      selectedTask === "all" ? "" : `?task=${encodeURIComponent(selectedTask)}`;

    fetch(`/api/ai/usage${query}`, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(
            `Failed to load usage telemetry (HTTP ${res.status})`,
          );
        }
        return (await res.json()) as UsageApiResponse;
      })
      .then((data) => {
        const sorted = [...(data.usage ?? [])].sort(
          (a, b) =>
            b.input_tokens +
            b.output_tokens -
            (a.input_tokens + a.output_tokens),
        );
        setRows(sorted);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (err instanceof Error && err.name === "AbortError") return;
        setError(
          err instanceof Error
            ? err.message
            : "Unable to load AI usage metrics",
        );
        setLoading(false);
      });

    return () => controller.abort();
  }, [selectedTask, refreshKey, manualRefreshCount]);

  const totals = useMemo(() => {
    let requests = 0;
    let inputTokens = 0;
    let outputTokens = 0;
    let cachedTokens = 0;
    let weightedLatencySum = 0;
    let estimatedCostUsd = 0;
    let hasUnpricedModels = false;

    for (const r of rows) {
      const reqCount = Number.isFinite(r.requests) ? r.requests : 0;
      const inTok = Number.isFinite(r.input_tokens) ? r.input_tokens : 0;
      const outTok = Number.isFinite(r.output_tokens) ? r.output_tokens : 0;
      const cacheTok = Number.isFinite(r.cached_tokens) ? r.cached_tokens : 0;
      const avgLat = Number.isFinite(r.avg_latency_ms) ? r.avg_latency_ms : 0;

      requests += reqCount;
      inputTokens += inTok;
      outputTokens += outTok;
      cachedTokens += cacheTok;
      weightedLatencySum += avgLat * reqCount;

      const rowCost = estimateRowCostUsd({
        provider: r.provider,
        modelId: r.model_id,
        inputTokens: inTok,
        outputTokens: outTok,
        cachedTokens: cacheTok,
      });

      if (rowCost === null) {
        hasUnpricedModels = true;
      } else {
        estimatedCostUsd += rowCost;
      }
    }

    const totalTokens = inputTokens + outputTokens;
    const weightedAvgLatency = requests > 0 ? weightedLatencySum / requests : 0;
    const cacheHitPct =
      inputTokens > 0 ? Math.round((cachedTokens / inputTokens) * 100) : 0;

    return {
      requests,
      inputTokens,
      outputTokens,
      cachedTokens,
      totalTokens,
      weightedAvgLatency,
      cacheHitPct,
      estimatedCostUsd,
      hasUnpricedModels,
    };
  }, [rows]);

  return (
    <section className="space-y-4 rounded-xl border border-zinc-800 bg-zinc-900/60 p-5">
      {/* Header & Controls */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-zinc-100">
              AI Usage &amp; Latency Telemetry
            </h3>
            <span className="rounded bg-zinc-800 px-2 py-0.5 text-[11px] font-medium text-zinc-400">
              Last 30 days
            </span>
          </div>
          <p className="mt-1 text-xs text-zinc-400">
            Per-model token volume and upstream response latency. Prompt
            contents and API keys are never recorded.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Task Filter Segmented Control */}
          <div
            role="group"
            aria-label="Filter AI usage by task"
            className="inline-flex rounded-lg border border-zinc-800 bg-zinc-950/90 p-0.5"
          >
            {TASK_FILTER_OPTIONS.map((option) => {
              const active = selectedTask === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={active}
                  onClick={() => handleSelectTask(option.value)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                    active
                      ? "bg-indigo-600 text-white shadow-sm"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  {option.label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={handleManualRefresh}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 py-1.5 text-xs font-medium text-zinc-200 transition hover:border-zinc-600 hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span className={loading ? "animate-spin" : ""}>↻</span>
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      {/* Error State */}
      {error && (
        <div
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-300"
        >
          {error}
        </div>
      )}

      {/* Aggregate KPI Strip */}
      {!error && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          <div className="rounded-lg border border-zinc-800/90 bg-zinc-950/60 p-3">
            <div className="text-[11px] font-medium text-zinc-400">
              Total Tokens
            </div>
            <div className="mt-1 text-base font-semibold text-zinc-100">
              {loading ? "—" : formatCompactNumber(totals.totalTokens)}
            </div>
            <div className="mt-0.5 text-[11px] text-zinc-500">
              {formatCompactNumber(totals.inputTokens)} in /{" "}
              {formatCompactNumber(totals.outputTokens)} out
            </div>
          </div>

          <div className="rounded-lg border border-zinc-800/90 bg-zinc-950/60 p-3">
            <div className="text-[11px] font-medium text-zinc-400">
              Prompt Cache
            </div>
            <div className="mt-1 text-base font-semibold text-indigo-300">
              {loading ? "—" : `${totals.cacheHitPct}%`}
            </div>
            <div className="mt-0.5 text-[11px] text-zinc-500">
              {formatCompactNumber(totals.cachedTokens)} cached tokens
            </div>
          </div>

          <div className="rounded-lg border border-zinc-800/90 bg-zinc-950/60 p-3">
            <div className="text-[11px] font-medium text-zinc-400">
              Total Requests
            </div>
            <div className="mt-1 text-base font-semibold text-zinc-100">
              {loading ? "—" : formatCompactNumber(totals.requests)}
            </div>
            <div className="mt-0.5 text-[11px] text-zinc-500">
              Across {rows.length} {rows.length === 1 ? "model" : "models"}
            </div>
          </div>

          <div className="rounded-lg border border-zinc-800/90 bg-zinc-950/60 p-3">
            <div className="text-[11px] font-medium text-zinc-400">
              Weighted Latency
            </div>
            <div className="mt-1 text-base font-semibold text-zinc-100">
              {loading || totals.requests === 0
                ? "—"
                : formatLatency(totals.weightedAvgLatency).label}
            </div>
            <div className="mt-0.5 text-[11px] text-zinc-500">
              End-to-end provider
            </div>
          </div>

          <div className="rounded-lg border border-zinc-800/90 bg-zinc-950/60 p-3">
            <div className="text-[11px] font-medium text-zinc-400">
              Est. Spend
            </div>
            <div className="mt-1 text-base font-semibold text-emerald-300">
              {loading ? "—" : formatUsd(totals.estimatedCostUsd)}
            </div>
            <div className="mt-0.5 text-[11px] text-zinc-500">
              {totals.hasUnpricedModels
                ? "Excludes custom models"
                : "List-rate estimate"}
            </div>
          </div>
        </div>
      )}

      {/* Per-Model Breakdown Table */}
      {!loading && !error && rows.length === 0 ? (
        <div className="rounded-lg border border-zinc-800 bg-zinc-950/40 px-4 py-6 text-center text-xs text-zinc-400">
          {selectedTask === "all"
            ? "No AI calls recorded in the last 30 days. Run a clip scoring job or model test to populate usage metrics."
            : `No AI calls recorded for "${selectedTask}" in the last 30 days.`}
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-zinc-800">
          <table className="min-w-full divide-y divide-zinc-800 text-left text-xs">
            <thead className="bg-zinc-950/80 text-[11px] font-medium uppercase tracking-wider text-zinc-400">
              <tr>
                <th scope="col" className="px-3.5 py-2.5">
                  Model
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Requests
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Input
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Output
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Cached
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Avg Latency
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Est. Cost
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70 bg-zinc-950/30">
              {loading
                ? Array.from({ length: 2 }).map((_, idx) => (
                    <tr key={idx} className="animate-pulse">
                      <td className="px-3.5 py-3">
                        <div className="h-3.5 w-36 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-3.5 w-10 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-3.5 w-14 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-3.5 w-14 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-3.5 w-12 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-4 w-16 rounded bg-zinc-800" />
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="ml-auto h-3.5 w-12 rounded bg-zinc-800" />
                      </td>
                    </tr>
                  ))
                : rows.map((row, idx) => {
                    const latency = formatLatency(row.avg_latency_ms);
                    const rowCost = estimateRowCostUsd({
                      provider: row.provider,
                      modelId: row.model_id,
                      inputTokens: row.input_tokens,
                      outputTokens: row.output_tokens,
                      cachedTokens: row.cached_tokens,
                    });
                    return (
                      <tr
                        key={`${row.provider}:${row.model_id}:${idx}`}
                        className="transition hover:bg-zinc-900/60"
                      >
                        <td className="px-3.5 py-2.5">
                          <div className="flex items-center gap-2">
                            <span className="rounded border border-zinc-700 bg-zinc-800 px-1.5 py-0.5 text-[10px] font-medium uppercase text-zinc-300">
                              {row.provider}
                            </span>
                            <span className="font-mono text-zinc-100">
                              {row.model_id}
                            </span>
                          </div>
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-zinc-300">
                          {formatCompactNumber(row.requests)}
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-zinc-300">
                          {formatCompactNumber(row.input_tokens)}
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-zinc-300">
                          {formatCompactNumber(row.output_tokens)}
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-indigo-300">
                          {row.cached_tokens > 0
                            ? formatCompactNumber(row.cached_tokens)
                            : "—"}
                        </td>
                        <td className="px-3.5 py-2.5 text-right">
                          <span
                            className={`inline-block rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium ${latency.badgeClass}`}
                          >
                            {latency.label}
                          </span>
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-zinc-200">
                          {formatUsd(rowCost)}
                        </td>
                      </tr>
                    );
                  })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
