import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, MouseEvent } from "react";
import {
  Check,
  ChevronDown,
  Copy,
  Settings as SettingsIcon,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import { PageHeader } from "../components/ui";
import {
  TaskModelRoutingSection,
  type TaskRoutingMap,
} from "../components/TaskModelRoutingSection";
import { AIUsageSummaryCard } from "../components/AIUsageSummaryCard";
import "../styles/settings.css";

/*------------------------------------------------------------------ types
   Shapes mirror app/server.py: GET/PUT /api/ai, POST /api/ai/models,
   POST /api/ai/test, GET/PUT /api/apps.*/

interface AiProviderOption {
  id: string;
  label: string;
  /** Example/default model for the provider (a string, despite the name). */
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

// Mirrors app/ai.py NO_KEY and app/accounts.py PLATFORM_NAMES.
const NO_KEY = new Set(["ollama", "lmstudio", "custom"]);
const PLATFORM_LABEL: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
};

const PLATFORM_SETUP: Record<
  string,
  {
    description: string;
    consoleUrl: string;
    consoleName: string;
    steps: string[];
    guide?: string;
    accessNote?: string;
  }
> = {
  youtube: {
    description: "Post clips to your channel as Shorts.",
    consoleUrl: "https://console.cloud.google.com/apis/credentials",
    consoleName: "Google Cloud",
    steps: [
      "Create a project and enable YouTube Data API v3.",
      "Create an OAuth client ID for a Web application.",
      "Add the redirect address below under Authorised redirect URIs.",
      "Paste the client ID and client secret here.",
    ],
  },
  instagram: {
    description:
      "Post clips as Reels. Needs a Creator or Business account linked to a Facebook Page.",
    consoleUrl: "https://developers.facebook.com/apps",
    consoleName: "Meta for Developers",
    guide: "To let people connect Instagram, register this server once with",
    steps: [
      "Create a Business app with the Manage messaging & content on Instagram use case.",
      "Under Facebook Login for Business → Configurations, create a User access token configuration with instagram_basic, instagram_content_publish, pages_read_engagement, and pages_show_list (needed to find linked Pages).",
      "Under Facebook Login for Business → Settings, add the redirect address below as a valid OAuth redirect URI.",
      "Paste your app ID, app secret, and configuration ID here.",
    ],
    accessNote:
      "Leave the Meta app in Development mode until Meta approves it. While it is in Development mode, only people with a role on the app can connect. Switch the app to Live in Meta for Developers after approval.",
  },
  tiktok: {
    description: "Publish clips to your TikTok account.",
    consoleUrl: "https://developers.tiktok.com/apps",
    consoleName: "TikTok for Developers",
    steps: [
      "Create an app in TikTok for Developers.",
      "Add Login Kit and Content Posting API to your app.",
      "Register the redirect address below in your app settings.",
      "Paste your client key and client secret here.",
    ],
  },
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
  const normalized = detail.toLowerCase();
  if (
    normalized.includes("client_not_allowed") ||
    normalized.includes("third-party chat") ||
    normalized.includes("third-party clients") ||
    normalized.includes("第三方聊天客户端")
  ) {
    return "This provider blocks direct API requests from third-party apps like ClipGrid. Use an endpoint that allows direct API access; changing the protocol cannot override the provider’s access rules.";
  }
  if (normalized.includes("chat_completions_disabled")) {
    return "This endpoint has disabled Chat Completions. Choose OpenAI Responses only if this endpoint supports it, then try again.";
  }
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

  // Per-task model routing + fallback models
  const [taskRouting, setTaskRouting] = useState<TaskRoutingMap>(
    state.task_routing ?? {},
  );
  const [fallbackModels, setFallbackModels] = useState<TaskRoutingMap>(
    state.fallback_models ?? {},
  );
  // Refresh key for AIUsageSummaryCard
  const [usageRefreshKey, setUsageRefreshKey] = useState<number>(0);

  const savedForThis = provider === state.provider;
  const keyOnFile = savedForThis && state.has_key;
  const needsKey = !NO_KEY.has(provider);
  const protocolOption = state.protocols?.find((p) => p.id === protocol);
  const keyHelp = keyOnFile
    ? "Leave blank to keep the saved key."
    : needsKey
      ? "Required to connect. Stored locally in data/ai.json."
      : "Only needed if your custom endpoint requires authentication. Stored locally in data/ai.json.";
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
  const baseErrorText = baseMissing
    ? "Enter a base URL for this provider."
    : "Use HTTPS for remote endpoints. HTTP is allowed only for localhost or a loopback IP.";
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
      focusBaseUrlError();
      return false;
    }
    return true;
  };

  const focusBaseUrlError = () => {
    setBaseTouched(true);
    setTimeout(() => document.getElementById("ai-base-url")?.focus(), 0);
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
    if (await save()) setMessage({ tone: "ok", text: "Provider saved." });
    setBusy(null);
  };

  // Save first, then test the saved config. POST /api/ai/test with an empty
  // body tests what is actually stored.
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
                text: `Connection works. Model: ${result.model || "default"}.`,
              }
            : {
                tone: "error",
                text:
                  result.error ||
                  "Saved, but the provider didn't confirm the connection.",
              },
        );
        setConnectionVerified(result.ok && result.ok_result);

        // Re-fetch /api/ai/usage so the probe call's tokens & latency appear immediately
        setUsageRefreshKey((prev) => prev + 1);
      } catch (err: unknown) {
        setMessage({
          tone: "error",
          text: `Saved, but ${aiProviderErrorText(err, "the test failed")}`,
        });
        setConnectionVerified(false);
      }
    }
    setBusy(null);
  };

  const handleFetchModels = async () => {
    if (!canAttemptFetch) return;
    if (baseInvalid) {
      focusBaseUrlError();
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
          ? { tone: "ok", text: `Found ${list.length} models.` }
          : { tone: "error", text: "The provider returned no models." },
      );
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: aiProviderErrorText(err, "Couldn’t fetch models"),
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
      <div className="row between wrap">
        <div>
          <h2 id="ai-title" className="card-title">
            AI provider
          </h2>
          <p className="muted small">
            Connect the service ClipGrid uses for clip scoring and captions.
          </p>
        </div>
        <div className="status-line">
          <span
            className={`chip${connectionVerified ? " ok" : ""}`}
            aria-label={
              connectionVerified
                ? "Connection verified"
                : state.ready
                  ? "Settings saved, not tested"
                  : "Not configured"
            }
          >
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
        <div className="ai-section-heading">
          <h3>Connection</h3>
          <p>
            Choose a built-in provider or enter a custom endpoint. For custom
            endpoints, confirm the provider allows third-party API access.
          </p>
        </div>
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
              Select a built-in service or choose Custom API endpoint.
            </span>
          </div>

          {provider === "custom" && supportsApiProtocols && (
            <div className="field">
              <label htmlFor="ai-protocol">API protocol</label>
              <select
                id="ai-protocol"
                className="input"
                value={protocol}
                aria-describedby="ai-protocol-help"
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
              <span id="ai-protocol-help" className="field-hint">
                Choose the API format supported by your endpoint.
              </span>
            </div>
          )}

          {(needsKey || provider === "custom") && (
            <div className="field">
              <label htmlFor="ai-key">
                API key{needsKey ? "" : " (optional)"}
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
                aria-describedby={
                  keyError ? "ai-key-help ai-key-error" : "ai-key-help"
                }
                onChange={(e) => {
                  setKey(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setKeyTouched(true)}
                placeholder={
                  keyOnFile
                    ? `Saved (ends in ${state.key_hint})`
                    : "Paste your API key"
                }
              />
              <span id="ai-key-help" className="field-hint">
                {keyHelp}
              </span>
              {keyError && (
                <span id="ai-key-error" className="field-hint error">
                  Enter an API key before saving this provider.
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
                aria-describedby={
                  baseError
                    ? "ai-base-url-help ai-base-url-error"
                    : "ai-base-url-help"
                }
                onChange={(e) => {
                  setBaseUrl(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setBaseTouched(true)}
                placeholder={
                  provider === "custom"
                    ? (protocolOption?.base_url_example ??
                      "https://api.example.com/v1")
                    : "https://your-host/openai/deployments/your-model"
                }
              />
              <span
                id="ai-base-url-help"
                className="field-hint"
                aria-live="polite"
              >
                {provider === "custom"
                  ? (protocolOption?.base_url_hint ??
                    "Use the API base URL. ClipGrid adds /models when fetching models and /chat/completions when using the model.")
                  : "OpenAI-compatible endpoint."}
              </span>
              {baseError && (
                <span
                  id="ai-base-url-error"
                  className="field-hint error"
                  role="alert"
                >
                  {baseErrorText}
                </span>
              )}
            </div>
          )}
        </div>

        {provider === "custom" && (
          <aside className="ai-endpoint-note">
            <strong>Data sent to this endpoint</strong>
            <p>
              ClipGrid’s server sends prompts and clip data to this service;
              your browser does not contact the provider directly. Use HTTPS for
              remote endpoints. Some services also restrict API access to
              approved clients, which changing the protocol cannot bypass.
            </p>
          </aside>
        )}

        <div className="ai-models-section">
          <div className="ai-section-heading">
            <h3>Models</h3>
            <p>Choose which model ClipGrid should use.</p>
          </div>
          <div className="field">
            <label htmlFor="ai-models">
              Model IDs{provider === "ollama" ? " (optional)" : ""}
            </label>
            <div className="row ai-model-input">
              <input
                id="ai-models"
                ref={modelInputRef}
                className="input"
                type="text"
                spellCheck={false}
                value={models}
                required={provider !== "ollama"}
                aria-invalid={modelsError}
                aria-describedby={
                  modelsError
                    ? "ai-models-help ai-models-error"
                    : "ai-models-help"
                }
                onChange={(e) => {
                  setModels(e.target.value);
                  setConnectionVerified(false);
                }}
                onBlur={() => setModelsTouched(true)}
                placeholder="model-a, model-b"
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
            <span id="ai-models-help" className="field-hint">
              {modelsMissing
                ? "Enter at least one model ID, or fetch the list from your provider."
                : "Enter comma-separated model IDs, or fetch the list from your provider. The first model is used by default."}
            </span>
            {modelsError && (
              <span id="ai-models-error" className="field-hint error">
                Add a model before saving this provider.
              </span>
            )}
          </div>

          {fetched.length > 0 && (
            <div className="subcard">
              <div className="row between wrap">
                <span className="field-label">Available models</span>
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
              {matches.length > visible.length && (
                <span className="field-hint">
                  Showing {visible.length} of {matches.length}. Type to narrow
                  the list.
                </span>
              )}
            </div>
          )}
        </div>

        <Notice message={message} />

        <div className="row end wrap">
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

function PlatformCard({
  platform,
  info,
  onSaved,
}: {
  platform: string;
  info: AppInfo;
  onSaved: (platform: string, patch: Partial<AppInfo>) => void;
}) {
  const label = PLATFORM_LABEL[platform] ?? platform;
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [loginConfigId, setLoginConfigId] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const setup = PLATFORM_SETUP[platform];

  const canSave =
    clientId.trim() !== "" &&
    secret.trim() !== "" &&
    (platform !== "instagram" ||
      loginConfigId.trim() !== "" ||
      Boolean(info.login_config_id_hint)) &&
    !busy;

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!canSave) return;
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
      onSaved(platform, res[platform] ?? { ready: true });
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
    try {
      await navigator.clipboard.writeText(info.redirect);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setMessage({
        tone: "error",
        text: "Couldn’t copy. Select the address and copy it manually.",
      });
    }
  };

  return (
    <article className={`subcard platform-card${expanded ? " expanded" : ""}`}>
      <header className="platform-header">
        <div
          className={`platform-logo ${platform}`}
          aria-label={`${label} logo`}
          role="img"
        >
          {platform === "youtube" && (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path
                fill="var(--brand-youtube)"
                d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.6 12 3.6 12 3.6s-7.5 0-9.4.5A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12a31 31 0 0 0 .5 5.8 3 3 0 0 0 2.1 2.1c1.9.5 9.4.5 9.4.5s7.5 0 9.4-.5a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12a31 31 0 0 0-.5-5.8Z"
              />
              <path
                fill="var(--text-primary)"
                d="m9.6 15.6 6.2-3.6-6.2-3.6v7.2Z"
              />
            </svg>
          )}
          {platform === "instagram" && (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect
                x="3"
                y="3"
                width="18"
                height="18"
                rx="5"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              />
              <circle
                cx="12"
                cy="12"
                r="4"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              />
              <circle cx="18" cy="6" r="1.2" fill="currentColor" />
            </svg>
          )}
          {platform === "tiktok" && (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path
                fill="var(--brand-tiktok-cyan)"
                transform="translate(-.55 .3)"
                d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.73 4.17 1.1 1.1 2.65 1.59 4.17 1.75v4.03c-1.42-.05-2.9-.35-4.2-.96-.57-.26-1.1-.6-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.8-1.36 3.94-1.32 1.93-3.63 3.18-5.97 3.22-1.44.08-2.88-.31-4.11-1.04-2.04-1.22-3.47-3.46-3.69-5.84-.02-.5-.03-1-.01-1.5.19-2.04 1.2-4.01 2.84-5.24 1.86-1.39 4.35-2.01 6.63-1.61.02 1.48-.04 2.96-.04 4.44-.99-.32-2.09-.23-3.01.25-.67.35-1.18.96-1.46 1.66-.24.59-.17 1.25-.16 1.87.25 1.72 1.91 3.16 3.66 3.02 1.16-.01 2.27-.7 2.87-1.69.19-.33.4-.68.41-1.07.1-1.78.06-3.56.07-5.34.01-4.02-.01-8.05.01-12.07z"
              />
              <path
                fill="var(--brand-tiktok-red)"
                transform="translate(.55 -.2)"
                d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.73 4.17 1.1 1.1 2.65 1.59 4.17 1.75v4.03c-1.42-.05-2.9-.35-4.2-.96-.57-.26-1.1-.6-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.8-1.36 3.94-1.32 1.93-3.63 3.18-5.97 3.22-1.44.08-2.88-.31-4.11-1.04-2.04-1.22-3.47-3.46-3.69-5.84-.02-.5-.03-1-.01-1.5.19-2.04 1.2-4.01 2.84-5.24 1.86-1.39 4.35-2.01 6.63-1.61.02 1.48-.04 2.96-.04 4.44-.99-.32-2.09-.23-3.01.25-.67.35-1.18.96-1.46 1.66-.24.59-.17 1.25-.16 1.87.25 1.72 1.91 3.16 3.66 3.02 1.16-.01 2.27-.7 2.87-1.69.19-.33.4-.68.41-1.07.1-1.78.06-3.56.07-5.34.01-4.02-.01-8.05.01-12.07z"
              />
              <path
                fill="var(--text-primary)"
                d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.73 4.17 1.1 1.1 2.65 1.59 4.17 1.75v4.03c-1.42-.05-2.9-.35-4.2-.96-.57-.26-1.1-.6-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.8-1.36 3.94-1.32 1.93-3.63 3.18-5.97 3.22-1.44.08-2.88-.31-4.11-1.04-2.04-1.22-3.47-3.46-3.69-5.84-.02-.5-.03-1-.01-1.5.19-2.04 1.2-4.01 2.84-5.24 1.86-1.39 4.35-2.01 6.63-1.61.02 1.48-.04 2.96-.04 4.44-.99-.32-2.09-.23-3.01.25-.67.35-1.18.96-1.46 1.66-.24.59-.17 1.25-.16 1.87.25 1.72 1.91 3.16 3.66 3.02 1.16-.01 2.27-.7 2.87-1.69.19-.33.4-.68.41-1.07.1-1.78.06-3.56.07-5.34.01-4.02-.01-8.05.01-12.07z"
              />
            </svg>
          )}
        </div>
        <div className="platform-heading">
          <div className="platform-title-row">
            <h3 className="card-title">{label}</h3>
            <span className={`chip${info.ready ? " ok" : ""}`}>
              {info.ready ? "Credentials saved" : "Not set up"}
            </span>
          </div>
          <p className="muted small">
            {setup?.description ?? `Connect your ${label} account.`}
          </p>
        </div>
        <button
          type="button"
          className="platform-toggle"
          aria-expanded={expanded}
          aria-controls={`${platform}-setup`}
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
      </header>

      <div
        className="platform-setup"
        id={`${platform}-setup`}
        hidden={!expanded}
      >
        <p className="platform-guide">
          {setup?.guide ??
            `To let people connect ${label}, register this server once with `}
          {setup && (
            <a href={setup.consoleUrl} target="_blank" rel="noreferrer">
              {setup.consoleName}
            </a>
          )}
          . It takes about five minutes.
        </p>
        <ol className="platform-steps">
          {(
            setup?.steps ?? [
              `Create an app in the ${label} developer portal.`,
              "Configure OAuth for your app.",
              "Add the redirect address below.",
              "Enter your app credentials here.",
            ]
          ).map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>

        {platform === "instagram" && !info.https && (
          <div className="platform-https-warning" role="note">
            Instagram requires an HTTPS redirect address. Put ClipGrid on an
            HTTPS domain or tunnel, then set <code>CLIPGRID_PUBLIC_URL</code>{" "}
            before connecting.
          </div>
        )}

        {setup?.accessNote && (
          <div className="platform-access-note">
            <strong>Open to all users</strong>
            <p>{setup.accessNote}</p>
            <span className="field-hint">
              This access setting is managed in Meta for Developers, not in
              ClipGrid.
            </span>
          </div>
        )}

        <div className="field">
          <span className="field-label">Authorised redirect URI</span>
          <div className="code-line">
            <code title={info.redirect}>{info.redirect}</code>
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={() => void copyRedirect()}
            >
              {copied ? (
                <Check size={15} aria-hidden="true" />
              ) : (
                <Copy size={15} aria-hidden="true" />
              )}
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
          <span className="field-hint">
            Add this exact address in the developer console. 127.0.0.1 and
            localhost are different.
          </span>
        </div>

        <form className="stack" onSubmit={(e) => void handleSave(e)} noValidate>
          <div
            className={`platform-fields${platform === "instagram" ? " instagram" : ""}`}
          >
            <div className="field">
              <label htmlFor={`${platform}-id`}>{info.id_label}</label>
              <input
                id={`${platform}-id`}
                className="input"
                type="text"
                autoComplete="off"
                spellCheck={false}
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                placeholder={
                  info.ready ? "Saved. Enter a new value to replace." : ""
                }
              />
              {info.id_hint && (
                <span className="field-hint">{info.id_hint}</span>
              )}
            </div>
            <div className="field">
              <label htmlFor={`${platform}-secret`}>{info.secret_label}</label>
              <input
                id={`${platform}-secret`}
                className="input"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                placeholder={
                  info.ready ? "Saved. Enter a new value to replace." : ""
                }
              />
            </div>
            {platform === "instagram" && (
              <div className="field">
                <label htmlFor={`${platform}-login-config-id`}>
                  Login configuration ID (Facebook Login for Business)
                </label>
                <input
                  id={`${platform}-login-config-id`}
                  className="input"
                  type="text"
                  inputMode="numeric"
                  autoComplete="off"
                  spellCheck={false}
                  value={loginConfigId}
                  onChange={(e) => setLoginConfigId(e.target.value)}
                  placeholder={
                    info.login_config_id_hint
                      ? "Saved. Enter a new value to replace."
                      : ""
                  }
                />
                <span className="field-hint">
                  Facebook Login for Business → Configurations
                  {info.login_config_id_hint
                    ? ` · Saved ID: ${info.login_config_id_hint}`
                    : ""}
                </span>
              </div>
            )}
          </div>

          <Notice message={message} />

          <div className="row end wrap">
            {info.ready ? (
              platform === "instagram" && !info.https ? (
                <button type="button" className="btn-secondary" disabled>
                  HTTPS required to connect
                </button>
              ) : (
                <a className="btn-secondary" href={`/oauth/${platform}/start`}>
                  Connect {label}
                </a>
              )
            ) : (
              <button type="button" className="btn-secondary" disabled>
                Save credentials to connect
              </button>
            )}
            <button type="submit" className="btn-primary" disabled={!canSave}>
              {busy ? "Saving…" : "Save credentials"}
            </button>
          </div>
        </form>
      </div>
    </article>
  );
}

/*---------------------------------------------------------------- webhook*/

function WebhookCard() {
  // NOTE: no backend route saves webhook config yet (only /api/webhooks/test),
  // so this is local state until a save endpoint exists.
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState<string[]>(["clip.created"]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  const valid = isHttpUrl(url);
  const showInvalid = url.trim() !== "" && !valid;
  const canTest = valid && events.length > 0 && !busy;

  const toggle = (ev: string) =>
    setEvents((prev) =>
      prev.includes(ev) ? prev.filter((x) => x !== ev) : [...prev, ev],
    );

  const handleTest = async () => {
    if (!canTest) return;
    setBusy(true);
    setMessage(null);
    try {
      await apiFetch("/api/webhooks/test", {
        method: "POST",
        body: JSON.stringify({ url: url.trim(), events }),
      });
      setMessage({ tone: "ok", text: `Test payload sent to ${url.trim()}.` });
    } catch (err: unknown) {
      setMessage({ tone: "error", text: errText(err, "Webhook test failed") });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack" aria-labelledby="webhook-title">
      <div>
        <h2 id="webhook-title" className="card-title">
          Webhook triggers
        </h2>
        <p className="muted small">
          Get notified at your own endpoint when clips are created or jobs
          finish.
        </p>
      </div>

      <div className="form-grid">
        <div className="field">
          <label htmlFor="webhook-url">Webhook URL</label>
          <input
            id="webhook-url"
            className="input"
            type="url"
            inputMode="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://example.com/webhook"
            aria-invalid={showInvalid}
          />
          {showInvalid && (
            <span className="field-error">Enter a full http(s) address.</span>
          )}
        </div>

        <div className="field">
          <span className="field-label">Events</span>
          <div className="chip-list">
            {WEBHOOK_EVENTS.map((ev) => {
              const selected = events.includes(ev);
              return (
                <button
                  key={ev}
                  type="button"
                  className={`chip${selected ? " selected" : ""}`}
                  aria-pressed={selected}
                  onClick={() => toggle(ev)}
                >
                  {ev}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      <Notice message={message} />

      <div className="row end wrap">
        <button
          type="button"
          className="btn-secondary"
          onClick={() => {
            setUrl("");
            setEvents(["clip.created"]);
            setMessage(null);
          }}
        >
          Reset
        </button>
        <button
          type="button"
          className="btn-primary"
          disabled={!canTest}
          onClick={() => void handleTest()}
        >
          {busy ? "Testing…" : "Test webhook"}
        </button>
      </div>
    </section>
  );
}

function LocalAppCard() {
  const [busy, setBusy] = useState<"shortcut" | "quit" | null>(null);
  const [message, setMessage] = useState<Message>(null);

  const createShortcut = async () => {
    setBusy("shortcut");
    setMessage(null);
    try {
      const result = await apiFetch<{ made: string[] }>("/api/app/launch", {
        method: "POST",
      });
      setMessage({
        tone: "ok",
        text: `Shortcut created: ${result.made.join(", ")}`,
      });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Couldn’t create the shortcut"),
      });
    } finally {
      setBusy(null);
    }
  };

  const closeApp = async () => {
    if (
      !window.confirm(
        "Close ClipGrid on this computer? Active recordings and jobs must finish first.",
      )
    ) {
      return;
    }
    setBusy("quit");
    setMessage(null);
    try {
      await apiFetch<{ ok: boolean }>("/api/app/quit", { method: "POST" });
      setMessage({ tone: "ok", text: "ClipGrid is closing." });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Couldn’t close ClipGrid"),
      });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="card stack" aria-labelledby="local-app-title">
      <div>
        <h2 id="local-app-title" className="card-title">
          This computer
        </h2>
        <p className="muted small">
          Create a shortcut to open ClipGrid like an app, or close it when
          recordings and jobs are idle. These actions are available only on a
          local, single-user install.
        </p>
      </div>

      <Notice message={message} />

      <div className="row end wrap">
        <button
          type="button"
          className="btn-secondary"
          disabled={busy !== null}
          onClick={() => void createShortcut()}
        >
          {busy === "shortcut" ? "Creating…" : "Create shortcut"}
        </button>
        <button
          type="button"
          className="btn-danger"
          disabled={busy !== null}
          onClick={() => void closeApp()}
        >
          {busy === "quit" ? "Closing…" : "Close ClipGrid"}
        </button>
      </div>
    </section>
  );
}

/*------------------------------------------------------------------- page*/

export default function SettingsPage() {
  const [ai, setAi] = useState<Load<AiState>>({ status: "loading" });
  const [apps, setApps] = useState<Load<AppsState>>({ status: "loading" });

  // One load per mount, one per Retry. No polling: the old 30s interval kept
  // hammering missing endpoints and flickering the page.
  const load = useCallback(async () => {
    setAi({ status: "loading" });
    setApps({ status: "loading" });
    const [aiRes, appsRes] = await Promise.allSettled([
      apiFetch<AiState>("/api/ai"),
      apiFetch<AppsState>("/api/apps"),
    ]);
    setAi(
      aiRes.status === "fulfilled"
        ? { status: "ready", data: aiRes.value }
        : {
            status: "error",
            message: errText(aiRes.reason, "Couldn’t load AI settings"),
          },
    );
    setApps(
      appsRes.status === "fulfilled"
        ? { status: "ready", data: appsRes.value }
        : {
            status: "error",
            message: errText(appsRes.reason, "Couldn’t load connected apps"),
          },
    );
  }, []);

  useEffect(() => {
    (async () => {
      await load();
    })();
  }, [load]);

  const connectError = new URLSearchParams(window.location.search).get(
    "connect_error",
  );

  return (
    <div className="page">
      <PageHeader
        title="Settings"
        subtitle="Manage your AI provider, connected accounts, and webhooks."
      />

      <div role="status">
        {ai.status === "ready" &&
          ai.data.provider === "custom" &&
          !ai.data.protocols?.length && (
            <p className="muted small">
              API protocol options aren’t available from the running server.
              Restart ClipGrid to enable custom protocol selection.
            </p>
          )}
      </div>

      {connectError && (
        <Notice
          message={{ tone: "error", text: `Couldn’t connect: ${connectError}` }}
        />
      )}

      {ai.status === "loading" && (
        <div className="card muted small">Loading AI settings…</div>
      )}
      {ai.status === "error" && (
        <LoadError message={ai.message} onRetry={() => void load()} />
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
            Connected accounts
          </h2>
          <p className="muted small">
            Add each platform’s developer credentials once, then connect your
            account to post clips.
          </p>
        </div>

        {apps.status === "loading" && <p className="muted small">Loading…</p>}
        {apps.status === "error" && (
          <LoadError message={apps.message} onRetry={() => void load()} />
        )}
        {apps.status === "ready" && (
          <div className="platform-grid">
            {Object.entries(apps.data).map(([platform, info]) => (
              <PlatformCard
                key={platform}
                platform={platform}
                info={info}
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
            ))}
          </div>
        )}
      </section>

      <WebhookCard />
      <LocalAppCard />
    </div>
  );
}
