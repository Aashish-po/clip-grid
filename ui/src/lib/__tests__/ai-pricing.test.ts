import { describe, expect, it } from 'vitest';
import { estimateRowCostUsd, formatUsd } from '../ai-pricing';

describe('estimateRowCostUsd', () => {
  describe('standard hosted model pricing', () => {
    it('calculates uncached input and output token costs accurately', () => {
      // gpt-4o: $2.50 / 1M input, $10.00 / 1M output
      const cost = estimateRowCostUsd({
        provider: 'openai',
        modelId: 'gpt-4o',
        inputTokens: 400_000, // 0.4M * $2.50 = $1.00
        outputTokens: 150_000, // 0.15M * $10.00 = $1.50
        cachedTokens: 0,
      });

      expect(cost).toBeCloseTo(2.5, 6);
    });

    it('calculates costs across Anthropic and Google Gemini models', () => {
      // claude-sonnet-4-6: $3.00 / 1M input, $15.00 / 1M output
      const claudeCost = estimateRowCostUsd({
        provider: 'anthropic',
        modelId: 'claude-sonnet-4-6',
        inputTokens: 1_000_000,
        outputTokens: 200_000,
        cachedTokens: 0,
      });
      expect(claudeCost).toBeCloseTo(6.0, 6);

      // gemini-2.5-flash: $0.15 / 1M input, $0.60 / 1M output
      const geminiCost = estimateRowCostUsd({
        provider: 'google',
        modelId: 'gemini-2.5-flash',
        inputTokens: 2_000_000,
        outputTokens: 500_000,
        cachedTokens: 0,
      });
      expect(geminiCost).toBeCloseTo(0.6, 6);
    });
  });

  describe('cached token discounts', () => {
    it('applies model-specific cached multipliers (0.5x for OpenAI, 0.1x for Anthropic)', () => {
      // gpt-4o: $2.50 / 1M input, cachedMultiplier = 0.5 ($1.25 / 1M)
      // 1,000,000 total input = 200,000 uncached ($0.50) + 800,000 cached ($1.00) = $1.50
      const openaiCached = estimateRowCostUsd({
        provider: 'openai',
        modelId: 'gpt-4o',
        inputTokens: 1_000_000,
        outputTokens: 0,
        cachedTokens: 800_000,
      });
      expect(openaiCached).toBeCloseTo(1.5, 6);

      // claude-sonnet-4-6: $3.00 / 1M input, cachedMultiplier = 0.1 ($0.30 / 1M)
      // 1,000,000 total input = 0 uncached + 1,000,000 cached ($0.30)
      const anthropicCached = estimateRowCostUsd({
        provider: 'anthropic',
        modelId: 'claude-sonnet-4-6',
        inputTokens: 1_000_000,
        outputTokens: 0,
        cachedTokens: 1_000_000,
      });
      expect(anthropicCached).toBeCloseTo(0.3, 6);
    });

    it('clamps uncached input tokens at 0 if cachedTokens exceeds inputTokens', () => {
      const cost = estimateRowCostUsd({
        provider: 'gemini',
        modelId: 'gemini-2.5-pro',
        inputTokens: 100_000,
        outputTokens: 0,
        cachedTokens: 150_000, // Malformed telemetry guard
      });

      // Uncached clamped to 0; 150k * $1.25/1M * 0.25 = $0.046875
      expect(cost).toBeCloseTo(0.046875, 6);
    });
  });

  describe('local provider $0.00 handling', () => {
    it.each(['ollama', 'lmstudio', 'OLLAMA', ' LMStudio '])(
      'returns exactly 0 for local provider "%s" regardless of model ID or token count',
      (provider) => {
        const cost = estimateRowCostUsd({
          provider,
          modelId: 'qwen2.5-coder-7b-instruct',
          inputTokens: 5_000_000,
          outputTokens: 1_200_000,
          cachedTokens: 500_000,
        });

        expect(cost).toBe(0);
      }
    );
  });

  describe('model ID normalization & prefix matching', () => {
    it('strips vendor prefixes (openai/, anthropic/, google/) from relay model IDs', () => {
      const cost = estimateRowCostUsd({
        provider: 'custom',
        modelId: 'openai/gpt-4o-mini',
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // gpt-4o-mini: $0.15 + $0.60 = $0.75
      expect(cost).toBeCloseTo(0.75, 6);
    });

    it('strips trailing -YYYYMMDD date snapshot suffixes', () => {
      const cost = estimateRowCostUsd({
        provider: 'anthropic',
        modelId: 'claude-haiku-4-5-20251001',
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // claude-haiku-4-5: $0.80 + $4.00 = $4.80
      expect(cost).toBeCloseTo(4.8, 6);
    });

    it('matches versioned suffixes via prefix fallback (e.g., gemini-2.5-flash-preview)', () => {
      const cost = estimateRowCostUsd({
        provider: 'google',
        modelId: 'gemini-2.5-flash-preview-05-20',
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // gemini-2.5-flash: $0.15 + $0.60 = $0.75
      expect(cost).toBeCloseTo(0.75, 6);
    });
  });

  describe('unknown model fallbacks', () => {
    it('returns null for unrecognized custom or fine-tuned models on hosted providers', () => {
      const cost = estimateRowCostUsd({
        provider: 'custom',
        modelId: 'ft:my-org:custom-clip-scorer-v2',
        inputTokens: 250_000,
        outputTokens: 50_000,
        cachedTokens: 0,
      });

      expect(cost).toBeNull();
    });
  });
});

describe('formatUsd', () => {
  it('formats null as an em-dash placeholder', () => {
    expect(formatUsd(null)).toBe('—');
  });

  it('formats zero exactly as $0.00', () => {
    expect(formatUsd(0)).toBe('$0.00');
  });

  it('formats non-zero sub-cent amounts as <$0.01', () => {
    expect(formatUsd(0.0001)).toBe('<$0.01');
    expect(formatUsd(0.0099)).toBe('<$0.01');
  });

  it('formats standard dollar amounts with two decimal places and thousands separators', () => {
    expect(formatUsd(0.01)).toBe('$0.01');
    expect(formatUsd(4.256)).toBe('$4.26');
    expect(formatUsd(1284.5)).toBe('$1,284.50');
  });
});