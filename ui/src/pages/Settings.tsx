import { useEffect, useRef, useState } from "react";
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
import { PageHeader } from "../components/ui";
import {
  TaskModelRoutingSection,
  type TaskRoutingMap,
} from "../components/TaskModelRoutingSection";
import { AIUsageSummaryCard } from "../components/AIUsageSummaryCard";
import "../styles/settings.css";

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
  const restartRequired = pendingRestart || (version?.restart_required && !version.can_restart);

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
        setMessage({ tone: "ok", text: "Restarting ClipGrid. This page will reload automatically." });
        const deadline = Date.now() + 90_000;
        while (Date.now() < deadline) {
          await new Promise((resolve) => window.setTimeout(resolve, 1000));
          const next = await apiFetch<SystemVersion>("/api/system/version", {
            cache: "no-store",
            signal: AbortSignal.timeout(3000),
          }).catch(() => null);
          if (next?.instance_id && next.instance_id !== res.instance_id && !next.restart_required) {
            window.location.reload();
            return;
          }
        }
        throw new Error("ClipGrid hasn't come back online. Check the server, then reload this page.");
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
  const label = PLATFORM_LABEL[platform] ?? platform;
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
            <h3 id={`${platform}-title`} className="card-title">{label}</h3>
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
            const displayName = duplicate && name.trim()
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
                  onClick={() => onDisconnect(id, `${label} account ${displayName}`)}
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

  useEffect(() => {
    void apiFetch<UserSettingsState>("/api/settings")
      .then((s) => {
        if (s.discord_webhook) setDiscordUrl(s.discord_webhook);
        if (s.custom_webhook) setCustomUrl(s.custom_webhook);
        if (s.telegram_token) setTelegramToken(s.telegram_token);
        if (s.telegram_chat) setTelegramChat(s.telegram_chat);
        if (Array.isArray(s.webhook_events) && s.webhook_events.length > 0) {
          setEvents(s.webhook_events);
        }
      })
      .catch(() => {});
  }, []);

  const toggleEvent = (ev: string) =>
    setEvents((prev) =>
      prev.includes(ev) ? prev.filter((x) => x !== ev) : [...prev, ev],
    );

  const handleSave = async () => {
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
          disabled={busy !== null}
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
    if (disconnecting || !window.confirm(`Disconnect ${accountName} from ClipGrid?`)) return;
    setDisconnecting(id);
    setDisconnectMessage(null);
    try {
      const result = await apiFetch<{ ok: boolean }>(
        `/api/accounts/${encodeURIComponent(id)}`,
        { method: "DELETE" },
      );
      if (!result.ok) throw new Error("Could not disconnect this account.");
      setDisconnectMessage({ tone: "ok", text: `Disconnected ${accountName}.` });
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
          Object.hasOwn(PLATFORM_LABEL, connected) && (
            <Notice
              message={{
                tone: "ok",
                text: `${PLATFORM_LABEL[connected]} connected${name ? `: ${name}` : "."}`,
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
            {Object.keys(PLATFORM_LABEL).map((platform) => {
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
      {admin && <LocalAppCard busy={busy} setBusy={setBusy} />}
    </div>
  );
}
