import { useCallback, useEffect, useRef, useState } from "react";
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

interface UserSettingsState {
  discord_webhook?: string;
  custom_webhook?: string;
  telegram_token?: string;
  telegram_chat?: string;
  webhook_events?: string[];
}

interface YouTubeCookiesState {
  saved: boolean;
  updated: number;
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

interface PlatformStep {
  text: string;
  linkUrl?: string;
  linkLabel?: string;
}

const PLATFORM_SETUP: Record<
  string,
  {
    description: string;
    consoleUrl: string;
    consoleName: string;
    consoleLinkLabel: string;
    docsUrl: string;
    docsLinkLabel: string;
    steps: PlatformStep[];
    notes: string[];
  }
> = {
  youtube: {
    description: "Publish rendered 9:16 clips directly to YouTube Shorts.",
    consoleUrl: "https://console.cloud.google.com/apis/credentials",
    consoleName: "Google Cloud Console",
    consoleLinkLabel: "Open Google Cloud Console",
    docsUrl: "https://developers.google.com/youtube/v3/guides/authentication",
    docsLinkLabel: "YouTube authorisation guide",
    steps: [
      {
        text: "Open Google Cloud Console, then create a project just for ClipGrid (project picker at the top → New Project, name it ClipGrid). A project only holds ClipGrid's sign-in app — it is not your YouTube channel.",
        linkUrl: "https://console.cloud.google.com/",
        linkLabel: "Google Cloud Console",
      },
      {
        text: "In APIs & Services → Library, search for YouTube Data API v3, open it, and click Enable.",
        linkUrl:
          "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
        linkLabel: "Enable YouTube Data API v3",
      },
      {
        text: "Go to APIs & Services → OAuth consent screen. Choose External (unless this is a Google Workspace account), then enter the app name ClipGrid, your support email, and a developer contact email, and save.",
        linkUrl: "https://console.cloud.google.com/apis/credentials/consent",
        linkLabel: "OAuth consent screen",
      },
      {
        text: "On the consent screen's Scopes (Data Access) step, add both permissions ClipGrid requests — https://www.googleapis.com/auth/youtube.upload and https://www.googleapis.com/auth/youtube.readonly — then save.",
      },
      {
        text: "Still on the consent screen, under Audience → Test users, add the Google account(s) that will connect a channel while the app is in Testing, then save.",
        linkUrl: "https://console.cloud.google.com/apis/credentials/consent",
        linkLabel: "Add test users",
      },
      {
        text: "Go to APIs & Services → Credentials → Create Credentials → OAuth client ID. Choose Web application and name it ClipGrid.",
        linkUrl: "https://console.cloud.google.com/apis/credentials",
        linkLabel: "Credentials",
      },
      {
        text: "Under Authorised redirect URIs, click Add URI, paste the exact redirect URI shown below (use the Copy button — scheme, host, port and path must match, with no trailing slash), then click Create.",
      },
      {
        text: "Copy the Client ID and Client Secret Google shows, paste them into the fields below, and click Save credentials. The card should change to “Configured”.",
      },
      {
        text: "Click Connect YouTube, sign in with the Google account that owns the YouTube channel you want to post to, review the upload and view permissions, and click Allow.",
      },
      {
        text: "You are returned to ClipGrid with the channel connected. Assign the channel to a creator (or choose it when posting a clip) and ClipGrid can publish Shorts to it.",
      },
    ],
    notes: [
      "The Google account you connect must already have a YouTube channel — ClipGrid cannot connect an account with no channel.",
      "While Google still lists the app as Testing, only the test users from step 5 can connect, and their access can expire after 7 days. Reconnect then, or publish/verify the app with Google for permanent access.",
      "Until Google verifies the app, the sign-in screen may show an “unverified app” warning. Continue only for your own ClipGrid app (Advanced → Go to ClipGrid).",
    ],
  },
  instagram: {
    description: "Publish clips as Instagram Reels via Facebook Login for Business.",
    consoleUrl: "https://developers.facebook.com/apps",
    consoleName: "Meta for Developers",
    consoleLinkLabel: "Open Meta for Developers",
    docsUrl:
      "https://developers.facebook.com/documentation/facebook-login/facebook-login-for-business",
    docsLinkLabel: "Facebook Login for Business guide",
    steps: [
      {
        text: "Before you start: turn your Instagram account into a Creator or Business (professional) account, and link it to exactly one Facebook Page. ClipGrid connects the Instagram account linked to the Page you select.",
        linkUrl: "https://business.facebook.com/",
        linkLabel: "Meta Business Suite",
      },
      {
        text: "Open Meta for Developers, sign in with the Facebook account that manages your Page, then go to My Apps → Create App.",
        linkUrl: "https://developers.facebook.com/apps",
        linkLabel: "Meta for Developers",
      },
      {
        text: "Choose a Business-type app (or a use case that supports Facebook Login for Business), name it ClipGrid, add your contact email, and create the app.",
      },
      {
        text: "In the app dashboard, add the Facebook Login for Business product if it is not already there, so you can create a login configuration.",
      },
      {
        text: "Open Facebook Login for Business → Configurations → Create configuration. Choose User access token, select the Instagram account and Facebook Page from step 1 as the assets, add the permissions instagram_basic, instagram_content_publish and pages_show_list, then click Create.",
      },
      {
        text: "In that configuration / Facebook Login settings, add the exact HTTPS redirect URI shown below under Redirect URL / Valid OAuth Redirect URIs, then save. It must begin with https:// — sign-in will not work on an http://127.0.0.1 address.",
      },
      {
        text: "Copy the three values ClipGrid needs: the App ID and App Secret (App settings → Basic), and the numeric Configuration ID from step 5.",
      },
      {
        text: "Paste them below — Instagram app ID, Instagram app secret, and Login Configuration ID — and click Save credentials. The card should change to “Configured”.",
      },
      {
        text: "Click Connect Instagram, sign in with Facebook, choose the business portfolio, Page and Instagram account from step 1, grant the requested permissions, and continue.",
      },
      {
        text: "You are returned to ClipGrid with the Instagram account connected. Assign it to a creator (or choose it when posting a clip) — ClipGrid publishes Reels for the Page-linked account.",
      },
    ],
    notes: [
      "ClipGrid needs a public HTTPS address (CLIPGRID_PUBLIC_URL=https://your-domain) because Meta fetches each clip from ClipGrid over HTTPS. A localhost address cannot publish Reels.",
      "If more than one Instagram account is linked to your Pages, limit the configuration to the one Page/account you want to connect, then try again.",
      "In Development mode only people with a role on the Meta app can connect. For other people's accounts to connect, Meta App Review (Advanced Access) and Live mode are required.",
    ],
  },
  tiktok: {
    description: "Publish vertical clips directly to your TikTok profile.",
    consoleUrl: "https://developers.tiktok.com/apps",
    consoleName: "TikTok for Developers",
    consoleLinkLabel: "Open TikTok for Developers",
    docsUrl:
      "https://developers.tiktok.com/docs/en/getting-started-create-an-app",
    docsLinkLabel: "Register your app guide",
    steps: [
      {
        text: "Open TikTok for Developers, sign up or log in with a developer account, then go to Manage apps.",
        linkUrl: "https://developers.tiktok.com/apps",
        linkLabel: "Manage apps",
      },
      {
        text: "Click Connect an app. Choose your organisation as the app owner if asked, name the app ClipGrid, and save.",
      },
      {
        text: "In App details, select Web as an intended platform and enter ClipGrid's public website URL (the https:// origin of this site). TikTok may ask you to verify URL ownership before review.",
      },
      {
        text: "Fill in Basic information: an app icon (1024 × 1024), a category, and a description. Users see the name, icon and description on TikTok's authorisation screen.",
      },
      {
        text: "In Products, click Add products and add both Login Kit and Content Posting API, then open each product's settings to configure them.",
        linkUrl:
          "https://developers.tiktok.com/docs/en/getting-started-create-an-app",
        linkLabel: "Add products guide",
      },
      {
        text: "In the Login Kit settings, add the exact redirect URI shown below as the Web redirect URI (a static https:// address with no query string), and save.",
      },
      {
        text: "In the Content Posting API settings, enable Direct Post, and in the app's Scopes section add user.info.basic and video.publish — the two permissions ClipGrid requests.",
      },
      {
        text: "Complete App review: explain that ClipGrid posts clips its owner rendered and approved, upload a demo video showing connecting and posting, click Save, then Submit for review.",
      },
      {
        text: "Copy the Client Key and Client Secret from App details → Credentials, paste them below, and click Save credentials. The card should change to “Configured”.",
      },
      {
        text: "Click Connect TikTok, log in with the TikTok account you want to post to, review the profile and posting permissions, and allow them. You are returned to ClipGrid connected.",
      },
    ],
    notes: [
      "Until TikTok approves your app, unaudited apps can only post privately — ClipGrid will post as “Only me” in the meantime and tell you.",
      "The redirect URI must match character-for-character, including https:// and any port. If you change ClipGrid's public address later, update it in TikTok too and save.",
      "TikTok may require URL verification and app review before production (public) posting is allowed.",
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

/*------------------------------------------------------------ System Update*/

function SystemUpdateCard() {
  const [version, setVersion] = useState<{ commit: string; branch: string } | null>(null);
  const [updating, setUpdating] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  useEffect(() => {
    void apiFetch<{ commit: string; branch: string }>("/api/system/version")
      .then(setVersion)
      .catch(() => {});
  }, []);

  const handleUpdate = async () => {
    if (updating) return;
    setUpdating(true);
    setMessage(null);
    try {
      const res = await apiFetch<{ ok: boolean; updated: boolean; message: string }>(
        "/api/system/update",
        { method: "POST" },
      );
      setMessage({
        tone: "ok",
        text: res.updated
          ? `${res.message} Restart ClipGrid to load backend updates.`
          : "ClipGrid is already on the latest version.",
      });
      const nextVer = await apiFetch<{ commit: string; branch: string }>("/api/system/version");
      setVersion(nextVer);
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not update ClipGrid."),
      });
    } finally {
      setUpdating(false);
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
            Pull the latest ClipGrid release from Git and install updated dependencies.
          </p>
        </div>
        <div className="row-wrap gap-3">
          {version && (
            <span className="chip mono">
              {version.branch} @ {version.commit}
            </span>
          )}
          <button
            type="button"
            className="btn-primary"
            disabled={updating}
            onClick={() => void handleUpdate()}
          >
            <RefreshCw size={14} className={updating ? "animate-spin" : ""} />
            {updating ? "Updating…" : "Update ClipGrid"}
          </button>
        </div>
      </div>
      <Notice message={message} />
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
    if (await save()) setMessage({ tone: "ok", text: "AI provider settings saved." });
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
            Configure the LLM used to score viral moments, generate titles, descriptions, hooks, and hashtags.
          </p>
        </div>
        <div className="status-line">
          <span className={`chip${connectionVerified ? " ok" : ""}`}>
            {connectionVerified ? "Verified" : state.ready ? "Saved" : "Not configured"}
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
              Built-in cloud/local provider or Custom API endpoint for any OpenAI/Anthropic-compatible gateway.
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
                Wire format expected by your custom endpoint (/chat/completions, /responses, /messages, or Gemini).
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
                Stored encrypted in your local OS credential store. Leave blank to keep the existing key.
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
                  protocolOption?.base_url_example ?? "https://api.example.com/v1"
                }
              />
              <span className="field-hint">
                Root API URL (usually ending in /v1). ClipGrid appends /models and /chat/completions automatically.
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
              Comma-separated fallback chain tried left-to-right. Click Fetch models to inspect available IDs from your provider.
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
                <span className="field-label">Available models (click to toggle)</span>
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
      setMessage({ tone: "error", text: "Could not copy redirect URI." });
    }
  };

  return (
    <article className={`subcard platform-card${expanded ? " expanded" : ""}`}>
      <header className="platform-header">
        <div className="platform-heading">
          <div className="platform-title-row">
            <h3 className="card-title">{label}</h3>
            <span className={`chip${info.ready ? " ok" : ""}`}>
              {info.ready ? "Configured" : "Not set up"}
            </span>
          </div>
          <p className="muted small">
            {setup?.description ?? `Connect your ${label} account.`}
          </p>
          {setup && (
            <p className="platform-console-link">
              <a href={setup.consoleUrl} target="_blank" rel="noreferrer">
                {setup.consoleLinkLabel}
                <ExternalLink size={12} aria-hidden="true" />
              </a>
            </p>
          )}
        </div>
        <button
          type="button"
          className="platform-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}
        >
          <SettingsIcon size={16} aria-hidden="true" />
          {expanded ? "Close" : info.ready ? "Manage" : "Set up"}
          <ChevronDown size={16} aria-hidden="true" className="platform-chevron" />
        </button>
      </header>

      <div className="platform-setup" hidden={!expanded}>
        {setup && (
          <p className="platform-guide">
            Follow these steps in order: create the app on {setup.consoleName},
            register the redirect URI below, then paste the credentials it
            shows you into ClipGrid and click Connect {label}. Official guide:{" "}
            <a href={setup.docsUrl} target="_blank" rel="noreferrer">
              {setup.docsLinkLabel}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
            .
          </p>
        )}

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

        {setup && (
          <ol className="platform-steps">
            {setup.steps.map((step) => (
              <li key={step.text}>
                {step.text}
                {step.linkUrl && step.linkLabel && (
                  <>
                    {" "}
                    <a
                      className="platform-step-link"
                      href={step.linkUrl}
                      target="_blank"
                      rel="noreferrer"
                    >
                      {step.linkLabel}
                      <ExternalLink size={12} aria-hidden="true" />
                    </a>
                  </>
                )}
              </li>
            ))}
          </ol>
        )}

        {setup && (
          <ul className="platform-notes">
            {setup.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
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
            Register this exact callback URL in your {setup?.consoleName ?? label} app settings.
          </span>
        </div>

        <form className="stack" onSubmit={(e) => void handleSave(e)} noValidate>
          <div className={`platform-fields${platform === "instagram" ? " instagram" : ""}`}>
            <div className="field">
              <label htmlFor={`${platform}-id`}>{info.id_label}</label>
              <input
                id={`${platform}-id`}
                className="input"
                type="text"
                autoComplete="off"
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                placeholder={info.ready ? "Saved — enter new value to replace" : ""}
              />
            </div>
            <div className="field">
              <label htmlFor={`${platform}-secret`}>{info.secret_label}</label>
              <input
                id={`${platform}-secret`}
                className="input"
                type="password"
                autoComplete="off"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                placeholder={info.ready ? "Saved — enter new value to replace" : ""}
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
            {info.ready && (
              <a className="btn-secondary" href={`/oauth/${platform}/start`}>
                Connect {label}
              </a>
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

/*---------------------------------------------------------------- webhooks & alerts*/

function WebhookCard() {
  const [discordUrl, setDiscordUrl] = useState("");
  const [customUrl, setCustomUrl] = useState("");
  const [telegramToken, setTelegramToken] = useState("");
  const [telegramChat, setTelegramChat] = useState("");
  const [events, setEvents] = useState<string[]>(["clip.created", "job.completed"]);
  const [busy, setBusy] = useState<"save" | "discord" | "custom" | "telegram" | null>(null);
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
      setMessage({ tone: "error", text: errText(err, "Failed to save webhooks") });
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
      const res = await apiFetch<{ ok: boolean; status_code?: number; body?: string }>(
        "/api/webhooks/test",
        {
          method: "POST",
          body: JSON.stringify({ ...payload, events }),
        },
      );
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
          Send instant alerts to Discord, Telegram, or any local/remote HTTP webhook (including http://localhost) when clips are created or published.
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
              onClick={() => void testTarget("discord", { url: discordUrl.trim() })}
            >
              {busy === "discord" ? "Sending…" : "Test"}
            </button>
          </div>
          <span className="field-hint">
            Posts formatted clip alerts directly into your Discord channel.
          </span>
        </div>

        <div className="field">
          <label htmlFor="custom-webhook-url">Custom / Localhost Webhook URL</label>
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
              onClick={() => void testTarget("custom", { url: customUrl.trim() })}
            >
              {busy === "custom" ? "Sending…" : "Test"}
            </button>
          </div>
          <span className="field-hint">
            Supports n8n, Zapier, Slack, or local http://127.0.0.1 receivers with JSON event payloads.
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
              disabled={!telegramToken.trim() || !telegramChat.trim() || busy !== null}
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
        text: errText(err, "Could not create shortcut"),
      });
    } finally {
      setBusy(null);
    }
  };

  const closeApp = async () => {
    if (!window.confirm("Close ClipGrid on this computer?")) return;
    setBusy("quit");
    setMessage(null);
    try {
      await apiFetch<{ ok: boolean }>("/api/app/quit", { method: "POST" });
      setMessage({ tone: "ok", text: "ClipGrid is closing." });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Could not close ClipGrid") ,
      });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="card stack" aria-labelledby="local-app-title">
      <div>
        <h2 id="local-app-title" className="card-title">
          Local Desktop Controls
        </h2>
        <p className="muted small">
          Create a desktop app launcher shortcut or safely shut down the local ClipGrid server.
        </p>
      </div>

      <Notice message={message} />

      <div className="row flex-wrap justify-end gap-3">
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

  const load = useCallback(async (isCancelled?: () => boolean) => {
    setAi({ status: "loading" });
    setApps({ status: "loading" });
    const [aiRes, appsRes] = await Promise.allSettled([
      apiFetch<AiState>("/api/ai"),
      apiFetch<AppsState>("/api/apps"),
    ]);
    if (isCancelled?.()) return;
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
    let cancelled = false;
    (async () => {
      await load(() => cancelled);
    })();
    return () => {
      cancelled = true;
    };
  }, [load]);

  const connectError = new URLSearchParams(window.location.search).get(
    "connect_error",
  );

  return (
    <div className="page">
      <PageHeader
        title="Settings"
        subtitle="Configure AI providers, social publishing credentials, webhooks, and updates."
      />

      {connectError && (
        <Notice
          message={{ tone: "error", text: `Connection error: ${connectError}` }}
        />
      )}

      <SystemUpdateCard />

      <YouTubeCookiesCard />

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
            Connected Social Accounts
          </h2>
          <p className="muted small">
            Configure OAuth credentials to publish clips directly to YouTube
            Shorts, Instagram Reels, and TikTok. Expand a platform for detailed
            step-by-step instructions with links to its developer site.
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

function YouTubeCookiesCard() {
  const [state, setState] = useState<Load<YouTubeCookiesState>>({
    status: "loading",
  });
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  const load = useCallback(async () => {
    try {
      const data = await apiFetch<YouTubeCookiesState>("/api/youtube-cookies");
      setState({ status: "ready", data });
    } catch (err: unknown) {
      setState({
        status: "error",
        message: errText(err, "Couldn’t load YouTube cookies"),
      });
    }
  }, []);

  useEffect(() => {
    void (async () => {
      await load();
    })();
  }, [load]);

  const save = async (remove = false) => {
    setBusy(true);
    setMessage(null);
    try {
      const data = await apiFetch<YouTubeCookiesState>("/api/youtube-cookies", {
        method: "PUT",
        body: JSON.stringify(remove ? { remove: true } : { text }),
      });
      setState({ status: "ready", data });
      setText("");
      setMessage({
        tone: "ok",
        text: remove ? "YouTube cookies removed." : "YouTube cookies saved.",
      });
    } catch (err: unknown) {
      setMessage({
        tone: "error",
        text: errText(err, "Couldn’t save YouTube cookies"),
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack" aria-labelledby="youtube-cookies-title">
      <div>
        <h2 id="youtube-cookies-title" className="card-title">
          YouTube Cookies
        </h2>
        <p className="muted small">
          Admins can add cookies exported in Netscape cookies.txt format from a
          browser signed in to YouTube. Use an account set aside for ClipGrid if
          possible.
        </p>
      </div>
      <Notice message={message} />
      {state.status === "loading" && <p className="muted small">Loading…</p>}
      {state.status === "error" && (
        <LoadError message={state.message} onRetry={() => void load()} />
      )}
      {state.status === "ready" && (
        <>
          <p className="muted small">
            {state.data.saved
              ? `Cookies are saved${state.data.updated ? ` (updated ${new Date(state.data.updated * 1000).toLocaleString()})` : ""}.`
              : "No YouTube cookies are saved."}
          </p>
          <label className="stack small">
            <span>Paste cookies.txt contents</span>
            <textarea
              rows={6}
              value={text}
              onChange={(event) => setText(event.target.value)}
              autoComplete="off"
              spellCheck={false}
              placeholder="# Netscape HTTP Cookie File"
            />
          </label>
          <div className="row flex-wrap justify-end gap-3">
            {state.data.saved && (
              <button
                type="button"
                className="btn-secondary"
                disabled={busy}
                onClick={() => void save(true)}
              >
                Remove cookies
              </button>
            )}
            <button
              type="button"
              className="btn-primary"
              disabled={busy || !text.trim()}
              onClick={() => void save()}
            >
              {busy ? "Saving…" : "Save cookies"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
