/* Manage account preferences and integrations.

The settings panels cover publishing connections, AI usage and costs, and
desktop updates.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, MouseEvent } from "react";
import {
  Check,
  ChevronDown,
  Copy,
  ExternalLink,
  RefreshCw,
  Settings as SettingsIcon,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import ApiKeysCard from "../components/ApiKeysCard";
import { PageHeader } from "../components/ui";
import { z } from "zod";
import "../styles/settings.css";

const AIProviderIdSchema = z.enum([
  "openai",
  "anthropic",
  "google",
  "custom",
  "ollama",
  "lmstudio",
]);

const AIProtocolSchema = z.enum([
  "openai-chat-completions",
  "openai-responses",
  "anthropic-messages",
]);

/**
 * Explicit per-task model routing. Prevents fragile "first-in-list" defaults
 * where heavy reasoning workloads accidentally run on small/fast models.
 */
const TaskModelRoutingSchema = z.object({
  scoring: z.string().min(1, "Scoring model ID is required").max(128),
  captions: z.string().min(1, "Captions model ID is required").max(128),
  chat: z.string().min(1, "Chat model ID is required").max(128).optional(),
});

/**
 * Partial per-task fallback model map. Users can configure backups for only
 * critical tasks (e.g. scoring) while leaving others unset.
 */
const TaskFallbackModelsSchema = z.object({
  scoring: z
    .string()
    .min(1, "Fallback model ID is required")
    .max(128)
    .optional(),
  captions: z
    .string()
    .min(1, "Fallback model ID is required")
    .max(128)
    .optional(),
  chat: z.string().min(1, "Fallback model ID is required").max(128).optional(),
});

/**
 * Header allowlist for custom endpoints — prevents arbitrary header injection.
 */
const AllowedHeaderKeySchema = z.enum([
  "Authorization",
  "x-api-key",
  "anthropic-version",
  "HTTP-Referer",
  "X-Title",
]);

const CustomHeadersSchema = z
  .record(AllowedHeaderKeySchema, z.string().max(512))
  .optional();

function applyRoutingRefinements(
  data: {
    availableModels?: string[];
    taskRouting?: { scoring?: string; captions?: string; chat?: string };
    fallbackModels?: { scoring?: string; captions?: string; chat?: string };
  },
  ctx: z.RefinementCtx,
) {
  const tasks = ["scoring", "captions", "chat"] as const;

  for (const task of tasks) {
    const primary = data.taskRouting?.[task];
    const backup = data.fallbackModels?.[task];

    if (primary && backup && primary === backup) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["fallbackModels", task],
        message: `Backup model for ${task} must differ from the primary model`,
      });
    }

    if (
      data.availableModels &&
      backup &&
      !data.availableModels.includes(backup)
    ) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["fallbackModels", task],
        message: `Backup model "${backup}" must be in the configured model list`,
      });
    }
  }
}

/**
 * PATCH schema: Empty or omitted `apiKey` preserves the existing encrypted key.
 * Clients can update base_url or models without overwriting saved credentials.
 */
const AIProviderPatchSchema = z
  .object({
    provider: AIProviderIdSchema.optional(),
    protocol: AIProtocolSchema.optional(),
    baseUrl: z.string().url().optional(),
    apiKey: z
      .string()
      .trim()
      .transform((val) => (val === "" ? undefined : val))
      .optional(),
    availableModels: z
      .array(z.string().min(1).max(128))
      .min(1, "At least one model must be configured")
      .max(100)
      .optional(),
    taskRouting: TaskModelRoutingSchema.partial().optional(),
    fallbackModels: TaskFallbackModelsSchema.optional(),
    customHeaders: CustomHeadersSchema,
  })
  .superRefine(applyRoutingRefinements);

type AITaskKey = "scoring" | "captions" | "chat";

interface TaskRoutingMap {
  scoring?: string;
  captions?: string;
  chat?: string;
}

interface TaskMetadata {
  key: AITaskKey;
  label: string;
  description: string;
  required: boolean;
}

const TASK_DEFINITIONS: TaskMetadata[] = [
  {
    key: "scoring",
    label: "Clip Scoring & Hook Detection",
    description:
      "Evaluates transcript segments for viral potential and retention hooks.",
    required: true,
  },
  {
    key: "captions",
    label: "Caption & Title Generation",
    description:
      "Generates 9:16 hook overlays, descriptions, and platform metadata.",
    required: true,
  },
  {
    key: "chat",
    label: "Interactive Assistant & Refinements",
    description: "Handles ad-hoc prompt edits and clip script rewrites.",
    required: false,
  },
];

interface TaskModelRoutingSectionProps {
  availableModels: string[];
  taskRouting: TaskRoutingMap;
  fallbackModels: TaskRoutingMap;
  onChangeTaskRouting: (next: TaskRoutingMap) => void;
  onChangeFallbackModels: (next: TaskRoutingMap) => void;
  disabled?: boolean;
}

