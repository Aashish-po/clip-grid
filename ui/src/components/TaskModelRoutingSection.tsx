import React, { useMemo } from 'react';
import { AIProviderPatchSchema } from '../lib/ai-connector-security';

export type AITaskKey = 'scoring' | 'captions' | 'chat';

export interface TaskRoutingMap {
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
    key: 'scoring',
    label: 'Clip Scoring & Hook Detection',
    description: 'Evaluates transcript segments for viral potential and retention hooks.',
    required: true,
  },
  {
    key: 'captions',
    label: 'Caption & Title Generation',
    description: 'Generates 9:16 hook overlays, descriptions, and platform metadata.',
    required: true,
  },
  {
    key: 'chat',
    label: 'Interactive Assistant & Refinements',
    description: 'Handles ad-hoc prompt edits and clip script rewrites.',
    required: false,
  },
];

export interface TaskModelRoutingSectionProps {
  availableModels: string[];
  taskRouting: TaskRoutingMap;
  fallbackModels: TaskRoutingMap;
  onChangeTaskRouting: (next: TaskRoutingMap) => void;
  onChangeFallbackModels: (next: TaskRoutingMap) => void;
  disabled?: boolean;
}

export const TaskModelRoutingSection: React.FC<TaskModelRoutingSectionProps> = ({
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
        const pathKey = issue.path.join('.');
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
            Bind explicit models to each pipeline stage. If a primary model hits rate limits
            (429) or upstream errors (5xx), requests automatically fail over to its backup.
          </p>
        </div>
        <span className="shrink-0 rounded-md border border-zinc-700 bg-zinc-800/80 px-2 py-1 text-[11px] font-medium text-zinc-300">
          Circuit Breaker Active
        </span>
      </div>

      {!hasModels ? (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-300">
          Add or discover at least one model above before assigning per-task routes.
        </div>
      ) : (
        <div className="divide-y divide-zinc-800/80">
          {TASK_DEFINITIONS.map((task) => {
            const primaryVal = taskRouting[task.key] ?? '';
            const fallbackVal = fallbackModels[task.key] ?? '';

            const primaryError = fieldErrors[`taskRouting.${task.key}`];
            const fallbackError = fieldErrors[`fallbackModels.${task.key}`];

            // Exclude the currently selected primary model from backup dropdown options
            const backupOptions = availableModels.filter((m) => m !== primaryVal);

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
                    onChange={(e) => handlePrimaryChange(task.key, e.target.value)}
                    aria-invalid={Boolean(primaryError)}
                    className={`h-9 w-full rounded-lg border bg-zinc-950 px-3 py-2 text-xs text-zinc-100 outline-none transition focus:ring-2 ${
                      primaryError
                        ? 'border-red-500/70 focus:ring-red-500/30'
                        : 'border-zinc-700 focus:border-indigo-500 focus:ring-indigo-500/30'
                    } disabled:cursor-not-allowed disabled:opacity-50`}
                  >
                    <option value="">
                      {task.required ? 'Select primary model...' : 'Inherit default / unset'}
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
                    disabled={disabled || !primaryVal || backupOptions.length === 0}
                    onChange={(e) => handleFallbackChange(task.key, e.target.value)}
                    aria-invalid={Boolean(fallbackError)}
                    className={`h-9 w-full rounded-lg border bg-zinc-950 px-3 py-2 text-xs text-zinc-100 outline-none transition focus:ring-2 ${
                      fallbackError
                        ? 'border-red-500/70 focus:ring-red-500/30'
                        : 'border-zinc-700 focus:border-indigo-500 focus:ring-indigo-500/30'
                    } disabled:cursor-not-allowed disabled:opacity-50`}
                  >
                    <option value="">
                      {!primaryVal
                        ? 'Select primary model first'
                        : backupOptions.length === 0
                          ? 'Add another model for failover'
                          : 'None (no automatic failover)'}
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
