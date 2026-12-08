export interface ModelRatePerMillion {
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
  'gpt-4o': { inputUsd: 2.5, outputUsd: 10.0, cachedMultiplier: 0.5 },
  'gpt-4o-mini': { inputUsd: 0.15, outputUsd: 0.6, cachedMultiplier: 0.5 },
  'gpt-4.1': { inputUsd: 2.0, outputUsd: 8.0, cachedMultiplier: 0.25 },
  'gpt-4.1-mini': { inputUsd: 0.4, outputUsd: 1.6, cachedMultiplier: 0.25 },
  'o4-mini': { inputUsd: 1.1, outputUsd: 4.4, cachedMultiplier: 0.25 },

  // Anthropic
  'claude-sonnet-4-6': { inputUsd: 3.0, outputUsd: 15.0, cachedMultiplier: 0.1 },
  'claude-opus-4-6': { inputUsd: 15.0, outputUsd: 75.0, cachedMultiplier: 0.1 },
  'claude-haiku-4-5': { inputUsd: 0.8, outputUsd: 4.0, cachedMultiplier: 0.1 },

  // Google Gemini
  'gemini-2.5-pro': { inputUsd: 1.25, outputUsd: 10.0, cachedMultiplier: 0.25 },
  'gemini-2.5-flash': { inputUsd: 0.15, outputUsd: 0.6, cachedMultiplier: 0.25 },
  'gemini-2.0-flash': { inputUsd: 0.1, outputUsd: 0.4, cachedMultiplier: 0.25 },
};

const LOCAL_PROVIDERS = new Set(['ollama', 'lmstudio']);

function normalizeModelKey(modelId: string): string {
  return modelId
    .toLowerCase()
    .trim()
    .replace(/^(openai|anthropic|google)\//, '') // Strip OpenRouter/relay vendor prefixes
    .replace(/-\d{8}$/, ''); // Strip trailing YYYYMMDD snapshot tags
}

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
      normalized.startsWith(prefix)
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

export function formatUsd(amount: number | null): string {
  if (amount === null) return '—';
  if (amount === 0) return '$0.00';
  if (amount < 0.01) return '<$0.01';
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}