const TaskModelRoutingSection: React.FC<TaskModelRoutingSectionProps> = ({
  availableModels,
  taskRouting,
  fallbackModels,
  onChangeTaskRouting,
  onChangeFallbackModels,
  disabled = false,
}) => {
  // Run live Zod validation to extract field-level errors (e.g. "fallbackModels.scoring")
  const fieldErrors = useMemo(() => {
    const result = AIProviderPatchSchema.safeParse({
      availableModels: availableModels.length > 0 ? availableModels : undefined,
      taskRouting,
      fallbackModels,
    });

    const errors: Record<string, string> = {};
    if (!result.success) {
      for (const issue of result.error.issues) {
        const pathKey = issue.path.join(".");
        if (pathKey && !errors[pathKey]) {
          errors[pathKey] = issue.message;
        }
      }
    }
    return errors;
  }, [availableModels, taskRouting, fallbackModels]);

  const handlePrimaryChange = (task: AITaskKey, newPrimary: string) => {
    const normalized = newPrimary || undefined;
    const nextPrimary: TaskRoutingMap = {
      ...taskRouting,
      [task]: normalized,
    };
    onChangeTaskRouting(nextPrimary);

    // If the user selects a primary model that matches the current backup, clear the backup
    if (normalized && fallbackModels[task] === normalized) {
      onChangeFallbackModels({
        ...fallbackModels,
        [task]: undefined,
      });
    }
  };

  const handleFallbackChange = (task: AITaskKey, newFallback: string) => {
    onChangeFallbackModels({
      ...fallbackModels,
      [task]: newFallback || undefined,
    });
  };

  const hasModels = availableModels.length > 0;

  return (
    <section className="space-y-4 rounded-xl border border-zinc-800 bg-zinc-900/60 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-[1_1_20rem]">
          <h3 className="text-sm font-semibold text-zinc-100">
            Per-Task Model Routing &amp; Failover
          </h3>
          <p className="mt-1 text-xs text-zinc-400">
            Bind explicit models to each pipeline stage. If a primary model hits
            rate limits (429) or upstream errors (5xx), requests automatically
            fail over to its backup.
          </p>
        </div>
        <span className="shrink-0 rounded-md border border-zinc-700 bg-zinc-800/80 px-2 py-1 text-[11px] font-medium text-zinc-300">
          Circuit Breaker Active
        </span>
      </div>

      {!hasModels ? (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-300">
          Add or discover at least one model above before assigning per-task
          routes.
        </div>
      ) : (
        <div className="divide-y divide-zinc-800/80">
          {TASK_DEFINITIONS.map((task) => {
            const primaryVal = taskRouting[task.key] ?? "";
            const fallbackVal = fallbackModels[task.key] ?? "";

            const primaryError = fieldErrors[`taskRouting.${task.key}`];
            const fallbackError = fieldErrors[`fallbackModels.${task.key}`];

            // Exclude the currently selected primary model from backup dropdown options
            const backupOptions = availableModels.filter(
              (m) => m !== primaryVal,
            );

            return (
              <div
                key={task.key}
                className="grid grid-cols-1 gap-4 py-4 first:pt-2 last:pb-1 lg:grid-cols-12 lg:items-start"
              >
                {/* Task Description Column */}
                <div className="lg:col-span-4">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-zinc-100">
                      {task.label}
                    </span>
                    {task.required ? (
                      <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 text-[10px] font-medium text-indigo-300">
                        Required
                      </span>
                    ) : (
                      <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] font-medium text-zinc-400">
                        Optional
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-zinc-400">
                    {task.description}
                  </p>
                </div>

                {/* Primary Model Select */}
                <div className="lg:col-span-4">
                  <label
                    htmlFor={`primary-model-${task.key}`}
                    className="mb-1.5 block text-xs font-medium text-zinc-300"
                  >
                    Primary Model
                  </label>
                  <select
                    id={`primary-model-${task.key}`}
                    value={primaryVal}
                    disabled={disabled}
                    onChange={(e) =>
                      handlePrimaryChange(task.key, e.target.value)
                    }
                    aria-invalid={Boolean(primaryError)}
                    className={`h-9 w-full rounded-lg border bg-zinc-950 px-3 py-2 text-xs text-zinc-100 outline-none transition focus:ring-2 ${
                      primaryError
                        ? "border-red-500/70 focus:ring-red-500/30"
                        : "border-zinc-700 focus:border-indigo-500 focus:ring-indigo-500/30"
                    } disabled:cursor-not-allowed disabled:opacity-50`}
                  >
                    <option value="">
                      {task.required
                        ? "Select primary model..."
                        : "Inherit default / unset"}
                    </option>
                    {availableModels.map((modelId) => (
                      <option key={modelId} value={modelId}>
                        {modelId}
                      </option>
                    ))}
                  </select>
                  {primaryError && (
                    <p className="mt-1.5 text-xs text-red-400" role="alert">
                      {primaryError}
                    </p>
                  )}
                </div>

                {/* Backup / Fallback Model Select */}
                <div className="lg:col-span-4">
                  <label
                    htmlFor={`fallback-model-${task.key}`}
                    className="mb-1.5 flex items-center justify-between text-xs font-medium text-zinc-300"
                  >
                    <span>Backup Model (Failover)</span>
                    <span className="text-[11px] font-normal text-zinc-500">
                      On 429 / 5xx
                    </span>
                  </label>
                  <select
                    id={`fallback-model-${task.key}`}
                    value={fallbackVal}
                    disabled={
                      disabled || !primaryVal || backupOptions.length === 0
                    }
                    onChange={(e) =>
                      handleFallbackChange(task.key, e.target.value)
                    }
                    aria-invalid={Boolean(fallbackError)}
                    className={`h-9 w-full rounded-lg border bg-zinc-950 px-3 py-2 text-xs text-zinc-100 outline-none transition focus:ring-2 ${
                      fallbackError
                        ? "border-red-500/70 focus:ring-red-500/30"
                        : "border-zinc-700 focus:border-indigo-500 focus:ring-indigo-500/30"
                    } disabled:cursor-not-allowed disabled:opacity-50`}
                  >
                    <option value="">
                      {!primaryVal
                        ? "Select primary model first"
                        : backupOptions.length === 0
                          ? "Add another model for failover"
                          : "None (no automatic failover)"}
                    </option>
                    {backupOptions.map((modelId) => (
                      <option key={modelId} value={modelId}>
                        {modelId}
                      </option>
                    ))}
                  </select>
                  {fallbackError && (
                    <p className="mt-1.5 text-xs text-red-400" role="alert">
                      {fallbackError}
                    </p>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};

interface ModelRatePerMillion {
  inputUsd: number;
  outputUsd: number;
  /** Multiplier applied to cached_tokens (defaults to 0.25 if omitted) */
  cachedMultiplier?: number;
}

/**
 * Best-effort USD pricing per 1,000,000 tokens for common hosted models.
 * Local providers (ollama, lmstudio) always return $0.00.
 */
const MODEL_RATES_PER_1M: Record<string, ModelRatePerMillion> = {
  // OpenAI
  "gpt-4o": { inputUsd: 2.5, outputUsd: 10.0, cachedMultiplier: 0.5 },
  "gpt-4o-mini": { inputUsd: 0.15, outputUsd: 0.6, cachedMultiplier: 0.5 },
  "gpt-4.1": { inputUsd: 2.0, outputUsd: 8.0, cachedMultiplier: 0.25 },
  "gpt-4.1-mini": { inputUsd: 0.4, outputUsd: 1.6, cachedMultiplier: 0.25 },
  "o4-mini": { inputUsd: 1.1, outputUsd: 4.4, cachedMultiplier: 0.25 },

  // Anthropic
  "claude-sonnet-4-6": {
    inputUsd: 3.0,
    outputUsd: 15.0,
    cachedMultiplier: 0.1,
  },
  "claude-opus-4-6": { inputUsd: 15.0, outputUsd: 75.0, cachedMultiplier: 0.1 },
  "claude-haiku-4-5": { inputUsd: 0.8, outputUsd: 4.0, cachedMultiplier: 0.1 },

  // Google Gemini
  "gemini-2.5-pro": { inputUsd: 1.25, outputUsd: 10.0, cachedMultiplier: 0.25 },
  "gemini-2.5-flash": {
    inputUsd: 0.15,
    outputUsd: 0.6,
    cachedMultiplier: 0.25,
  },
  "gemini-2.0-flash": { inputUsd: 0.1, outputUsd: 0.4, cachedMultiplier: 0.25 },
};

const LOCAL_PROVIDERS = new Set(["ollama", "lmstudio"]);

function normalizeModelKey(modelId: string): string {
  return modelId
    .toLowerCase()
    .trim()
    .replace(/^(openai|anthropic|google)\//, "") // Strip OpenRouter/relay vendor prefixes
    .replace(/-\d{8}$/, ""); // Strip trailing YYYYMMDD snapshot tags
}

// oxlint-disable-next-line react/only-export-components -- Exported only for direct pricing tests in Settings.test.tsx.
export function estimateRowCostUsd(params: {
  provider: string;
  modelId: string;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
}): number | null {
  const providerKey = params.provider.toLowerCase().trim();
  if (LOCAL_PROVIDERS.has(providerKey)) {
    return 0;
  }

  const normalized = normalizeModelKey(params.modelId);
  const rate =
    MODEL_RATES_PER_1M[normalized] ??
    Object.entries(MODEL_RATES_PER_1M).find(([prefix]) =>
      normalized.startsWith(prefix),
    )?.[1];

  if (!rate) {
    return null; // Unknown custom/third-party model
  }

  const uncachedInput = Math.max(0, params.inputTokens - params.cachedTokens);
  const cachedMultiplier = rate.cachedMultiplier ?? 0.25;

  const uncachedInputCost = (uncachedInput / 1_000_000) * rate.inputUsd;
  const cachedInputCost =
    (params.cachedTokens / 1_000_000) * rate.inputUsd * cachedMultiplier;
  const outputCost = (params.outputTokens / 1_000_000) * rate.outputUsd;

  return uncachedInputCost + cachedInputCost + outputCost;
}

// oxlint-disable-next-line react/only-export-components -- Exported only for direct currency formatting tests in Settings.test.tsx.
export function formatUsd(amount: number | null): string {
  if (amount === null) return "—";
  if (amount === 0) return "$0.00";
  if (amount < 0.01) return "<$0.01";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

type UsageTaskFilter = "all" | "scoring" | "captions" | "chat";

interface ModelUsageSummary {
  provider: string;
  model_id: string;
  requests: number;
  failed_requests?: number;
  fallback_requests?: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  avg_latency_ms: number;
}

interface UsageApiResponse {
  task?: string;
  usage: ModelUsageSummary[];
}

interface AIUsageSummaryCardProps {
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
  const [revision, setRevision] = useState(0);

  const [fetchState, setFetchState] = useState<{
    task: UsageTaskFilter | null;
    rows: ModelUsageSummary[];
    error: string | null;
  }>({
    task: null,
    rows: [],
    error: null,
  });

  useEffect(() => {
    const controller = new AbortController();
    const query =
      selectedTask === "all" ? "" : `?task=${encodeURIComponent(selectedTask)}`;

    let pending = false;
    async function refresh() {
      if (document.hidden || pending || controller.signal.aborted) return;
      pending = true;
      try {
        const data = await apiFetch<UsageApiResponse>(`/api/ai/usage${query}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (controller.signal.aborted) return;
        if (
          !Array.isArray(data?.usage) ||
          data.usage.some(
            (row) =>
              typeof row?.provider !== "string" ||
              typeof row.model_id !== "string" ||
              [row.failed_requests, row.fallback_requests].some(
                (count) => count !== undefined && !Number.isFinite(count),
              ) ||
              ![
                row.requests,
                row.input_tokens,
                row.output_tokens,
                row.cached_tokens,
                row.avg_latency_ms,
              ].every(Number.isFinite),
          )
        )
          throw new Error("Invalid AI usage data. Try refreshing.");
        const sorted = [...data.usage].sort(
          (a, b) =>
            b.input_tokens +
            b.output_tokens -
            (a.input_tokens + a.output_tokens),
        );
        setFetchState({
          task: selectedTask,
          rows: sorted,
          error: null,
        });
      } catch (err) {
        if (controller.signal.aborted) return;
        setFetchState((previous) => ({
          task: selectedTask,
          rows: previous.task === selectedTask ? previous.rows : [],
          error:
            err instanceof Error
              ? err.message
              : "Unable to load AI usage metrics",
        }));
      } finally {
        pending = false;
      }
    }

    void refresh();
    const timer = window.setInterval(refresh, 30_000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
      controller.abort();
    };
  }, [selectedTask, refreshKey, revision]);

  const loading = fetchState.task !== selectedTask;
  const { rows } = fetchState;
  const error = loading ? null : fetchState.error;
  const unavailable = error && rows.length === 0;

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
    <section
      aria-busy={loading}
      className="min-w-0 space-y-4 rounded-xl border border-zinc-800 bg-zinc-900/60 p-5"
    >
      {/* Header & Controls */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-zinc-100">
              AI Usage &amp; Latency Telemetry
            </h3>
            <span className="rounded bg-zinc-800 px-2 py-0.5 text-[11px] font-medium text-zinc-400">
              Last 30 days
            </span>
          </div>
          <p className="mt-1 text-xs text-zinc-400">
            Latency is the average time per provider attempt over the last 30
            days, including failed attempts. Each retry or fallback counts as a
            separate request, so one task can generate several requests. Prompt
            contents and API keys are never recorded.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Task Filter Segmented Control */}
          <div
            role="group"
            aria-label="Filter AI usage by task"
            className="inline-flex min-h-8 flex-wrap items-stretch rounded-lg border border-zinc-800 bg-zinc-950/90 p-0.5"
          >
            {TASK_FILTER_OPTIONS.map((option) => {
              const active = selectedTask === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setSelectedTask(option.value)}
                  className={`flex min-h-7 flex-1 items-center justify-center whitespace-nowrap rounded-md px-2.5 text-xs font-medium leading-none transition ${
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
            onClick={() => setRevision((n) => n + 1)}
            disabled={loading}
            className="inline-flex h-8 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-zinc-700 bg-zinc-800/80 px-3 text-xs font-medium text-zinc-200 transition hover:border-zinc-600 hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span className={loading ? "animate-spin" : ""}>↻</span>
            {loading ? "Refreshing..." : error ? "Retry" : "Refresh"}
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
      {!loading && !unavailable && (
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
              Per provider attempt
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
      {unavailable ? null : !loading && rows.length === 0 ? (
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
                  Failed
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Fallbacks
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
                      <td colSpan={3} className="px-3.5 py-3 text-right">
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
                : rows.map((row) => {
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
                        key={`${row.provider}:${row.model_id}`}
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
                          {row.failed_requests == null
                            ? "—"
                            : formatCompactNumber(row.failed_requests)}
                        </td>
                        <td className="px-3.5 py-2.5 text-right font-mono text-zinc-300">
                          {row.fallback_requests == null
                            ? "—"
                            : formatCompactNumber(row.fallback_requests)}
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

interface AiProviderOption {
  id: string;
  label: string;
  models: string;
}

interface AiProtocolOption {
  id: string;
  label: string;
  base_url_example: string;
  base_url_hint: string;
}

interface AiState {
  ready: boolean;
  has_key: boolean;
  provider: string;
  protocol?: string;
  model: string;
  models: string[];
  base_url: string;
  key_hint: string;
  providers: AiProviderOption[];
  protocols?: AiProtocolOption[];
  task_routing?: TaskRoutingMap;
  fallback_models?: TaskRoutingMap;
}

interface AppInfo {
  ready: boolean;
  id_label: string;
  secret_label: string;
  id_hint: string;
  login_config_id_hint?: string;
  redirect: string;
  https: boolean;
  from_dashboard: boolean;
}

type AppsState = Record<string, AppInfo>;

interface SettingsStatus {
  user: { is_admin: boolean };
  connect: Record<string, boolean>;
}

interface SocialAccount {
  id: string;
  platform: string;
  name: string;
  label: string;
}

interface UserSettingsState {
  discord_webhook?: string;
  custom_webhook?: string;
  telegram_token?: string;
  telegram_chat?: string;
  webhook_events?: string[];
}

interface TestResult {
  ok: boolean;
  model: string;
  ok_result: boolean;
  error?: string;
}

type Load<T> =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; data: T };

type Message = { tone: "ok" | "error"; text: string } | null;

const NO_KEY = new Set(["ollama", "lmstudio", "custom"]);
const PLATFORM_LABEL: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
};
const OPTIONAL_PLATFORM_LABEL: Record<string, string> = {
  x: "X",
  linkedin: "LinkedIn",
};
const ALL_PLATFORM_LABEL: Record<string, string> = {
  ...PLATFORM_LABEL,
  ...OPTIONAL_PLATFORM_LABEL,
};

const WEBHOOK_EVENTS = [
  "clip.created",
  "clip.updated",
  "clip.published",
  "job.completed",
] as const;

const errText = (err: unknown, fallback: string) =>
  err instanceof Error ? err.message : fallback;

function aiProviderErrorText(err: unknown, fallback: string): string {
  const detail = errText(err, "unknown error");
  return `${fallback}: ${detail}`;
}

const parseModels = (value: string) =>
  value
    .split(",")
    .map((m) => m.trim())
    .filter(Boolean);

function isHttpUrl(value: string): boolean {
  try {
    const u = new URL(value.trim());
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

function isSafeAiEndpointUrl(value: string): boolean {
  try {
    const url = new URL(value.trim());
    if (url.username || url.password) return false;
    if (url.protocol === "https:") return true;
    if (url.protocol !== "http:") return false;
    const hostname = url.hostname.toLowerCase().replace(/^\[|\]$/g, "");
    const ipv4Loopback =
      /^127(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/.test(hostname);
    return hostname === "localhost" || hostname === "::1" || ipv4Loopback;
  } catch {
    return false;
  }
}

function useSettingsData<T>(path: string, enabled = true) {
  const [state, setState] = useState<Load<T>>({ status: "loading" });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    void apiFetch<T>(path, { signal, cache: "no-store" })
      .then((data) => {
        if (!signal.aborted) setState({ status: "ready", data });
      })
      .catch((err) => {
        if (!signal.aborted)
          setState({
            status: "error",
            message: errText(err, "Could not load settings."),
          });
      });
    return () => controller.abort();
  }, [path, enabled, revision]);
  const reload = () => {
    setState({ status: "loading" });
    setRevision((n) => n + 1);
  };
  return [state, reload, setState] as const;
}

function Notice({ message }: { message: Message }) {
  if (!message) return null;
  return (
    <div
      className={`notice ${message.tone}`}
      role={message.tone === "error" ? "alert" : "status"}
      style={{ maxWidth: "none" }}
    >
      {message.text}
    </div>
  );
}

function LoadError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
      <span>{message}</span>
      <button
        type="button"
        className="btn-secondary btn-sm"
        style={{ marginLeft: "auto" }}
        onClick={onRetry}
      >
        Retry
      </button>
    </div>
  );
}

/*------------------------------------------------------------ System Update*/

interface SystemVersion {
  instance_id: string;
  can_restart: boolean;
  branch: string;
  commit: string;
  running_commit: string;
  installed_commit: string;
  restart_required: boolean;
}

type SystemAction = "update" | "shortcut" | "quit" | null;
interface SystemControls {
  busy: SystemAction;
  setBusy: (action: SystemAction) => void;
}

function SystemUpdateCard({ busy, setBusy }: SystemControls) {
  const [state, reload] = useSettingsData<SystemVersion>("/api/system/version");
  const version = state.status === "ready" ? state.data : null;
  const updating = busy === "update";
  const [message, setMessage] = useState<Message>(null);
  const [pendingRestart, setPendingRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const restartRequired =
    pendingRestart || (version?.restart_required && !version.can_restart);

  const handleUpdate = async () => {
    if (busy || !version || restartRequired) return;
    setBusy("update");
    setMessage(null);
    try {
      const res = await apiFetch<{
        ok: boolean;
        updated: boolean;
        restarting?: boolean;
        instance_id?: string;
        restart_required: boolean;
        message: string;
      }>("/api/system/update", { method: "POST" });
      if (!res.ok) throw new Error(res.message || "Could not update ClipGrid.");
      if (res.restarting && res.instance_id) {
        setRestarting(true);
        setMessage({
          tone: "ok",
          text: "Restarting ClipGrid. This page will reload automatically.",
        });
        const deadline = Date.now() + 90_000;
        while (Date.now() < deadline) {
          await new Promise((resolve) => window.setTimeout(resolve, 1000));
          const next = await apiFetch<SystemVersion>("/api/system/version", {
            cache: "no-store",
            signal: AbortSignal.timeout(3000),
          }).catch(() => null);
          if (
            next?.instance_id &&
            next.instance_id !== res.instance_id &&
            !next.restart_required
          ) {
            window.location.reload();
            return;
          }
        }
        throw new Error(
          "ClipGrid hasn't come back online. Check the server, then reload this page.",
        );
      }
      setPendingRestart(res.restart_required);
      setMessage({
        tone: "ok",
        text:
          res.message ||
          (res.updated ? "Update installed." : "ClipGrid is up to date."),
      });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not update ClipGrid."),
      });
    } finally {
      // A failed installation can still change the files on disk.
      setRestarting(false);
      reload();
      setBusy(null);
    }
  };

  return (
    <section className="card stack" aria-labelledby="update-title">
      <div className="row-between-wrap gap-3">
        <div>
          <h2 id="update-title" className="card-title">
            ClipGrid Updates
          </h2>
          <p className="muted small">
            {version?.can_restart
              ? "Check for updates, clear caches and restart ClipGrid, even if it's up to date."
              : "Check for updates and clear caches. Restart the server manually after updating."}
          </p>
        </div>
        <div className="row-wrap gap-3">
          {state.status === "loading" && (
            <span role="status">Checking version...</span>
          )}
          {version && (
            <>
              <span className="chip mono">{version.branch}</span>
              <span className="chip mono">
                Running {version.running_commit || version.commit}
              </span>
              <span className="chip mono">
                Installed {version.installed_commit || version.commit}
              </span>
            </>
          )}
          <button
            type="button"
            className="btn-primary"
            disabled={!!busy || !version || restartRequired}
            onClick={() => void handleUpdate()}
          >
            <RefreshCw size={14} className={updating ? "animate-spin" : ""} />
            {restarting
              ? "Restarting…"
              : updating
                ? "Updating…"
                : restartRequired
                  ? "Restart required"
                  : "Update ClipGrid"}
          </button>
        </div>
      </div>
      <Notice message={message} />
      {restartRequired && (
        <p role="status" className="small">
          Restart the ClipGrid server to use the installed version, then reload
          this page.
        </p>
      )}
      {state.status === "error" && (
        <LoadError
          message={`Could not check version: ${state.message}`}
          onRetry={reload}
        />
      )}
    </section>
  );
}

/*------------------------------------------------------------ AI provider*/

function AiProviderCard({
  state,
  onChange,
}: {
  state: AiState;
  onChange: (next: AiState) => void;
}) {
  const [provider, setProvider] = useState(
    state.provider || state.providers[0]?.id || "",
  );
  const [protocol, setProtocol] = useState(state.protocol || "openai_chat");
  const supportsApiProtocols = Boolean(state.protocols?.length);
  const [key, setKey] = useState("");
  const [models, setModels] = useState(
    state.provider
      ? state.models.join(", ")
      : (state.providers[0]?.models ?? ""),
  );
  const [baseUrl, setBaseUrl] = useState(state.base_url || "");
  const [baseTouched, setBaseTouched] = useState(false);
  const baseUrlRef = useRef<HTMLInputElement>(null);
  const keyRef = useRef<HTMLInputElement>(null);
  const modelInputRef = useRef<HTMLInputElement>(null);
  const [keyTouched, setKeyTouched] = useState(false);
  const [modelsTouched, setModelsTouched] = useState(false);
  const [fetched, setFetched] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState<"save" | "fetch" | "test" | null>(null);
  const [message, setMessage] = useState<Message>(null);
  const [connectionVerified, setConnectionVerified] = useState(false);

  const [taskRouting, setTaskRouting] = useState<TaskRoutingMap>(
    state.task_routing ?? {},
  );
  const [fallbackModels, setFallbackModels] = useState<TaskRoutingMap>(
    state.fallback_models ?? {},
  );
  const [usageRefreshKey, setUsageRefreshKey] = useState<number>(0);

  const savedForThis = provider === state.provider;
  const keyOnFile = savedForThis && state.has_key;
  const needsKey = !NO_KEY.has(provider);
  const protocolOption = state.protocols?.find((p) => p.id === protocol);
  const modelList = parseModels(models);

  const keyMissing = needsKey && !key.trim() && !keyOnFile;
  const modelsMissing = provider !== "ollama" && modelList.length === 0;
  const baseRequired = provider === "custom" || provider === "azure-openai";
  const baseMissing = baseRequired && !baseUrl.trim();
  const baseInvalid =
    baseRequired && (!baseUrl.trim() || !isSafeAiEndpointUrl(baseUrl));
  const baseError = baseTouched && baseInvalid;
  const keyError = keyTouched && keyMissing;
  const modelsError = modelsTouched && modelsMissing;
  const canAttemptSubmit = !!provider && busy === null;
  const canAttemptFetch = !!provider && !keyMissing && busy === null;

  const focusInput = (getInput: () => HTMLInputElement | null) => {
    setTimeout(() => getInput()?.focus(), 0);
  };

  const changeProvider = (id: string) => {
    setProvider(id);
    setConnectionVerified(false);
    setProtocol(
      id === state.provider ? state.protocol || "openai_chat" : "openai_chat",
    );
    setKey("");
    setBaseUrl(id === state.provider ? state.base_url || "" : "");
    setBaseTouched(false);
    setKeyTouched(false);
    setModelsTouched(false);
    setFetched([]);
    setFilter("");
    setMessage(null);
    const option = state.providers.find((p) => p.id === id);
    setModels(
      id === state.provider ? state.models.join(", ") : (option?.models ?? ""),
    );
  };

  const toggleModel = (m: string) => {
    setConnectionVerified(false);
    setModels(
      (modelList.includes(m)
        ? modelList.filter((x) => x !== m)
        : [...modelList, m]
      ).join(", "),
    );
  };

  const save = async (): Promise<boolean> => {
    try {
      const next = await apiFetch<AiState>("/api/ai", {
        method: "PUT",
        body: JSON.stringify({
          provider,
          ...(supportsApiProtocols ? { protocol } : {}),
          key: key.trim(),
          models: modelList.join(", "),
          base_url: baseUrl.trim(),
          task_routing: taskRouting,
          fallback_models: fallbackModels,
        }),
      });
      onChange(next);
      setKey("");
      setConnectionVerified(false);
      return true;
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Failed to save provider"),
      });
      return false;
    }
  };

  const validateConfiguration = () => {
    if (keyMissing) {
      setKeyTouched(true);
      focusInput(() => keyRef.current);
      return false;
    }
    if (modelsMissing) {
      setModelsTouched(true);
      focusInput(() => modelInputRef.current);
      return false;
    }
    if (baseInvalid) {
      setBaseTouched(true);
      setTimeout(() => baseUrlRef.current?.focus(), 0);
      return false;
    }
    return true;
  };

  const preserveBaseUrlFocus = (event: MouseEvent<HTMLButtonElement>) => {
    if (!baseInvalid) return;
    event.preventDefault();
    baseUrlRef.current?.focus();
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!canAttemptSubmit || !validateConfiguration()) return;
    setBusy("save");
    setMessage(null);
    if (await save()) {
      setMessage({ tone: "ok", text: "AI provider settings saved." });
      setUsageRefreshKey((prev) => prev + 1);
    }
    setBusy(null);
  };

  const handleTest = async () => {
    if (!canAttemptSubmit || !validateConfiguration()) return;
    setBusy("test");
    setConnectionVerified(false);
    setMessage(null);
    if (await save()) {
      try {
        const result = await apiFetch<TestResult>("/api/ai/test", {
          method: "POST",
          body: JSON.stringify({}),
        });
        setMessage(
          result.ok && result.ok_result
            ? {
                tone: "ok",
                text: `Connected successfully using ${result.model || "default"}.`,
              }
            : {
                tone: "error",
                text: result.error || "Saved, but the test probe failed.",
              },
        );
        setConnectionVerified(result.ok && result.ok_result);
      } catch (err: unknown) {
        setMessage({
          tone: "error",
          text: `Saved, but ${aiProviderErrorText(err, "the test failed")}`,
        });
        setConnectionVerified(false);
      } finally {
        setUsageRefreshKey((prev) => prev + 1);
      }
    }
    setBusy(null);
  };

  const handleFetchModels = async () => {
    if (!canAttemptFetch) return;
    if (baseInvalid) {
      setBaseTouched(true);
      baseUrlRef.current?.focus();
      return;
    }
    setBusy("fetch");
    setMessage(null);
    try {
      const res = await apiFetch<{ models: string[] }>("/api/ai/models", {
        method: "POST",
        body: JSON.stringify({
          provider,
          ...(supportsApiProtocols ? { protocol } : {}),
          key: key.trim(),
          base_url: baseUrl.trim(),
        }),
      });
      const list = Array.isArray(res.models) ? res.models : [];
      setFetched(list);
      setMessage(
        list.length
          ? { tone: "ok", text: `Loaded ${list.length} models from endpoint.` }
          : { tone: "error", text: "Endpoint returned an empty model list." },
      );
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: aiProviderErrorText(err, "Could not fetch models"),
      });
    } finally {
      setBusy(null);
    }
  };

  const needle = filter.trim().toLowerCase();
  const matches = fetched.filter((m) => m.toLowerCase().includes(needle));
  const visible = matches.slice(0, 40);

  return (
    <section className="card stack ai-provider-card" aria-labelledby="ai-title">
      <div className="row-between-wrap gap-3">
        <div>
          <h2 id="ai-title" className="card-title">
            AI Provider &amp; Models
          </h2>
          <p className="muted small">
            Configure the LLM used to score viral moments, generate titles,
            descriptions, hooks, and hashtags.
          </p>
        </div>
        <div className="status-line">
          <span className={`chip${connectionVerified ? " ok" : ""}`}>
            {connectionVerified
              ? "Verified"
              : state.ready
                ? "Saved"
                : "Not configured"}
          </span>
          {state.ready && state.model && (
            <span className="muted small mono">{state.model}</span>
          )}
        </div>
      </div>

      <form
        className="stack ai-provider-form"
        onSubmit={(e) => void handleSave(e)}
        noValidate
      >
        <div className="form-grid ai-connection-fields">
          <div className="field">
            <label htmlFor="ai-provider">Provider</label>
            <select
              id="ai-provider"
              className="input"
              value={provider}
              onChange={(e) => changeProvider(e.target.value)}
            >
              {state.providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
            <span className="field-hint">
              Built-in cloud/local provider or Custom API endpoint for any
              OpenAI/Anthropic-compatible gateway.
            </span>
          </div>

          {provider === "custom" && supportsApiProtocols && (
            <div className="field">
              <label htmlFor="ai-protocol">API Protocol</label>
              <select
                id="ai-protocol"
                className="input"
                value={protocol}
                onChange={(e) => {
                  setProtocol(e.target.value);
                  setConnectionVerified(false);
                }}
              >
                {state.protocols?.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.label}
                  </option>
                ))}
              </select>
              <span className="field-hint">
                Wire format expected by your custom endpoint (/chat/completions,
                /responses, /messages, or Gemini).
              </span>
            </div>
          )}

          {(needsKey || provider === "custom") && (
            <div className="field">
              <label htmlFor="ai-key">
                API Key{needsKey ? "" : " (optional)"}
              </label>
              <input
                id="ai-key"
                ref={keyRef}
                className="input"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={key}
                required={needsKey && !keyOnFile}
                aria-invalid={keyError}
                onChange={(e) => {
                  setKey(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setKeyTouched(true)}
                placeholder={
                  keyOnFile
                    ? `Saved (ends in ${state.key_hint}) — paste new key to replace`
                    : "Paste your API key"
                }
              />
              <span className="field-hint">
                Stored encrypted in your local OS credential store. Leave blank
                to keep the existing key.
              </span>
              {keyError && (
                <span className="field-hint error">
                  Enter an API key for this provider.
                </span>
              )}
            </div>
          )}

          {(provider === "custom" || provider === "azure-openai") && (
            <div className="field">
              <label htmlFor="ai-base-url">Base URL</label>
              <input
                id="ai-base-url"
                ref={baseUrlRef}
                className="input"
                type="url"
                inputMode="url"
                value={baseUrl}
                required={baseRequired}
                aria-invalid={baseError}
                onChange={(e) => {
                  setBaseUrl(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setBaseTouched(true)}
                placeholder={
                  protocolOption?.base_url_example ??
                  "https://api.example.com/v1"
                }
              />
              <span className="field-hint">
                Root API URL (usually ending in /v1). ClipGrid appends /models
                and /chat/completions automatically.
              </span>
              {baseError && (
                <span className="field-hint error" role="alert">
                  {baseMissing
                    ? "Enter a base URL."
                    : "Use HTTPS for remote endpoints (HTTP is allowed on localhost/127.0.0.1)."}
                </span>
              )}
            </div>
          )}
        </div>

        <div className="ai-models-section">
          <div className="field">
            <label htmlFor="ai-models">
              Model IDs{provider === "ollama" ? " (optional)" : ""}
            </label>
            <div className="row ai-model-input gap-2">
              <input
                id="ai-models"
                ref={modelInputRef}
                className="input"
                type="text"
                spellCheck={false}
                value={models}
                required={provider !== "ollama"}
                aria-invalid={modelsError}
                onChange={(e) => {
                  setModels(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setModelsTouched(true)}
                placeholder="gpt-4o-mini, gemini-2.5-flash"
              />
              <button
                type="button"
                className="btn-secondary nowrap"
                disabled={!canAttemptFetch}
                onMouseDown={preserveBaseUrlFocus}
                onClick={() => void handleFetchModels()}
              >
                {busy === "fetch" ? "Fetching…" : "Fetch models"}
              </button>
            </div>
            <span className="field-hint">
              Comma-separated fallback chain tried left-to-right. Click Fetch
              models to inspect available IDs from your provider.
            </span>
            {modelsError && (
              <span className="field-hint error">
                Add at least one model ID.
              </span>
            )}
          </div>

          {fetched.length > 0 && (
            <div className="subcard">
              <div className="row-between-wrap gap-3">
                <span className="field-label">
                  Available models (click to toggle)
                </span>
                <input
                  className="input"
                  style={{ maxWidth: 220 }}
                  type="search"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="Filter…"
                  aria-label="Filter models"
                />
              </div>
              <div className="chip-list">
                {visible.map((m) => (
                  <button
                    key={m}
                    type="button"
                    className={`chip${modelList.includes(m) ? " selected" : ""}`}
                    aria-pressed={modelList.includes(m)}
                    onClick={() => toggleModel(m)}
                  >
                    {m}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>

        <Notice message={message} />

        <div className="row flex-wrap justify-end gap-3">
          <button
            type="button"
            className="btn-secondary"
            disabled={!canAttemptSubmit}
            onMouseDown={preserveBaseUrlFocus}
            onClick={() => void handleTest()}
          >
            {busy === "test" ? "Testing…" : "Save & test"}
          </button>
          <button
            type="submit"
            className="btn-primary"
            disabled={!canAttemptSubmit}
            onMouseDown={preserveBaseUrlFocus}
          >
            {busy === "save" ? "Saving…" : "Save"}
          </button>
        </div>
      </form>

      <TaskModelRoutingSection
        availableModels={modelList}
        taskRouting={taskRouting}
        onChangeTaskRouting={setTaskRouting}
        fallbackModels={fallbackModels}
        onChangeFallbackModels={setFallbackModels}
      />

      <AIUsageSummaryCard refreshKey={usageRefreshKey} />
    </section>
  );
}

/*----------------------------------------------------- connected platforms*/

const PLATFORM_ACCOUNT_LIMIT = 5;

function PlatformCard({
  platform,
  accounts,
  disconnecting,
  onDisconnect,
  info,
  ready,
  onSaved,
}: {
  platform: string;
  accounts?: SocialAccount[];
  disconnecting: string | null;
  onDisconnect: (id: string, accountName: string) => void;
  info?: AppInfo;
  ready: boolean;
  onSaved: (platform: string, patch: Partial<AppInfo>) => void;
}) {
  const label = ALL_PLATFORM_LABEL[platform] ?? platform;
  const atLimit = (accounts?.length ?? 0) >= PLATFORM_ACCOUNT_LIMIT;
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [loginConfigId, setLoginConfigId] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);

  const canSave =
    clientId.trim() !== "" &&
    secret.trim() !== "" &&
    (platform !== "instagram" ||
      loginConfigId.trim() !== "" ||
      Boolean(info?.login_config_id_hint)) &&
    !busy;

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!info || !canSave) return;
    setBusy(true);
    setMessage(null);
    try {
      const res = await apiFetch<Record<string, Partial<AppInfo>>>(
        "/api/apps",
        {
          method: "PUT",
          body: JSON.stringify({
            platform,
            client_id: clientId.trim(),
            client_secret: secret.trim(),
            login_config_id: loginConfigId.trim(),
          }),
        },
      );
      if (!res[platform])
        throw new Error("Could not confirm credential setup.");
      onSaved(platform, res[platform]);
      setClientId("");
      setSecret("");
      setLoginConfigId("");
      setMessage({ tone: "ok", text: "Credentials saved." });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Failed to save credentials"),
      });
    } finally {
      setBusy(false);
    }
  };

  const copyRedirect = async () => {
    if (!info) return;
    try {
      await navigator.clipboard.writeText(info.redirect);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setMessage({ tone: "error", text: "Could not copy redirect URI." });
    }
  };

  return (
    <article
      aria-labelledby={`${platform}-title`}
      className={`subcard platform-card${expanded ? " expanded" : ""}`}
    >
      <header className="platform-header">
        <div className="platform-heading">
          <div className="platform-title-row">
            <h3 id={`${platform}-title`} className="card-title">
              {label}
            </h3>
            <span className={`chip${ready ? " ok" : ""}`}>
              {ready ? "Configured" : "Setup required"}
            </span>
            {accounts && (
              <span className="muted small">
                {accounts.length} of {PLATFORM_ACCOUNT_LIMIT} connected
              </span>
            )}
          </div>
          {ready && atLimit && (
            <p className="muted small">
              Limit reached. Choose an account listed below to reconnect it.
            </p>
          )}
          {!ready && !info && (
            <p className="muted small">Ask your admin to set up {label}.</p>
          )}
          {platform === "instagram" && info && !info.https && (
            <p className="muted small">
              Instagram needs a public HTTPS address.
            </p>
          )}
        </div>
        {ready && !busy && !disconnecting && accounts && (
          <a className="btn-secondary" href={`/oauth/${platform}/start`}>
            {atLimit
              ? `Reconnect ${label}`
              : accounts.length
                ? `Add another ${label} account`
                : `Connect ${label}`}
          </a>
        )}
        {info && (
          <button
            type="button"
            className="platform-toggle"
            disabled={busy}
            aria-expanded={expanded}
            onClick={() => setExpanded((open) => !open)}
          >
            <SettingsIcon size={16} aria-hidden="true" />
            {expanded ? "Close" : info.ready ? "Manage" : "Set up"}
            <ChevronDown
              size={16}
              aria-hidden="true"
              className="platform-chevron"
            />
          </button>
        )}
      </header>

      {accounts && accounts.length > 0 && (
        <ul className="platform-accounts" aria-label={`${label} accounts`}>
          {accounts.map(({ id, name }) => {
            const duplicate = accounts.some(
              (other) => other.id !== id && other.name.trim() === name.trim(),
            );
            const displayName =
              duplicate && name.trim()
                ? `${name.trim()} (${id})`
                : name.trim() || id;
            return (
              <li key={id} className="social-account small">
                <span>{displayName}</span>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={!!disconnecting}
                  aria-label={`Disconnect ${displayName} from ${label}`}
                  onClick={() =>
                    onDisconnect(id, `${label} account ${displayName}`)
                  }
                >
                  {disconnecting === id ? "Disconnecting..." : "Disconnect"}
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {info && (
        <div className="platform-setup" hidden={!expanded}>
          {platform === "instagram" && !info.https && (
            <div className="platform-https-warning" role="alert">
              <strong>Instagram needs a public HTTPS address</strong>
              <p>
                ClipGrid is currently reached at an http:// address, so
                Instagram cannot connect or fetch clips. Set CLIPGRID_PUBLIC_URL
                to your https:// domain (or tunnel), restart ClipGrid, then use
                the redirect URI below.
              </p>
            </div>
          )}

          <div className="field">
            <span className="field-label">Authorised Redirect URI</span>
            <div className="code-line">
              <code title={info.redirect}>{info.redirect}</code>
              <button
                type="button"
                className="btn-secondary btn-sm"
                onClick={() => void copyRedirect()}
              >
                {copied ? <Check size={15} /> : <Copy size={15} />}
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
            <span className="field-hint">
              Register this exact callback URL in your {label} app settings.
            </span>
          </div>

          <form
            className="stack"
            onSubmit={(e) => void handleSave(e)}
            noValidate
          >
            <div className="platform-fields">
              <div className="field">
                <label htmlFor={`${platform}-id`}>{info.id_label}</label>
                <input
                  id={`${platform}-id`}
                  className="input"
                  type="text"
                  autoComplete="off"
                  value={clientId}
                  onChange={(e) => setClientId(e.target.value)}
                  placeholder={
                    info.ready ? "Saved — enter new value to replace" : ""
                  }
                />
              </div>
              <div className="field">
                <label htmlFor={`${platform}-secret`}>
                  {info.secret_label}
                </label>
                <input
                  id={`${platform}-secret`}
                  className="input"
                  type="password"
                  autoComplete="off"
                  value={secret}
                  onChange={(e) => setSecret(e.target.value)}
                  placeholder={
                    info.ready ? "Saved — enter new value to replace" : ""
                  }
                />
              </div>
              {platform === "instagram" && (
                <div className="field">
                  <label htmlFor={`${platform}-login-config-id`}>
                    Login Configuration ID
                  </label>
                  <input
                    id={`${platform}-login-config-id`}
                    className="input"
                    type="text"
                    value={loginConfigId}
                    onChange={(e) => setLoginConfigId(e.target.value)}
                    placeholder="Facebook Login for Business config ID"
                  />
                </div>
              )}
            </div>

            <Notice message={message} />

            <div className="row flex-wrap justify-end gap-3">
              <button type="submit" className="btn-primary" disabled={!canSave}>
                {busy ? "Saving…" : "Save credentials"}
              </button>
            </div>
          </form>
        </div>
      )}
    </article>
  );
}

/*---------------------------------------------------------------- webhooks & alerts*/

function WebhookCard() {
  const [discordUrl, setDiscordUrl] = useState("");
  const [customUrl, setCustomUrl] = useState("");
  const [telegramToken, setTelegramToken] = useState("");
  const [telegramChat, setTelegramChat] = useState("");
  const [events, setEvents] = useState<string[]>([
    "clip.created",
    "job.completed",
  ]);
  const [busy, setBusy] = useState<
    "save" | "discord" | "custom" | "telegram" | null
  >(null);
  const [message, setMessage] = useState<Message>(null);
  // Saving before the saved values arrive would overwrite live channels with empty strings.
  const [loaded, setLoaded] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void apiFetch<UserSettingsState>("/api/settings")
      .then((s) => {
        if (!active) return;
        setLoadFailed(false);
        if (s.discord_webhook) setDiscordUrl(s.discord_webhook);
        if (s.custom_webhook) setCustomUrl(s.custom_webhook);
        if (s.telegram_token) setTelegramToken(s.telegram_token);
        if (s.telegram_chat) setTelegramChat(s.telegram_chat);
        if (Array.isArray(s.webhook_events)) {
          setEvents(s.webhook_events);
        }
        setLoaded(true);
      })
      .catch(() => {
        if (!active) return;
        setLoadFailed(true);
        setMessage({
          tone: "error",
          text: "Could not load your saved channels. Reload before saving.",
        });
      });
    return () => {
      active = false;
    };
  }, []);

  const toggleEvent = (ev: string) =>
    setEvents((prev) =>
      prev.includes(ev) ? prev.filter((x) => x !== ev) : [...prev, ev],
    );

  const handleSave = async () => {
    if (!loaded || loadFailed) return;
    setBusy("save");
    setMessage(null);
    try {
      await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          discord_webhook: discordUrl.trim(),
          custom_webhook: customUrl.trim(),
          telegram_token: telegramToken.trim(),
          telegram_chat: telegramChat.trim(),
          webhook_events: events,
        }),
      });
      setMessage({ tone: "ok", text: "Webhook and alert channels saved." });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Failed to save webhooks"),
      });
    } finally {
      setBusy(null);
    }
  };

  const testTarget = async (
    kind: "discord" | "custom" | "telegram",
    payload: Record<string, unknown>,
  ) => {
    setBusy(kind);
    setMessage(null);
    try {
      const res = await apiFetch<{
        ok: boolean;
        status_code?: number;
        body?: string;
      }>("/api/webhooks/test", {
        method: "POST",
        body: JSON.stringify({ ...payload, events }),
      });
      if (res.ok) {
        setMessage({
          tone: "ok",
          text: `Test notification delivered (HTTP ${res.status_code ?? 200}).`,
        });
      } else {
        setMessage({
          tone: "error",
          text: `Endpoint returned HTTP ${res.status_code}: ${res.body || "Rejected payload"}`,
        });
      }
    } catch (err: unknown) {
      setMessage({ tone: "error", text: errText(err, "Webhook test failed") });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="card stack" aria-labelledby="webhook-title">
      <div>
        <h2 id="webhook-title" className="card-title">
          Webhooks &amp; Notifications
        </h2>
        <p className="muted small">
          Send instant alerts to Discord, Telegram, or any local/remote HTTP
          webhook (including http://localhost) when clips are created or
          published.
        </p>
      </div>

      <div className="form-grid">
        <div className="field">
          <label htmlFor="discord-webhook-url">Discord Webhook URL</label>
          <div className="row gap-2">
            <input
              id="discord-webhook-url"
              className="input"
              type="url"
              value={discordUrl}
              onChange={(e) => setDiscordUrl(e.target.value)}
              placeholder="https://discord.com/api/webhooks/..."
            />
            <button
              type="button"
              className="btn-secondary nowrap"
              disabled={!isHttpUrl(discordUrl) || busy !== null}
              onClick={() =>
                void testTarget("discord", { url: discordUrl.trim() })
              }
            >
              {busy === "discord" ? "Sending…" : "Test"}
            </button>
          </div>
          <span className="field-hint">
            Posts formatted clip alerts directly into your Discord channel.
          </span>
        </div>

        <div className="field">
          <label htmlFor="custom-webhook-url">
            Custom / Localhost Webhook URL
          </label>
          <div className="row gap-2">
            <input
              id="custom-webhook-url"
              className="input"
              type="url"
              value={customUrl}
              onChange={(e) => setCustomUrl(e.target.value)}
              placeholder="http://127.0.0.1:5678/webhook/clipgrid"
            />
            <button
              type="button"
              className="btn-secondary nowrap"
              disabled={!isHttpUrl(customUrl) || busy !== null}
              onClick={() =>
                void testTarget("custom", { url: customUrl.trim() })
              }
            >
              {busy === "custom" ? "Sending…" : "Test"}
            </button>
          </div>
          <span className="field-hint">
            Supports n8n, Zapier, Slack, or local http://127.0.0.1 receivers
            with JSON event payloads.
          </span>
        </div>

        <div className="field">
          <label htmlFor="telegram-token">Telegram Bot Token</label>
          <input
            id="telegram-token"
            className="input"
            type="password"
            value={telegramToken}
            onChange={(e) => setTelegramToken(e.target.value)}
            placeholder="123456789:AAH..."
          />
          <span className="field-hint">
            Bot token created via @BotFather on Telegram.
          </span>
        </div>

        <div className="field">
          <label htmlFor="telegram-chat">Telegram Chat ID</label>
          <div className="row gap-2">
            <input
              id="telegram-chat"
              className="input"
              type="text"
              value={telegramChat}
              onChange={(e) => setTelegramChat(e.target.value)}
              placeholder="-1001234567890"
            />
            <button
              type="button"
              className="btn-secondary nowrap"
              disabled={
                !telegramToken.trim() || !telegramChat.trim() || busy !== null
              }
              onClick={() =>
                void testTarget("telegram", {
                  telegram_token: telegramToken.trim(),
                  telegram_chat: telegramChat.trim(),
                })
              }
            >
              {busy === "telegram" ? "Sending…" : "Test"}
            </button>
          </div>
          <span className="field-hint">
            Your user or group chat ID where notifications are delivered.
          </span>
        </div>
      </div>

      <div className="field">
        <span className="field-label">Trigger Events</span>
        <div className="chip-list">
          {WEBHOOK_EVENTS.map((ev) => {
            const selected = events.includes(ev);
            return (
              <button
                key={ev}
                type="button"
                className={`chip${selected ? " selected" : ""}`}
                aria-pressed={selected}
                onClick={() => toggleEvent(ev)}
              >
                {ev}
              </button>
            );
          })}
        </div>
      </div>

      <Notice message={message} />

      <div className="row flex-wrap justify-end gap-3">
        <button
          type="button"
          className="btn-primary"
          disabled={busy !== null || !loaded || loadFailed}
          onClick={() => void handleSave()}
        >
          {busy === "save" ? "Saving…" : "Save Webhooks"}
        </button>
      </div>
    </section>
  );
}

function LocalAppCard({ busy, setBusy }: SystemControls) {
  const [state, reload] = useSettingsData<{
    launch: boolean;
    quit: boolean;
    reason: string;
  }>("/api/app/capabilities");
  const capabilities = state.status === "ready" ? state.data : null;
  const [message, setMessage] = useState<Message>(null);

  const createShortcut = async () => {
    if (busy || !capabilities?.launch) return;
    setBusy("shortcut");
    setMessage(null);
    try {
      const result = await apiFetch<{ made: string[] }>("/api/app/launch", {
        method: "POST",
      });
      if (!result.made?.length) throw new Error("No shortcut was created.");
      setMessage({
        tone: "ok",
        text: `Shortcut created: ${result.made.join(", ")}`,
      });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not create shortcut"),
      });
    } finally {
      setBusy(null);
    }
  };

  const closeApp = async () => {
    if (busy || !capabilities?.quit) return;
    if (!window.confirm("Close ClipGrid on this computer?")) return;
    setBusy("quit");
    setMessage(null);
    try {
      const result = await apiFetch<{ ok: boolean }>("/api/app/quit", {
        method: "POST",
      });
      if (!result.ok) throw new Error("Could not close ClipGrid.");
      setMessage({
        tone: "ok",
        text: "ClipGrid is closing. You can close this tab.",
      });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not close ClipGrid"),
      });
      setBusy(null);
      reload();
    }
  };

  return (
    <section className="card stack" aria-labelledby="local-app-title">
      <div>
        <h2 id="local-app-title" className="card-title">
          Local Desktop Controls
        </h2>
        <p className="muted small">
          Create a desktop app launcher shortcut or safely shut down the local
          ClipGrid server.
        </p>
      </div>

      {state.status === "loading" && (
        <p role="status">Checking desktop controls...</p>
      )}
      {state.status === "error" && (
        <LoadError
          message={`Could not check desktop controls: ${state.message}`}
          onRetry={reload}
        />
      )}
      {capabilities && (!capabilities.launch || !capabilities.quit) && (
        <div className="row-between-wrap gap-3">
          <span className="muted small">
            {capabilities.reason || "Some desktop controls are unavailable."}
          </span>
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={!!busy}
            onClick={reload}
          >
            Check again
          </button>
        </div>
      )}
      <Notice message={message} />

      <div className="row flex-wrap justify-end gap-3">
        <button
          type="button"
          className="btn-secondary"
          disabled={!!busy || !capabilities?.launch}
          onClick={() => void createShortcut()}
        >
          {busy === "shortcut" ? "Creating…" : "Create shortcut"}
        </button>
        <button
          type="button"
          className="btn-danger"
          disabled={!!busy || !capabilities?.quit}
          onClick={() => void closeApp()}
        >
          {busy === "quit" ? "Closing…" : "Close ClipGrid"}
        </button>
      </div>
    </section>
  );
}

const COOKIE_SOURCES: [string, string][] = [
  ["youtube", "YouTube"],
  ["twitch", "Twitch"],
  ["kick", "Kick"],
  ["tiktok", "TikTok"],
  ["instagram", "Instagram"],
  ["facebook", "Facebook"],
  ["x", "X"],
  ["rumble", "Rumble"],
  ["vimeo", "Vimeo"],
];

function SourceCookiesCard() {
  const [site, setSite] = useState("youtube");
  const [state, reload] = useSettingsData<{ saved: boolean; updated: number }>(
    `/api/site-cookies?site=${site}`,
  );
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  async function upload(file: File) {
    setBusy(true);
    setMessage(null);
    try {
      const text = await file.text();
      await apiFetch(`/api/site-cookies?site=${site}`, {
        method: "PUT",
        body: JSON.stringify({ text }),
      });
      setMessage({ tone: "ok", text: `Cookies saved for ${site}.` });
      reload();
    } catch (err) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not save cookies."),
      });
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm(`Remove saved cookies for ${site}?`)) return;
    setBusy(true);
    setMessage(null);
    try {
      await apiFetch(`/api/site-cookies?site=${site}`, {
        method: "PUT",
        body: JSON.stringify({ remove: true }),
      });
      setMessage({ tone: "ok", text: `Removed cookies for ${site}.` });
      reload();
    } catch (err) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not remove cookies."),
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="source-cookies-title">
      <div>
        <h2 id="source-cookies-title" className="card-title">
          Download Cookies
        </h2>
        <p className="muted small">
          Some sites ask for a sign-in before a download. Export a cookies.txt
          file from a signed-in browser and add it here for that site.
        </p>
      </div>
      <label className="stack">
        <span className="small muted">Site</span>
        <select
          value={site}
          onChange={(event) => setSite(event.target.value)}
          disabled={busy}
        >
          {COOKIE_SOURCES.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {state.status === "loading" ? (
        <p className="muted small">Checking saved cookies...</p>
      ) : state.status === "error" ? (
        <LoadError message={state.message} onRetry={reload} />
      ) : (
        <p className="muted small">
          {state.data.saved
            ? `Saved. Last updated ${new Date(state.data.updated * 1000).toLocaleString()}.`
            : "No cookies saved for this site."}
        </p>
      )}
      <Notice message={message} />
      <div className="row flex-wrap justify-end gap-3">
        <button
          type="button"
          className="btn-secondary"
          disabled={busy || state.status !== "ready" || !state.data.saved}
          onClick={() => void remove()}
        >
          Remove
        </button>
        <label className="btn-secondary">
          {busy ? "Saving..." : "Add cookies.txt"}
          <input
            type="file"
            accept=".txt,text/plain"
            hidden
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void upload(file);
            }}
          />
        </label>
      </div>
    </section>
  );
}

/*------------------------------------------------------------------- page*/

export default function SettingsPage() {
  const [busy, setBusy] = useState<SystemAction>(null);
  const [status, retryStatus] = useSettingsData<SettingsStatus>("/api/status");
  const admin = status.status === "ready" && status.data.user.is_admin;
  const [ai, retryAi, setAi] = useSettingsData<AiState>("/api/ai", admin);
  const [apps, retryApps, setApps] = useSettingsData<AppsState>(
    "/api/apps",
    admin,
  );
  const [accounts, retryAccounts] =
    useSettingsData<SocialAccount[]>("/api/accounts");
  const [disconnecting, setDisconnecting] = useState<string | null>(null);
  const [disconnectMessage, setDisconnectMessage] = useState<Message>(null);

  async function disconnect(id: string, accountName: string) {
    if (
      disconnecting ||
      !window.confirm(`Disconnect ${accountName} from ClipGrid?`)
    )
      return;
    setDisconnecting(id);
    setDisconnectMessage(null);
    try {
      const result = await apiFetch<{ ok: boolean }>(
        `/api/accounts/${encodeURIComponent(id)}`,
        { method: "DELETE" },
      );
      if (!result.ok) throw new Error("Could not disconnect this account.");
      setDisconnectMessage({
        tone: "ok",
        text: `Disconnected ${accountName}.`,
      });
      retryAccounts();
    } catch (err) {
      setDisconnectMessage({
        tone: "error",
        text: errText(err, "Could not disconnect this account."),
      });
    } finally {
      setDisconnecting(null);
    }
  }

  const params = new URLSearchParams(window.location.search);
  const connectError = params.get("connect_error");
  const connected = params.get("connected");
  const name = params.get("name");

  useEffect(() => {
    if (
      window.location.hash === "#apps-title" &&
      status.status !== "loading" &&
      (!admin || ai.status !== "loading")
    ) {
      document.getElementById("apps-title")?.scrollIntoView();
    }
  }, [admin, status.status, ai.status]);

  return (
    <div className="page settings-page">
      <PageHeader
        title="Settings"
        subtitle={
          admin
            ? "Configure AI providers, social publishing credentials, webhooks, and updates."
            : "Manage publishing accounts and webhooks."
        }
      />

      {status.status === "loading" && (
        <p className="muted small">Loading settings...</p>
      )}
      {status.status === "error" && (
        <LoadError message={status.message} onRetry={retryStatus} />
      )}
      {admin && <SystemUpdateCard busy={busy} setBusy={setBusy} />}
      {admin && ai.status === "loading" && (
        <div className="card muted small">Loading AI settings…</div>
      )}
      {ai.status === "error" && (
        <LoadError message={ai.message} onRetry={retryAi} />
      )}
      {ai.status === "ready" && (
        <AiProviderCard
          state={ai.data}
          onChange={(next) => setAi({ status: "ready", data: next })}
        />
      )}

      <section className="card stack" aria-labelledby="apps-title">
        <div>
          <h2 id="apps-title" className="card-title">
            Connected Social Accounts
          </h2>
          <p className="platform-guide small">
            Connect up to {PLATFORM_ACCOUNT_LIMIT} accounts each for YouTube
            Shorts, Instagram Reels and TikTok.{" "}
            <a
              href="https://aashish-po.github.io/clip-grid/handbook/apps.html"
              target="_blank"
              rel="noreferrer"
            >
              Setup guide <ExternalLink size={12} aria-hidden="true" />
            </a>
          </p>
        </div>

        {disconnectMessage ? (
          <Notice message={disconnectMessage} />
        ) : connectError ? (
          <Notice
            message={{
              tone: "error",
              text: `Connection error: ${connectError}`,
            }}
          />
        ) : (
          connected &&
          Object.hasOwn(ALL_PLATFORM_LABEL, connected) && (
            <Notice
              message={{
                tone: "ok",
                text: `${ALL_PLATFORM_LABEL[connected]} connected${name ? `: ${name}` : "."}`,
              }}
            />
          )
        )}
        {accounts.status === "loading" && (
          <p className="muted small">Loading accounts...</p>
        )}
        {accounts.status === "error" && (
          <LoadError message={accounts.message} onRetry={retryAccounts} />
        )}
        {admin && apps.status === "loading" && (
          <p className="muted small">Loading app settings...</p>
        )}
        {apps.status === "error" && (
          <LoadError message={apps.message} onRetry={retryApps} />
        )}
        {status.status === "ready" && (!admin || apps.status !== "loading") && (
          <div className="platform-grid">
            {[
              ...Object.keys(PLATFORM_LABEL),
              ...Object.keys(OPTIONAL_PLATFORM_LABEL).filter(
                (p) =>
                  (apps.status === "ready" && Boolean(apps.data[p])) ||
                  Boolean(status.data.connect?.[p]) ||
                  (accounts.status === "ready" &&
                    accounts.data.some((a) => a.platform === p)),
              ),
            ].map((platform) => {
              const info =
                apps.status === "ready" ? apps.data[platform] : undefined;
              return (
                <PlatformCard
                  key={platform}
                  platform={platform}
                  disconnecting={disconnecting}
                  onDisconnect={disconnect}
                  accounts={
                    accounts.status === "ready"
                      ? accounts.data.filter((a) => a.platform === platform)
                      : undefined
                  }
                  info={info}
                  ready={
                    info
                      ? info.ready && (platform !== "instagram" || info.https)
                      : !!status.data.connect?.[platform]
                  }
                  onSaved={(p, patch) =>
                    setApps((prev) =>
                      prev.status === "ready"
                        ? {
                            status: "ready",
                            data: {
                              ...prev.data,
                              [p]: { ...prev.data[p], ...patch },
                            },
                          }
                        : prev,
                    )
                  }
                />
              );
            })}
          </div>
        )}
      </section>

      <WebhookCard />
      <ApiKeysCard />
      {admin && <SourceCookiesCard />}
      {admin && <LocalAppCard busy={busy} setBusy={setBusy} />}
    </div>
  );
}
