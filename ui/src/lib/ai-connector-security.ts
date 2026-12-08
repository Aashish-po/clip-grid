/**
 * Client-side validation schemas for AI provider settings.
 *
 * Mirrors the backend PATCH-safe semantics: empty or omitted `apiKey`
 * preserves the existing encrypted key. These schemas validate user input
 * before it is sent to /api/ai (PUT/PATCH), /api/ai/models, or /api/ai/test.
 *
 * SSRF protection (DNS pinning, private IP blocking, redirect prevention)
 * is enforced exclusively on the server side in app/ai_security.py — browsers
 * cannot perform DNS resolution or control socket connections.
 */

import { z } from 'zod';

export const AIProviderIdSchema = z.enum([
  'openai',
  'anthropic',
  'google',
  'custom',
  'ollama',
  'lmstudio',
]);

export const AIProtocolSchema = z.enum([
  'openai-chat-completions',
  'openai-responses',
  'anthropic-messages',
]);

/**
 * Explicit per-task model routing. Prevents fragile "first-in-list" defaults
 * where heavy reasoning workloads accidentally run on small/fast models.
 */
export const TaskModelRoutingSchema = z.object({
  scoring: z.string().min(1, 'Scoring model ID is required').max(128),
  captions: z.string().min(1, 'Captions model ID is required').max(128),
  chat: z.string().min(1, 'Chat model ID is required').max(128).optional(),
});

/**
 * Partial per-task fallback model map. Users can configure backups for only
 * critical tasks (e.g. scoring) while leaving others unset.
 */
export const TaskFallbackModelsSchema = z.object({
  scoring: z.string().min(1, 'Fallback model ID is required').max(128).optional(),
  captions: z.string().min(1, 'Fallback model ID is required').max(128).optional(),
  chat: z.string().min(1, 'Fallback model ID is required').max(128).optional(),
});

/**
 * Header allowlist for custom endpoints — prevents arbitrary header injection.
 */
export const AllowedHeaderKeySchema = z.enum([
  'Authorization',
  'x-api-key',
  'anthropic-version',
  'HTTP-Referer',
  'X-Title',
]);

export const CustomHeadersSchema = z
  .record(AllowedHeaderKeySchema, z.string().max(512))
  .optional();

function applyRoutingRefinements(
  data: {
    availableModels?: string[];
    taskRouting?: { scoring?: string; captions?: string; chat?: string };
    fallbackModels?: { scoring?: string; captions?: string; chat?: string };
  },
  ctx: z.RefinementCtx
) {
  const tasks = ['scoring', 'captions', 'chat'] as const;

  for (const task of tasks) {
    const primary = data.taskRouting?.[task];
    const backup = data.fallbackModels?.[task];

    if (primary && backup && primary === backup) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['fallbackModels', task],
        message: `Backup model for ${task} must differ from the primary model`,
      });
    }

    if (data.availableModels && backup && !data.availableModels.includes(backup)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['fallbackModels', task],
        message: `Backup model "${backup}" must be in the configured model list`,
      });
    }
  }
}

/**
 * Full configuration payload (used on creation or internal validation).
 */
export const AIProviderConfigSchema = z
  .object({
    provider: AIProviderIdSchema,
    protocol: AIProtocolSchema,
    baseUrl: z
      .string()
      .url('Base URL must be a valid URL')
      .refine((val) => val.startsWith('https://'), {
        message: 'Base URL must use HTTPS (TLS)',
      })
      .transform((val) => val.replace(/\/+$/, '')),
    apiKey: z.string().min(8, 'API key appears too short').max(512),
    availableModels: z
      .array(z.string().min(1).max(128))
      .min(1, 'At least one model must be configured')
      .max(100),
    taskRouting: TaskModelRoutingSchema,
    fallbackModels: TaskFallbackModelsSchema.optional(),
    customHeaders: CustomHeadersSchema,
  })
  .superRefine(applyRoutingRefinements);

/**
 * PATCH schema: Empty or omitted `apiKey` preserves the existing encrypted key.
 * Clients can update base_url or models without overwriting saved credentials.
 */
export const AIProviderPatchSchema = z
  .object({
    provider: AIProviderIdSchema.optional(),
    protocol: AIProtocolSchema.optional(),
    baseUrl: z.string().url().optional(),
    apiKey: z
      .string()
      .trim()
      .transform((val) => (val === '' ? undefined : val))
      .optional(),
    availableModels: z
      .array(z.string().min(1).max(128))
      .min(1, 'At least one model must be configured')
      .max(100)
      .optional(),
    taskRouting: TaskModelRoutingSchema.partial().optional(),
    fallbackModels: TaskFallbackModelsSchema.optional(),
    customHeaders: CustomHeadersSchema,
  })
  .superRefine(applyRoutingRefinements);

/**
 * Request body for POST /api/ai/models (model discovery).
 */
export const AIModelDiscoverySchema = z.object({
  provider: AIProviderIdSchema,
  protocol: AIProtocolSchema.optional(),
  key: z.string().optional(),
  baseUrl: z.string().url().optional(),
});

/**
 * Request body for POST /api/ai/test (connection probe).
 */
export const AIProbeSchema = z.object({});

export type AIProviderConfig = z.infer<typeof AIProviderConfigSchema>;
export type AIProviderPatch = z.infer<typeof AIProviderPatchSchema>;
export type AIModelDiscovery = z.infer<typeof AIModelDiscoverySchema>;
export type AIProbe = z.infer<typeof AIProbeSchema>;

/**
 * Validate a PATCH payload. Returns parsed data on success, throws ZodError
 * on failure. Callers should catch and convert to user-facing error messages.
 */
export function validateAiPatch(raw: unknown): AIProviderPatch {
  return AIProviderPatchSchema.parse(raw);
}

/**
 * Validate a full config payload. Returns parsed data on success.
 */
export function validateAiConfig(raw: unknown): AIProviderConfig {
  return AIProviderConfigSchema.parse(raw);
}

/**
 * Validate a model discovery request body.
 */
export function validateAiModelDiscovery(raw: unknown): AIModelDiscovery {
  return AIModelDiscoverySchema.parse(raw);
}

/**
 * Validate a probe request body (must be empty).
 */
export function validateAiProbe(raw: unknown): AIProbe {
  return AIProbeSchema.parse(raw);
}
