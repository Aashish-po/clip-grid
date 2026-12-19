/* Edit and preview a selected clip.

Studio combines templates, captions and layout controls so creators can adjust
the look and reopen saved edits. */

import React, { useState, useEffect, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import { apiFetch } from "../lib/api";
import { Button } from "../components/Button";
import { PageHeader } from "../components/ui";
import Dialog from "../components/Dialog";
import { useUnsavedChanges } from "../lib/useUnsavedChanges";
import { JobFailure } from "../components/JobFailure";

interface CapLook {
  show: boolean;
  anim: "pop" | "box" | "fill" | "none";
  font: string;
  color: string;
  hi: string;
  key: string;
  outline: number;
  shadow: number;
  size: number;
  per: number;
  upper: boolean;
  pop: number;
  y: number;
  bg: boolean;
  bgc: string;
  platform_y?: Partial<Record<"tiktok" | "reels" | "shorts", number>>;
}

interface HookLook {
  show: boolean;
  y: number;
  font: string;
  color: string;
  bg: boolean;
  bgc: string;
  outline: number;
  size: number;
  upper: boolean;
}

interface ClipLook {
  template: string;
  style: string;
  layout: string;
  captions: boolean;
  hook: string;
  look: {
    auto_reframe?: boolean;
    brand_overlay?: string;
    cap: CapLook;
    hook: HookLook;
    cam: { x: number; y: number; w: number; h: number } | null;
    cam_style: { r: number; bw: number; bc: string };
    cam_src: { x: number; y: number; w: number; h: number } | null;
    game_src: { x: number; y: number; w: number; h: number } | null;
    layout: string;
  };
}

const FRAME_W = 1080;
const FRAME_H = 1920;

const FILLS = new Set(["crop", "left", "right", "gameplay"]);

interface Geometry {
  band: number;
  top: number;
  hook: number;
  cap: number;
  fill: boolean;
}

function geometryFor(layout: string, srcW = 1920, srcH = 1080): Geometry {
  let chosen = layout;
  if (srcH >= srcW && chosen !== "crop") chosen = "crop";
  if (!FILLS.has(chosen) && !["blur", "zoom", "fit", "split"].includes(chosen))
    chosen = "blur";
  let bandPx: number;
  if (chosen === "blur" || chosen === "fit") {
    bandPx = Math.min(
      FRAME_H,
      Math.round((FRAME_W * srcH) / Math.max(1, srcW) / 2) * 2,
    );
  } else if (chosen === "zoom") {
    bandPx = 1000;
  } else {
    bandPx = FRAME_H;
  }
  const topPx = Math.floor((FRAME_H - bandPx) / 2);
  let hookPx: number;
  let capPx: number;
  if (FILLS.has(chosen)) {
    hookPx = 300;
    capPx = 1380;
  } else if (chosen === "split") {
    hookPx = 230;
    capPx = FRAME_H / 2;
  } else {
    hookPx = Math.max(230, topPx - 190);
    capPx = Math.min(1640, topPx + bandPx + 180);
  }
  return {
    band: bandPx / FRAME_H,
    top: topPx / FRAME_H,
    hook: hookPx / FRAME_H,
    cap: capPx / FRAME_H,
    fill: FILLS.has(chosen),
  };
}

function defaultLook(): ClipLook {
  return {
    template: "bounce",
    style: "bounce",
    layout: "blur",
    captions: true,
    hook: "",
    look: {
      cap: {
        show: true,
        anim: "pop",
        font: "Poppins ExtraBold",
        color: "FFFFFF",
        hi: "00F0FF",
        key: "FFFFFF",
        outline: 7,
        shadow: 0,
        size: 132,
        per: 3,
        upper: true,
        pop: 112,
        y: 72,
        bg: false,
        bgc: "000000",
      },
      hook: {
        show: true,
        y: 16,
        font: "Poppins ExtraBold",
        color: "14100E",
        bg: true,
        bgc: "FFFFFF",
        outline: 0,
        size: 96,
        upper: false,
      },
      cam: null,
      cam_style: { r: 12, bw: 0, bc: "FFFFFF" },
      cam_src: null,
      game_src: null,
      layout: "blur",
    },
  };
}

function lookOf(
  clip: {
    template?: string;
    look?: ClipLook["look"];
    style?: string;
    layout?: string;
    captions?: boolean;
    hook?: string;
  } | null,
): ClipLook {
  const base = defaultLook();
  if (!clip) return base;
  if (clip.look) base.look = structuredClone(clip.look);
  base.look.auto_reframe ??= false;
  base.look.brand_overlay ??= "";
  base.template = clip.template || clip.style || "bounce";
  base.style = clip.style || base.template;
  base.layout = clip.look?.layout || clip.layout || "blur";
  base.captions = clip.look ? clip.look.cap.show : clip.captions !== false;
  base.hook = clip.hook || "";
  base.look.layout = base.layout;
  base.look.cap.show = base.captions;
  return base;
}

function setIn(look: ClipLook, path: string, value: unknown): ClipLook {
  const copy = structuredClone(look);
  const parts = path.split(".");
  let node: Record<string, unknown> = copy as unknown as Record<
    string,
    unknown
  >;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const next = node[parts[i]];
    if (typeof next === "object" && next !== null)
      node = next as Record<string, unknown>;
  }
  node[parts.at(-1) || ""] = value;
  if (path === "look.layout") copy.layout = String(value);
  if (path === "look.cap.show") copy.captions = Boolean(value);
  return copy;
}

function deepEqual(a: ClipLook, b: ClipLook): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function previewWords(text: string, per: number, upper: boolean): string[] {
  const words = text
    .replace(/[^\p{L}\p{N}' ]/gu, "")
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, Math.max(1, Math.min(per, 6)));
  const shown = words.length ? words : ["wait", "for", "it"].slice(0, per);
  return upper ? shown.map((word) => word.toUpperCase()) : shown;
}

interface StyleTemplate {
  id: string;
  name: string;
  look: ClipLook["look"];
}

interface TemplatePayload {
  templates: StyleTemplate[];
  default: string;
  fonts: Record<string, string>;
  em: Record<string, number>;
  hk: Record<string, number>;
  anims: string[];
  layouts: Record<string, string>;
  hq: boolean;
}

function getTemplates(signal?: AbortSignal): Promise<TemplatePayload> {
  return apiFetch<TemplatePayload>("/api/templates", { signal });
}

function createTemplate(
  name: string,
  look: ClipLook["look"],
): Promise<TemplatePayload> {
  return apiFetch<TemplatePayload>("/api/templates", {
    method: "POST",
    body: JSON.stringify({ name, look }),
  });
}

function editTemplate(
  id: string,
  name: string,
  look: ClipLook["look"],
): Promise<TemplatePayload> {
  return apiFetch<TemplatePayload>(`/api/templates/${encodeURIComponent(id)}`, {
    method: "PUT",
    body: JSON.stringify({ name, look }),
  });
}

function deleteTemplate(id: string): Promise<TemplatePayload> {
  return apiFetch<TemplatePayload>(`/api/templates/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

function setDefaultTemplate(id: string): Promise<TemplatePayload> {
  return apiFetch<TemplatePayload>(
    `/api/templates/${encodeURIComponent(id)}/default`,
    { method: "POST" },
  );
}

function useTemplates() {
  const [payload, setPayload] = useState<TemplatePayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);

  const reload = useCallback(() => {
    setLoading(true);
    setError("");
    setRevision((value) => value + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void getTemplates(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setPayload(data);
          setError("");
        }
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            reason instanceof Error
              ? reason.message
              : "Could not load saved styles.",
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    if (!payload) return;
    let style = document.getElementById("clipgrid-template-fonts");
    if (!style) {
      style = document.createElement("style");
      style.id = "clipgrid-template-fonts";
      document.head.appendChild(style);
    }
    style.textContent = Object.entries(payload.fonts)
      .map(
        ([family, file]) =>
          "@font-face{font-family:" +
          JSON.stringify("pcf " + family) +
          ";src:url(" +
          JSON.stringify("/fonts/" + encodeURIComponent(file)) +
          ') format("truetype");font-display:swap}',
      )
      .join("");
  }, [payload]);

  return { payload, loading, error, reload, update: setPayload };
}

interface PreviewProps {
  look: ClipLook;
  cover?: string;
  words: string;
  aspectRatio?: "9:16" | "1:1" | "16:9" | "4:5";
  safePreset?: SafeZonePreset;
  onSafePreset?: (preset: SafeZonePreset) => void;
}

function aspectRatioClass(ratio?: "9:16" | "1:1" | "16:9" | "4:5"): string {
  switch (ratio) {
    case "9:16":
      return "aspect-9/16";
    case "1:1":
      return "aspect-square";
    case "16:9":
      return "aspect-video";
    case "4:5":
      return "aspect-[4/5]";
    default:
      return "aspect-9/16";
  }
}

// Where TikTok, Reels and Shorts draw their own UI over a 9:16 video:
// status bar on top, action rail on the right, caption and nav on the bottom.
// maxSafeY: the lowest caption Y that stays clear of the bottom stack.
type SafeZonePreset = "off" | "combined" | "tiktok" | "reels" | "shorts";

interface SafeZoneInsets {
  label: string;
  top: number;
  right: number;
  bottom: number;
  left: number;
  maxSafeY: number;
}

const SAFE_ZONE_PRESETS: Record<
  Exclude<SafeZonePreset, "off">,
  SafeZoneInsets
> = {
  combined: {
    label: "All (Safe)",
    top: 11,
    right: 14,
    bottom: 25,
    left: 6,
    maxSafeY: 75,
  },
  tiktok: {
    label: "TikTok",
    top: 10,
    right: 14,
    bottom: 25,
    left: 5,
    maxSafeY: 75,
  },
  reels: {
    label: "Reels",
    top: 11,
    right: 14,
    bottom: 20,
    left: 5,
    maxSafeY: 80,
  },
  shorts: {
    label: "Shorts",
    top: 9,
    right: 13,
    bottom: 15,
    left: 5,
    maxSafeY: 85,
  },
};

function SafeZones({
  preset,
  captionY,
}: {
  preset: Exclude<SafeZonePreset, "off">;
  captionY: number;
}) {
  const z = SAFE_ZONE_PRESETS[preset];
  const isClipped = captionY > z.maxSafeY;
  const band = "absolute border-dashed border-red-500/60 bg-red-500/15";
  return (
    <div
      aria-hidden="true"
      data-testid="safe-zones-overlay"
      data-preset={preset}
      className="pointer-events-none absolute inset-0 select-none"
    >
      <div
        className={`${band} inset-x-0 top-0 border-b`}
        style={{ height: `${z.top}%` }}
      />
      <div
        className={`${band} inset-x-0 bottom-0 flex items-start justify-center border-t pt-1.5`}
        style={{ height: `${z.bottom}%` }}
      >
        <span className="rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-red-200">
          {z.label} UI dead zone (keep Y ≤ {z.maxSafeY}%)
        </span>
      </div>
      <div
        className={`${band} left-0 border-r`}
        style={{
          top: `${z.top}%`,
          bottom: `${z.bottom}%`,
          width: `${z.left}%`,
        }}
      />
      <div
        className={`${band} right-0 border-l`}
        style={{
          top: `${z.top}%`,
          bottom: `${z.bottom}%`,
          width: `${z.right}%`,
        }}
      />
      {isClipped && (
        <div className="absolute inset-x-0 top-11 flex justify-center">
          <span className="rounded bg-amber-500/90 px-2 py-0.5 text-[10px] font-semibold text-black shadow">
            Caption Y ({captionY}%) overlaps {z.label} bottom UI
          </span>
        </div>
      )}
    </div>
  );
}

function ClipPreview({
  look,
  cover,
  words,
  aspectRatio = "9:16",
  safePreset,
  onSafePreset,
}: PreviewProps) {
  const geo = geometryFor(look.look.layout);
  const shown = previewWords(words, look.look.cap.per, look.look.cap.upper);
  const pct = (value: number) => `${(value * 100).toFixed(2)}%`;
  const capSize = `${((look.look.cap.size * 0.78) / FRAME_W) * 100}cqw`;
  const [localPreset, setLocalPreset] = useState<SafeZonePreset>("off");
  const safeZonePreset = safePreset ?? localPreset;
  const setSafeZonePreset = (next: SafeZonePreset) =>
    onSafePreset ? onSafePreset(next) : setLocalPreset(next);
  const capY =
    safeZonePreset !== "off" && safeZonePreset !== "combined"
      ? (look.look.cap.platform_y?.[safeZonePreset] ?? look.look.cap.y)
      : look.look.cap.y;

  return (
    <div
      className={`relative mx-auto w-full max-w-55 overflow-hidden rounded-lg border border-line bg-black @container-size ${aspectRatioClass(aspectRatio)}`}
      aria-label={`Preview: ${look.template} captions, ${look.look.layout} layout`}
    >
      {cover && !geo.fill && (
        <img
          src={cover}
          alt=""
          aria-hidden="true"
          className="absolute inset-0 h-full w-full scale-110 object-cover opacity-60 blur-xl"
        />
      )}
      <div
        className="absolute left-0 right-0 overflow-hidden bg-surface-3"
        style={{ top: pct(geo.top), height: pct(geo.band) }}
      >
        {cover ? (
          <img
            src={cover}
            alt="Clip preview"
            className="h-full w-full object-cover"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-[9px] text-fg-muted">
            No frame yet
          </div>
        )}
      </div>
      {safeZonePreset !== "off" && (
        <SafeZones preset={safeZonePreset} captionY={capY} />
      )}
      <div className="absolute top-1 left-1 z-20 flex items-center gap-1 rounded-md border border-white/10 bg-black/75 p-1 backdrop-blur-sm">
        <button
          type="button"
          aria-pressed={safeZonePreset !== "off"}
          onClick={() =>
            setSafeZonePreset(safeZonePreset === "off" ? "combined" : "off")
          }
          className={`rounded px-2 py-0.5 text-[11px] font-medium transition ${
            safeZonePreset !== "off"
              ? "bg-[#FF6B00] text-white"
              : "text-zinc-300 hover:text-white"
          }`}
        >
          {safeZonePreset === "off" ? "Show UI zones" : "Hide UI zones"}
        </button>
        {safeZonePreset !== "off" && (
          <div
            role="group"
            aria-label="Safe zone platform"
            className="flex items-center gap-0.5 border-l border-white/15 pl-1"
          >
            {(
              Object.keys(SAFE_ZONE_PRESETS) as Array<
                Exclude<SafeZonePreset, "off">
              >
            ).map((key) => (
              <button
                key={key}
                type="button"
                aria-pressed={safeZonePreset === key}
                onClick={() => setSafeZonePreset(key)}
                className={`rounded px-1.5 py-0.5 text-[10px] font-medium transition ${
                  safeZonePreset === key
                    ? "bg-white/20 text-white"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {SAFE_ZONE_PRESETS[key].label}
              </button>
            ))}
          </div>
        )}
      </div>
      {look.look.hook.show && look.hook.trim() && (
        <div
          className="absolute left-1/2 w-[86%] -translate-x-1/2 -translate-y-1/2 rounded-md px-2 py-1 text-center leading-tight font-extrabold wrap-break-word"
          style={{
            top: `${look.look.hook.y}%`,
            backgroundColor: look.look.hook.bg
              ? `#${look.look.hook.bgc}`
              : "transparent",
            color: `#${look.look.hook.color}`,
            fontFamily: `"pcf ${look.look.hook.font}", system-ui, sans-serif`,
            fontSize: `${(look.look.hook.size / FRAME_W) * 100}cqw`,
          }}
        >
          {look.hook}
        </div>
      )}
      {look.look.cap.show && (
        <div
          className="absolute left-1/2 w-[92%] -translate-x-1/2 -translate-y-1/2 text-center leading-none font-extrabold"
          style={{
            top: `${capY}%`,
            fontFamily: `"pcf ${look.look.cap.font}", system-ui, sans-serif`,
            fontSize: capSize,
            color: `#${look.look.cap.color}`,
            textTransform: look.look.cap.upper ? "uppercase" : "none",
            WebkitTextStroke: `${((look.look.cap.outline * 2) / FRAME_W) * 100}cqw #000000`,
            paintOrder: "stroke fill",
          }}
        >
          {shown.slice(0, -1).join(" ")}{" "}
          <span style={{ color: `#${look.look.cap.hi}` }}>{shown.at(-1)}</span>
        </div>
      )}
    </div>
  );
}

interface StylePanelProps {
  look: ClipLook;
  styles: Record<string, string>;
  layouts: Record<string, string>;
  onChange: (changes: Partial<ClipLook>) => void;
  disabled?: boolean;
}

function StylePanel({
  look,
  styles,
  layouts,
  onChange,
  disabled = false,
}: StylePanelProps) {
  const styleKeys = Object.keys(styles);
  const layoutKeys = Object.keys(layouts);

  return (
    <div className="space-y-5">
      <div>
        <label className="mb-2 block text-xs font-semibold uppercase text-fg-muted">
          Caption style
        </label>
        <div className="grid grid-cols-3 gap-2">
          {styleKeys.map((key) => {
            const selected = look.template === key;
            return (
              <button
                key={key}
                type="button"
                disabled={disabled}
                aria-pressed={selected}
                onClick={() => onChange({ template: key, style: key })}
                className={`rounded border p-2 text-center text-xs transition-colors disabled:opacity-50 ${selected ? "border-primary-500 bg-surface-2" : "border-line bg-surface-3"}`}
              >
                <span className="mb-1 block truncate rounded bg-surface-1 px-1 py-0.5 text-[10px] font-extrabold text-fg">
                  Aa
                </span>
                <span className="font-semibold">{styles[key] ?? key}</span>
              </button>
            );
          })}
        </div>
      </div>
      <div>
        <label
          className="mb-2 block text-xs font-semibold uppercase text-fg-muted"
          htmlFor="clip-layout"
        >
          Video layout
        </label>
        <select
          id="clip-layout"
          className="input w-full"
          value={look.look.layout}
          disabled={disabled || !layoutKeys.length}
          onChange={(event) => onChange({ layout: event.target.value })}
        >
          {layoutKeys.map((key) => (
            <option key={key} value={key}>
              {layouts[key]}
            </option>
          ))}
        </select>
      </div>
      <div className="flex items-center gap-2">
        <input
          id="clip-captions"
          type="checkbox"
          checked={look.captions}
          disabled={disabled}
          onChange={(event) => onChange({ captions: event.target.checked })}
        />
        <label htmlFor="clip-captions" className="text-sm">
          Burn captions into the clip
        </label>
      </div>
      <div className="flex flex-col gap-1">
        <label
          htmlFor="clip-hook"
          className="text-xs font-semibold uppercase text-fg-muted"
        >
          Big text on top
        </label>
        <input
          id="clip-hook"
          type="text"
          className="input"
          maxLength={60}
          placeholder="Left empty, the clip keeps its own"
          value={look.hook}
          disabled={disabled}
          onChange={(event) => onChange({ hook: event.target.value })}
        />
      </div>
    </div>
  );
}

interface ClipStageProps {
  look: ClipLook["look"];
  cover?: string;
  words?: string;
}

function ClipStage({
  look,
  cover,
  words = "Make every moment count",
}: ClipStageProps) {
  const clip = lookOf(null);
  clip.look = look;
  return <ClipPreview look={clip} cover={cover} words={words} />;
}

const BUILT_IN_IDS = new Set(["bounce", "hype", "clean"]);

interface StyleLibraryProps {
  payload: TemplatePayload | null;
  loading: boolean;
  loadError: string;
  onReload: () => void;
  onChange: (payload: TemplatePayload) => void;
  onDirtyChange?: (dirty: boolean) => void;
  clipLook: ClipLook["look"] | null;
  safePreset: SafeZonePreset;
  onApply: (template: StyleTemplate) => void;
}

function StyleLibrary({
  payload,
  loading,
  loadError,
  onReload,
  onChange,
  clipLook,
  safePreset,
  onApply,
  onDirtyChange,
}: StyleLibraryProps) {
  const initial = payload?.templates.find(
    (item) => item.id === payload.default,
  );
  const [selectedId, setSelectedId] = useState(initial?.id || "");
  const [name, setName] = useState(initial?.name || "");
  const [look, setLook] = useState(() =>
    structuredClone(initial?.look || defaultLook().look),
  );
  const activeSafe =
    SAFE_ZONE_PRESETS[safePreset === "off" ? "combined" : safePreset];
  const outOfSafe =
    look.cap.y > activeSafe.maxSafeY || look.cap.y < activeSafe.top;
  const [baseline, setBaseline] = useState(() => ({
    name: initial?.name || "",
    look: structuredClone(initial?.look || defaultLook().look),
  }));
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [pendingSelection, setPendingSelection] = useState<
    | { type: "template"; template: StyleTemplate }
    | { type: "new"; fromClip: boolean }
    | null
  >(null);
  const selected = payload?.templates.find((item) => item.id === selectedId);
  const selectedIsBuiltIn = !!selected && BUILT_IN_IDS.has(selected.id);
  const dirty =
    name !== baseline.name ||
    JSON.stringify(look) !== JSON.stringify(baseline.look);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);

  const applySelection = (template: StyleTemplate) => {
    setSelectedId(template.id);
    setName(template.name);
    setLook(structuredClone(template.look));
    setBaseline({ name: template.name, look: structuredClone(template.look) });
    setConfirmDelete(false);
    setError("");
    setMessage("");
  };

  const requestSelection = (template: StyleTemplate) => {
    if (dirty) setPendingSelection({ type: "template", template });
    else applySelection(template);
  };

  const applyNewStyle = (fromClip = false) => {
    const newName = fromClip ? "Clip style" : "New style";
    const newLook = structuredClone(
      fromClip && clipLook ? clipLook : defaultLook().look,
    );
    setSelectedId("");
    setName(newName);
    setLook(newLook);
    setBaseline({ name: newName, look: structuredClone(newLook) });
    setConfirmDelete(false);
    setError("");
    setMessage("");
  };

  const requestNewStyle = (fromClip = false) => {
    if (dirty) setPendingSelection({ type: "new", fromClip });
    else applyNewStyle(fromClip);
  };

  const confirmSelectionChange = () => {
    if (pendingSelection?.type === "template") {
      applySelection(pendingSelection.template);
    } else if (pendingSelection?.type === "new") {
      applyNewStyle(pendingSelection.fromClip);
    }
    setPendingSelection(null);
  };

  const save = async (copy = false) => {
    if (!payload || busy || !name.trim()) return;
    setBusy("save");
    setError("");
    setMessage("");
    const cleanName = name.trim();
    const updateExisting = !!selected && !selectedIsBuiltIn && !copy;
    try {
      const data = updateExisting
        ? await editTemplate(selected.id, cleanName, look)
        : await createTemplate(cleanName, look);
      const priorIds = new Set(payload.templates.map((item) => item.id));
      const saved = updateExisting
        ? data.templates.find((item) => item.id === selected.id)
        : data.templates.find(
            (item) => !priorIds.has(item.id) && item.name === cleanName,
          );
      onChange(data);
      if (saved) applySelection(saved);
      setMessage("Style saved. Apply it to a clip when you are ready.");
    } catch (reason: unknown) {
      setError(
        reason instanceof Error ? reason.message : "Could not save this style.",
      );
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!selected || selectedIsBuiltIn || busy) return;
    setBusy("delete");
    setError("");
    setMessage("");
    try {
      onChange(await deleteTemplate(selected.id));
      setSelectedId("");
      setName("");
      const cleanLook = defaultLook().look;
      setLook(cleanLook);
      setBaseline({ name: "", look: structuredClone(cleanLook) });
      setConfirmDelete(false);
      setMessage("Style deleted.");
    } catch (reason: unknown) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Could not delete this style.",
      );
    } finally {
      setBusy(null);
    }
  };

  const setDefault = async () => {
    if (!selected || busy) return;
    setBusy("default");
    setError("");
    setMessage("");
    try {
      onChange(await setDefaultTemplate(selected.id));
      setMessage("Default style updated.");
    } catch (reason: unknown) {
      setError(
        reason instanceof Error ? reason.message : "Could not set the default.",
      );
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="stack" aria-busy={loading || !!busy}>
      <div className="row-between-wrap gap-3">
        <div>
          <h2 className="card-title">Saved styles</h2>
          <p className="muted small">
            Create reusable looks, then apply them to the clip you are editing.
          </p>
        </div>
        <div className="row gap-2">
          <Button onClick={() => requestNewStyle()} disabled={!!busy}>
            New style
          </Button>
          <Button
            onClick={() => requestNewStyle(true)}
            variant="secondary"
            disabled={!clipLook || !!busy}
          >
            From current clip
          </Button>
        </div>
      </div>
      {loading && (
        <p role="status" className="muted small">
          Loading saved styles…
        </p>
      )}
      {loadError && (
        <div className="notice error" role="alert">
          {loadError}{" "}
          <button
            type="button"
            className="btn-secondary"
            onClick={onReload}
            disabled={loading}
          >
            Retry styles
          </button>
        </div>
      )}
      {error && (
        <p className="notice error" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="notice ok" role="status">
          {message}
        </p>
      )}
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_280px]">
        <section className="card p-5" aria-label="Style designer">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void save();
            }}
          >
            <fieldset
              disabled={!payload || loading || !!busy}
              className="stack min-w-0 border-0 p-0"
            >
              <div className="row gap-3 items-end">
                <label
                  className="flex min-w-48 flex-1 flex-col gap-1 text-xs text-fg-muted"
                  htmlFor="template-name"
                >
                  Style name
                  <input
                    id="template-name"
                    name="style-name"
                    className="input"
                    maxLength={40}
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    autoComplete="off"
                  />
                </label>
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={!name.trim() || !!busy}
                >
                  {busy === "save"
                    ? "Saving…"
                    : selectedIsBuiltIn
                      ? "Save a copy"
                      : "Save style"}
                </button>
                {selected && !selectedIsBuiltIn && (
                  <Button
                    onClick={() => void save(true)}
                    variant="secondary"
                    disabled={!!busy || !name.trim()}
                  >
                    Save a copy
                  </Button>
                )}
              </div>
              <div className="grid gap-5 md:grid-cols-[220px_minmax(0,1fr)]">
                <ClipStage look={look} />
                <div className="grid content-start gap-3 sm:grid-cols-2">
                  <label className="text-xs text-fg-muted">
                    Caption font
                    <select
                      id="template-font"
                      className="input mt-1 w-full"
                      value={look.cap.font}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: { ...look.cap, font: event.target.value },
                        })
                      }
                    >
                      {[
                        ...new Set([
                          look.cap.font,
                          ...Object.keys(payload?.fonts || {}),
                        ]),
                      ].map((font) => (
                        <option key={font} value={font}>
                          {font}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="text-xs text-fg-muted">
                    Animation
                    <select
                      id="template-animation"
                      className="input mt-1 w-full"
                      value={look.cap.anim}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: {
                            ...look.cap,
                            anim: event.target.value as typeof look.cap.anim,
                          },
                        })
                      }
                    >
                      {(payload?.anims.length
                        ? payload.anims
                        : ["pop", "box", "fill", "none"]
                      ).map((anim) => (
                        <option key={anim} value={anim}>
                          {anim}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="text-xs text-fg-muted">
                    Layout
                    <select
                      id="template-layout"
                      className="input mt-1 w-full"
                      value={look.layout}
                      onChange={(event) =>
                        setLook({ ...look, layout: event.target.value })
                      }
                    >
                      {[
                        ...new Set([
                          look.layout,
                          ...Object.keys(payload?.layouts || {}),
                        ]),
                      ].map((key) => (
                        <option key={key} value={key}>
                          {payload?.layouts[key] || key}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="text-xs text-fg-muted">
                    Caption size
                    <input
                      id="template-caption-size"
                      className="input mt-1 w-full"
                      type="range"
                      min="44"
                      max="200"
                      value={look.cap.size}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: {
                            ...look.cap,
                            size: Number(event.target.value),
                          },
                        })
                      }
                    />
                  </label>
                  <label className="text-xs text-fg-muted">
                    Highlight
                    <input
                      className="input mt-1 w-full"
                      type="color"
                      value={"#" + look.cap.hi}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: {
                            ...look.cap,
                            hi: event.target.value.slice(1).toUpperCase(),
                          },
                        })
                      }
                    />
                  </label>
                  <label className="text-xs text-fg-muted">
                    Caption colour
                    <input
                      className="input mt-1 w-full"
                      type="color"
                      value={"#" + look.cap.color}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: {
                            ...look.cap,
                            color: event.target.value.slice(1).toUpperCase(),
                          },
                        })
                      }
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      id="template-captions"
                      type="checkbox"
                      checked={look.cap.show}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: { ...look.cap, show: event.target.checked },
                        })
                      }
                    />
                    Show captions
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      id="template-uppercase"
                      type="checkbox"
                      checked={look.cap.upper}
                      onChange={(event) =>
                        setLook({
                          ...look,
                          cap: { ...look.cap, upper: event.target.checked },
                        })
                      }
                    />
                    Uppercase captions
                  </label>
                </div>
                <div className="mt-3 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-fg-muted">
                      Caption Y {look.cap.y}%
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        setLook({
                          ...look,
                          cap: {
                            ...look.cap,
                            y: Math.round(
                              Math.min(
                                activeSafe.maxSafeY,
                                Math.max(activeSafe.top, look.cap.y),
                              ),
                            ),
                          },
                        })
                      }
                      disabled={!outOfSafe}
                      title={`Keep captions inside ${activeSafe.label} UI (${activeSafe.top}%-${activeSafe.maxSafeY}%)`}
                      className={`rounded px-2 py-0.5 text-[11px] font-medium transition ${
                        outOfSafe
                          ? "bg-[#FF6B00] text-white hover:bg-[#ff7e1f]"
                          : "cursor-default border border-white/10 bg-white/5 text-zinc-500"
                      }`}
                    >
                      {outOfSafe
                        ? `Snap into ${activeSafe.label} (max ${activeSafe.maxSafeY}%)`
                        : "In safe zone"}
                    </button>
                  </div>
                  <input
                    id="caption-y"
                    aria-label="Caption Y"
                    type="range"
                    min={5}
                    max={95}
                    value={look.cap.y}
                    className="w-full accent-[#FF6B00]"
                    onChange={(event) =>
                      setLook({
                        ...look,
                        cap: { ...look.cap, y: Number(event.target.value) },
                      })
                    }
                  />
                  <details>
                    <summary className="cursor-pointer text-xs text-fg-muted">
                      Per-platform Y overrides
                    </summary>
                    <div className="mt-2 space-y-1.5">
                      {(["tiktok", "reels", "shorts"] as const).map((p) => {
                        const set = look.cap.platform_y?.[p];
                        return (
                          <label
                            key={p}
                            className="flex items-center gap-2 text-xs capitalize"
                          >
                            <input
                              type="checkbox"
                              aria-label={`Custom Y for ${p}`}
                              checked={set !== undefined}
                              onChange={(event) =>
                                setLook({
                                  ...look,
                                  cap: {
                                    ...look.cap,
                                    platform_y: event.target.checked
                                      ? {
                                          ...look.cap.platform_y,
                                          [p]: SAFE_ZONE_PRESETS[p].maxSafeY,
                                        }
                                      : Object.fromEntries(
                                          Object.entries(
                                            look.cap.platform_y ?? {},
                                          ).filter(([key]) => key !== p),
                                        ),
                                  },
                                })
                              }
                            />
                            {p}
                            {set === undefined ? (
                              <span className="text-fg-muted">
                                Inherited: {look.cap.y}%
                              </span>
                            ) : (
                              <input
                                type="number"
                                min={5}
                                max={95}
                                aria-label={`${p} Y`}
                                className="input w-16"
                                value={set}
                                onChange={(event) =>
                                  setLook({
                                    ...look,
                                    cap: {
                                      ...look.cap,
                                      platform_y: {
                                        ...look.cap.platform_y,
                                        [p]: Number(event.target.value),
                                      },
                                    },
                                  })
                                }
                              />
                            )}
                          </label>
                        );
                      })}
                    </div>
                  </details>
                </div>
              </div>
            </fieldset>
          </form>
          {selected && (
            <div className="row mt-4 gap-2">
              <Button
                onClick={() => onApply(selected)}
                disabled={!clipLook || dirty || !!busy}
              >
                Apply style to clip
              </Button>
              <Button
                onClick={() => void setDefault()}
                variant="secondary"
                disabled={dirty || !!busy}
              >
                Set default
              </Button>
              {!selectedIsBuiltIn && (
                <Button
                  onClick={() => setConfirmDelete(true)}
                  variant="secondary"
                  disabled={!!busy}
                >
                  Delete style
                </Button>
              )}
            </div>
          )}
          {!clipLook && (
            <p className="mt-3 muted small">
              Open a clip in the Clip editor tab to apply a saved style. You can
              create styles without a clip.
            </p>
          )}
          {dirty && (
            <p className="mt-3 muted small">
              Save your style changes before applying it to a clip.
            </p>
          )}
          {confirmDelete && selected && (
            <div className="notice error mt-4" role="alert">
              <p>Delete “{selected.name}”? This cannot be undone.</p>
              <div className="row mt-2 gap-2">
                <Button
                  onClick={() => void remove()}
                  variant="danger"
                  disabled={!!busy}
                >
                  Confirm delete
                </Button>
                <Button
                  onClick={() => setConfirmDelete(false)}
                  variant="secondary"
                  disabled={!!busy}
                >
                  Keep style
                </Button>
              </div>
            </div>
          )}
        </section>
        <aside className="space-y-2" aria-label="Saved style library">
          {payload && !loading && !payload.templates.length && (
            <p className="muted small">
              No saved styles yet. Choose New style or start from the current
              clip.
            </p>
          )}
          {payload?.templates.map((template) => (
            <button
              key={template.id}
              type="button"
              onClick={() => requestSelection(template)}
              disabled={!!busy}
              aria-pressed={selectedId === template.id}
              className={
                "w-full rounded border px-3 py-2 text-left text-sm transition-colors disabled:opacity-50 " +
                (selectedId === template.id
                  ? "border-primary-500 bg-surface-2"
                  : "border-line bg-surface-3")
              }
            >
              <span className="block font-semibold">{template.name}</span>
              {payload.default === template.id && (
                <span className="text-xs text-fg-muted">Default</span>
              )}
            </button>
          ))}
        </aside>
      </div>
      {pendingSelection && (
        <Dialog
          title="Discard style changes?"
          description="Your unsaved style edits will be lost if you switch styles."
          cancelLabel="Keep editing"
          confirmLabel="Discard changes"
          destructive
          onCancel={() => setPendingSelection(null)}
          onConfirm={confirmSelectionChange}
        >
          <p className="muted small">
            Save the style first if you want to keep these edits.
          </p>
        </Dialog>
      )}
    </div>
  );
}

interface ClipItem {
  id: string;
  title?: string;
  hook?: string;
  start?: number;
  end?: number;
  status?: string;
  style?: string;
  error?: string;
  layout?: string;
  captions?: boolean;
  template?: string;
  look?: ClipLook["look"];
  cover?: string;
  file?: string;
  version?: number;
}

interface TranscriptWord {
  word: string;
  start: number;
  end: number;
}

interface TranscriptLine {
  start: number;
  text: string;
  words?: TranscriptWord[];
}

interface JobDetail {
  status?: string;
  error?: string;
  id: string;
  title?: string;
  duration?: number;
  clips?: ClipItem[];
  transcript?: TranscriptLine[];
}

interface StatusLooks {
  styles?: Record<string, string>;
  layouts?: Record<string, string>;
}

const DEFAULT_LOOK: ClipLook = lookOf(null);

function formatTimestamp(sec?: number): string {
  if (typeof sec !== "number" || Number.isNaN(sec) || sec < 0) return "0:00";
  const total = Math.floor(sec);
  const mins = Math.floor(total / 60);
  const rem = total % 60;
  return `${mins}:${String(rem).padStart(2, "0")}`;
}

export default function Studio() {
  const [searchParams, setSearchParams] = useSearchParams();
  const view = searchParams.get("tab") === "styles" ? "styles" : "clip";
  const templates = useTemplates();
  const switchView = (next: "clip" | "styles") => {
    setSearchParams((current) => {
      const params = new URLSearchParams(current);
      if (next === "styles") params.set("tab", "styles");
      else params.delete("tab");
      return params;
    });
  };
  const handleTabKey = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    const next =
      event.key === "Home"
        ? "clip"
        : event.key === "End"
          ? "styles"
          : ["ArrowLeft", "ArrowRight"].includes(event.key)
            ? view === "clip"
              ? "styles"
              : "clip"
            : null;
    if (!next) return;
    event.preventDefault();
    switchView(next);
    document.getElementById("editor-tab-" + next)?.focus();
  };
  const [recentJobs, setRecentJobs] = useState<JobDetail[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string>("");
  const [searchTerm, setSearchTerm] = useState<string>("");
  const [job, setJob] = useState<JobDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>("");
  const [aspectRatio, setAspectRatio] = useState<
    "9:16" | "1:1" | "16:9" | "4:5"
  >("9:16");
  const [statusNote, setStatusNote] = useState<string>("");

  // The look of the clip being edited, and the clip it belongs to
  const [looks, setLooks] = useState<StatusLooks>({});
  const [selectedClipId, setSelectedClipId] = useState<string>("");
  const [styleDirty, setStyleDirty] = useState(false);
  const [look, setLook] = useState<ClipLook>({ ...DEFAULT_LOOK });
  const [safePreset, setSafePreset] = useState<SafeZonePreset>("off");
  const [saved, setSaved] = useState<ClipLook>({ ...DEFAULT_LOOK });
  const [applying, setApplying] = useState(false);

  // Timeline & Player State
  const [currentTime, setCurrentTime] = useState<number>(0);
  const [clipStart, setClipStart] = useState<number>(0);
  const [clipEnd, setClipEnd] = useState<number>(0);
  const [zoomLevel, setZoomLevel] = useState<number>(1);
  const [highlightedWordIndex, setHighlightedWordIndex] = useState<
    number | null
  >(null);

  // Which styles and layouts the server can render
  useEffect(() => {
    void (async () => {
      try {
        const status = await apiFetch<StatusLooks>("/api/status");
        setLooks({ styles: status.styles, layouts: status.layouts });
      } catch {
        // the panel falls back to the styles it knows
      }
    })();
  }, []);

  const loadJob = useCallback(
    async (id: string, requestedClipId = "", signal?: AbortSignal) => {
      if (!id) return null;
      setLoading(true);
      setError("");
      setStatusNote("");
      try {
        const data = await apiFetch<JobDetail>(
          `/api/jobs/${encodeURIComponent(id)}`,
          { signal },
        );
        if (signal?.aborted) return null;
        setJob(data);
        setCurrentTime(0);
        setSelectedJobId(data.id || id);
        const clips = data.clips || [];
        const selected = requestedClipId
          ? clips.find((item) => item.id === requestedClipId) || null
          : clips[0] || null;
        if (requestedClipId && !selected) {
          setSelectedClipId("");
          setError("That clip is no longer available. Choose another clip.");
          return data;
        }
        setClipStart(selected?.start ?? 0);
        setClipEnd(selected?.end ?? data.duration ?? 0);
        setSelectedClipId(selected?.id || "");
        setLook(lookOf(selected));
        setSaved(lookOf(selected));
        return data;
      } catch (err: unknown) {
        if (signal?.aborted) return null;
        const message =
          err instanceof Error ? err.message : "Failed to load job";
        setJob(null);
        setSelectedClipId("");
        setError(message);
        return null;
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [],
  );

  // Open the requested job and clip exactly; never substitute a different resource.
  const askedJob = searchParams.get("job");
  const askedClip = searchParams.get("clip");
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    void (async () => {
      try {
        const jobs = await apiFetch<JobDetail[]>("/api/jobs", {
          signal: controller.signal,
        });
        if (!active || !Array.isArray(jobs)) return;
        setRecentJobs(jobs);
        if (askedClip && !askedJob) {
          setJob(null);
          setError(
            "This clip link is missing its video. Open the clip again from your library.",
          );
          return;
        }
        if (askedJob && !jobs.some((item) => item.id === askedJob)) {
          setJob(null);
          setSelectedJobId("");
          setError("That video is no longer available.");
          return;
        }
        const wanted =
          askedJob ||
          jobs.find((item) => item.status === "done" && item.clips?.length)
            ?.id ||
          jobs.find((item) => item.status !== "error" && item.clips?.length)
            ?.id ||
          jobs[0]?.id;
        if (wanted) {
          await loadJob(wanted, askedClip || "", controller.signal);
        } else {
          setJob(null);
          setSelectedJobId("");
          setSelectedClipId("");
          setError("Add or process a video before editing a clip.");
        }
      } catch (reason: unknown) {
        if (!controller.signal.aborted) {
          setJob(null);
          setError(
            reason instanceof Error ? reason.message : "Could not load videos.",
          );
        }
      }
    })();
    return () => {
      active = false;
      controller.abort();
    };
  }, [askedClip, askedJob, loadJob]);

  const handleSelectJob = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const val = e.target.value;
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      if (val) next.set("job", val);
      else next.delete("job");
      next.delete("clip");
      return next;
    });
  };

  const clips = job?.clips ?? [];
  const duration =
    job?.duration && Number.isFinite(job.duration) && job.duration > 0
      ? job.duration
      : 0;
  const clampTime = (time: number) =>
    Number.isFinite(time) ? Math.min(duration, Math.max(0, time)) : 0;
  const position = (time: number) =>
    duration ? `${(100 * clampTime(time)) / duration}%` : "0%";
  const clip = clips.find((c) => c.id === selectedClipId) ?? null;
  const rendering = clip?.status === "queued" || clip?.status === "rendering";
  const jobId = job?.id;
  useEffect(() => {
    if (!rendering || !jobId) return;
    const controller = new AbortController();
    const timer = window.setInterval(async () => {
      try {
        const updated = await apiFetch<JobDetail>(
          `/api/jobs/${encodeURIComponent(jobId)}`,
          {
            signal: controller.signal,
          },
        );
        const fresh = updated.clips?.find((item) => item.id === selectedClipId);
        if (
          controller.signal.aborted ||
          !fresh ||
          !["done", "error"].includes(fresh.status ?? "")
        )
          return;
        setJob(updated);
        setStatusNote(
          fresh.status === "done"
            ? "Clip ready to download."
            : "The clip could not be rendered.",
        );
      } catch {
        if (!controller.signal.aborted)
          setStatusNote("Waiting for the latest clip status.");
      }
    }, 2500);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [rendering, jobId, selectedClipId]);

  /** URL navigation performs the change after the shared unsaved-change guard. */
  const selectClip = (picked: ClipItem) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      if (job?.id) next.set("job", job.id);
      next.set("clip", picked.id);
      return next;
    });
  };

  /** Has anything about the look changed since the clip was last made? */
  const lookChanged = !!clip && !deepEqual(look, saved);

  const trimChanged =
    !!clip &&
    (Math.abs(clipStart - (clip.start ?? 0)) > 0.05 ||
      Math.abs(clipEnd - (clip.end ?? 0)) > 0.05);
  useUnsavedChanges(lookChanged || trimChanged || styleDirty);

  /** Send the new look to the server, which makes the clip again. */
  const applyLook = async (exportMode?: "bundle") => {
    if (applying || rendering) return;
    if (!clip || !job) {
      setStatusNote("Pick a clip first.");
      return;
    }
    setApplying(true);
    setError("");
    try {
      const body: Record<string, unknown> = {
        style: look.style,
        layout: look.layout,
        captions: look.captions,
        hook: look.hook,
        template: look.template,
        aspectRatio: aspectRatio,
      };
      // Template selection also updates the draft look, so preview and rendering agree.
      body.look = look.look;
      if (exportMode) body.export_mode = exportMode;
      if (trimChanged) {
        body.start = Number(clipStart.toFixed(2));
        body.end = Number(clipEnd.toFixed(2));
      }
      const updated = await apiFetch<JobDetail>(
        `/api/jobs/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(clip.id)}`,
        { method: "PATCH", body: JSON.stringify(body) },
      );
      setJob(updated);
      const fresh = (updated.clips || []).find((c) => c.id === clip.id) ?? null;
      const currentLook = lookOf(fresh);
      setLook(currentLook);
      setSaved(structuredClone(currentLook));
      setStatusNote("Making this clip again.");
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : "Could not change the look.",
      );
    } finally {
      setApplying(false);
    }
  };

  const handleSave = () => {
    if (clip?.status === "error" || lookChanged || trimChanged) {
      void applyLook();
      return;
    }
    setStatusNote(
      clip
        ? "Nothing to change: this clip already looks like this."
        : "Pick a clip first.",
    );
  };

  const handleExportClip = () => {
    if (!job || !clip) {
      setStatusNote("Select a job first.");
      return;
    }
    if (clip.status !== "done" || !clip.file) {
      setStatusNote("This clip is still being made.");
      return;
    }
    window.location.href = `/media/${encodeURIComponent(job.id)}/${encodeURIComponent(clip.file)}?download=1`;
  };

  /** Make this clip once per platform, each with its captions clear of that platform's UI. */
  const handleExportAll = () => {
    if (!clip) {
      setStatusNote("Pick a clip first.");
      return;
    }
    void applyLook("bundle");
  };

  const filteredJobs = recentJobs.filter(
    (j) =>
      j.id.toLowerCase().includes(searchTerm.toLowerCase()) ||
      (j.title && j.title.toLowerCase().includes(searchTerm.toLowerCase())),
  );

  const applyTemplate = (template: StyleTemplate) => {
    if (!clip || applying) return;
    setLook((current) => ({
      ...current,
      template: template.id,
      style: template.id,
      layout: template.look.layout,
      captions: template.look.cap.show,
      look: structuredClone(template.look),
    }));
    setError("");
    setStatusNote(
      "Style applied to this draft. Choose Update video to render the clip.",
    );
    switchView("clip");
  };

  return (
    <div className="stack min-w-0">
      <PageHeader
        title="Editor & Styles"
        subtitle="Edit a clip and manage reusable looks in one workspace."
      />
      <div className="row gap-2" role="tablist" aria-label="Editor workspace">
        {(["clip", "styles"] as const).map((tab) => (
          <button
            key={tab}
            id={"editor-tab-" + tab}
            type="button"
            role="tab"
            aria-selected={view === tab}
            aria-controls={"editor-panel-" + tab}
            tabIndex={view === tab ? 0 : -1}
            onKeyDown={handleTabKey}
            onClick={() => switchView(tab)}
            className={view === tab ? "btn-primary" : "btn-secondary"}
          >
            {tab === "clip" ? "Clip editor" : "Saved styles"}
          </button>
        ))}
      </div>
      <section
        id="editor-panel-clip"
        role="tabpanel"
        aria-labelledby="editor-tab-clip"
        hidden={view !== "clip"}
        tabIndex={0}
      >
        <div className="flex min-h-144 flex-col overflow-hidden rounded-lg border border-line bg-bg text-fg lg:h-[calc(100vh-14rem)]">
          {/* Top Header & Job/Clip Selector */}
          <div className="p-4 border-b border-line flex items-center justify-between gap-4 bg-surface-1 shrink-0">
            <h2 className="card-title">Clip editor</h2>

            <div className="flex items-center gap-3 flex-1 max-w-xl">
              <input
                type="text"
                aria-label="Search jobs"
                placeholder="Search jobs…"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                className="input w-1/3"
              />
              <select
                aria-label="Selected job"
                value={selectedJobId}
                disabled={applying}
                onChange={handleSelectJob}
                className="input flex-1"
              >
                <option value="" disabled>
                  Select a recent job or clip...
                </option>
                {filteredJobs.map((j) => (
                  <option key={j.id} value={j.id}>
                    {j.title || `Job ${j.id}`} ({formatTimestamp(j.duration)})
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Main 3-Pane Fixed Viewport Layout */}
          <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 overflow-hidden">
            {/* Left Pane: Timeline & Clips (4 cols) */}
            <div className="lg:col-span-4 border-r border-line flex flex-col h-full bg-surface-1 overflow-hidden">
              <div className="p-3 border-b border-line flex items-center justify-between">
                <span className="font-semibold text-sm">Timeline</span>
                <div className="flex items-center gap-2">
                  <span className="text-xs text-fg-muted">Zoom</span>
                  <input
                    type="range"
                    min="1"
                    max="5"
                    step="0.5"
                    value={zoomLevel}
                    onChange={(e) => setZoomLevel(parseFloat(e.target.value))}
                    className="w-20"
                  />
                </div>
              </div>

              {/* Waveform & Draggable Handles */}
              <div className="p-4 border-b border-line bg-surface-2 flex flex-col gap-2 relative">
                <div className="text-xs flex justify-between text-fg-muted">
                  <span>{formatTimestamp(clampTime(clipStart))}</span>
                  <span>
                    Playhead: {formatTimestamp(clampTime(currentTime))}
                  </span>
                  <span>{formatTimestamp(clampTime(clipEnd))}</span>
                </div>

                {/* Interactive Visual Waveform Representation */}
                <button
                  type="button"
                  aria-label="Seek video"
                  disabled={!duration || loading}
                  className="h-24 bg-surface-3 relative rounded overflow-hidden enabled:cursor-pointer flex items-end gap-px p-1"
                  onClick={(e) => {
                    const rect = e.currentTarget.getBoundingClientRect();
                    const clickX = e.clientX - rect.left;
                    const pct = clickX / rect.width;
                    setCurrentTime(clampTime(duration * pct));
                  }}
                >
                  {Array.from({ length: Math.floor(40 * zoomLevel) }).map(
                    (_, i) => {
                      const heightPct = Math.sin(i * 0.5) * 40 + 50;
                      return (
                        <div
                          key={i}
                          className="flex-1 bg-primary-500 opacity-60 rounded-xs"
                          style={{ height: `${heightPct}%` }}
                        />
                      );
                    },
                  )}

                  {/* In Handle */}
                  <div
                    className="absolute top-0 bottom-0 w-2 bg-lime cursor-ew-resize opacity-80"
                    style={{
                      left: position(clipStart),
                    }}
                  />
                  {/* Out Handle */}
                  <div
                    className="absolute top-0 bottom-0 w-2 bg-red-500 cursor-ew-resize opacity-80"
                    style={{
                      left: position(clipEnd),
                    }}
                  />
                  {/* Playhead */}
                  <div
                    className="absolute top-0 bottom-0 w-0.5 bg-white z-10"
                    style={{
                      left: position(currentTime),
                    }}
                  />
                </button>
              </div>

              {/* Clip List */}
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                <p className="text-xs font-semibold text-fg-muted mb-2 uppercase">
                  Detected Clips
                </p>
                {job?.status === "error" && <JobFailure job={job} />}
                {clips.length === 0 ? (
                  <p className="text-xs text-fg-muted">No clips detected.</p>
                ) : (
                  clips.map((c) => {
                    const on = c.id === selectedClipId;
                    return (
                      <div
                        key={c.id}
                        className={`p-3 rounded bg-surface-2 border text-xs flex justify-between items-center transition-colors ${
                          on ? "border-primary-500" : "border-line"
                        }`}
                      >
                        <div className="min-w-0">
                          <p className="font-medium text-fg truncate">
                            {c.title || c.hook || c.id}
                          </p>
                          <p className="text-fg-muted mt-0.5">
                            {formatTimestamp(c.start)} –{" "}
                            {formatTimestamp(c.end)}
                            {c.status && c.status !== "done"
                              ? ` · ${c.status}`
                              : ""}
                          </p>
                        </div>
                        <Button
                          size="sm"
                          variant={on ? "primary" : "secondary"}
                          disabled={applying}
                          onClick={() => selectClip(c)}
                        >
                          {on ? "Editing" : "Edit"}
                        </Button>
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            {/* Middle Pane: Transcript (4 cols) */}
            <div className="lg:col-span-4 border-r border-line flex flex-col h-full bg-surface-1 overflow-hidden">
              <div className="p-3 border-b border-line">
                <span className="font-semibold text-sm">Transcript</span>
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-3">
                {loading ? (
                  // Skeleton Loaders
                  <div className="space-y-3">
                    {Array.from({ length: 6 }).map((_, i) => (
                      <div key={i} className="animate-pulse flex gap-2">
                        <div className="h-4 w-12 bg-surface-3 rounded" />
                        <div className="h-4 flex-1 bg-surface-3 rounded" />
                      </div>
                    ))}
                  </div>
                ) : job?.transcript && job.transcript.length > 0 ? (
                  job.transcript.map((line, lineIdx) => (
                    <div
                      key={lineIdx}
                      className="p-2 rounded hover:bg-surface-2 cursor-pointer transition-colors text-sm"
                      onClick={() =>
                        duration && setCurrentTime(clampTime(line.start))
                      }
                    >
                      <span className="text-xs font-mono text-primary-400 mr-2">
                        {formatTimestamp(line.start)}
                      </span>
                      <span>
                        {line.words
                          ? line.words.map((w, wIdx) => (
                              <span
                                key={wIdx}
                                className={`mr-1 ${
                                  highlightedWordIndex === wIdx
                                    ? "bg-amber text-ink px-0.5 rounded"
                                    : ""
                                }`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  if (duration)
                                    setCurrentTime(clampTime(w.start));
                                  setHighlightedWordIndex(wIdx);
                                }}
                              >
                                {w.word}
                              </span>
                            ))
                          : line.text}
                      </span>
                    </div>
                  ))
                ) : (
                  <p className="text-xs text-fg-muted">
                    No transcript available for this job.
                  </p>
                )}
              </div>
            </div>

            {/* Right Pane: Preview & Settings (4 cols) */}
            <div className="lg:col-span-4 flex flex-col h-full bg-surface-1 overflow-y-auto p-4 space-y-6">
              {/* The clip as it will look, drawn with the same geometry the server renders with */}
              <div>
                <div className="mb-2 flex items-baseline justify-between gap-2">
                  <span className="font-semibold text-sm">
                    Preview ({aspectRatio})
                  </span>
                  {clip && (
                    <span className="truncate text-xs text-fg-muted">
                      {clip.title || clip.hook || clip.id}
                    </span>
                  )}
                </div>
                <ClipPreview
                  look={look}
                  cover={
                    job && clip?.cover
                      ? `/media/${encodeURIComponent(job.id)}/${encodeURIComponent(clip.cover)}?v=${clip.version ?? 0}`
                      : undefined
                  }
                  words={clip?.title || clip?.hook || ""}
                  aspectRatio={aspectRatio}
                  safePreset={safePreset}
                  onSafePreset={setSafePreset}
                />
                {(lookChanged || trimChanged) && (
                  <p className="mt-2 text-center text-xs text-fg-muted">
                    Not made yet. Press Update video to make the clip again.
                  </p>
                )}
              </div>

              {/* Style: captions, layout and the big text. The clip is made again when it changes. */}
              <StylePanel
                look={look}
                styles={
                  templates.payload
                    ? Object.fromEntries(
                        templates.payload.templates.map((item) => [
                          item.id,
                          item.name,
                        ]),
                      )
                    : {}
                }
                layouts={templates.payload?.layouts || looks.layouts || {}}
                disabled={!clip || applying}
                onChange={(changes) => {
                  setLook((prev) => {
                    const template = templates.payload?.templates.find(
                      (item) => item.id === changes.template,
                    );
                    let next = template
                      ? {
                          ...prev,
                          template: template.id,
                          style: template.id,
                          layout: template.look.layout,
                          captions: template.look.cap.show,
                          look: structuredClone(template.look),
                        }
                      : { ...prev, ...changes };
                    if (typeof changes.layout === "string")
                      next = setIn(next, "look.layout", changes.layout);
                    if (typeof changes.captions === "boolean")
                      next = setIn(next, "look.cap.show", changes.captions);
                    return next;
                  });
                }}
              />

              {!clip && (
                <p className="text-xs text-fg-muted">
                  Pick a clip on the left to change how it looks.
                </p>
              )}

              <div>
                <Button
                  variant="primary"
                  className="w-full"
                  disabled={!clip || applying || (!lookChanged && !trimChanged)}
                  loading={applying}
                  onClick={() => void applyLook()}
                >
                  Update video
                </Button>
              </div>

              {/* Aspect Ratio Options */}
              <div>
                <label className="text-xs font-semibold text-fg-muted block mb-2 uppercase">
                  Aspect Ratio
                </label>
                <div className="grid grid-cols-4 gap-2">
                  {(["9:16", "1:1", "16:9", "4:5"] as const).map((ratio) => (
                    <button
                      key={ratio}
                      type="button"
                      disabled={ratio !== "9:16"}
                      title={ratio !== "9:16" ? "Coming soon" : undefined}
                      onClick={() => {
                        if (ratio !== "9:16") return;
                        setAspectRatio(ratio);
                        setLook((prev) => ({ ...prev, aspectRatio: ratio }));
                      }}
                      className={`py-1.5 rounded text-xs font-medium border ${
                        ratio !== "9:16"
                          ? "border-line bg-surface-2 text-fg-muted opacity-50 cursor-not-allowed"
                          : aspectRatio === ratio
                            ? "border-primary-500 bg-primary-500 text-ink"
                            : "border-line bg-surface-2 text-fg"
                      }`}
                    >
                      {ratio}
                    </button>
                  ))}
                </div>
              </div>

              {/* Auto Reframe & Branding */}
              <div className="space-y-4">
                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    id="reframe"
                    disabled={!clip || applying}
                    checked={look.look.auto_reframe ?? false}
                    onChange={(e) =>
                      setLook(
                        setIn(look, "look.auto_reframe", e.target.checked),
                      )
                    }
                  />
                  <label htmlFor="reframe" className="text-sm">
                    Auto-reframe active speaker
                  </label>
                </div>

                <div className="flex flex-col gap-1">
                  <label
                    htmlFor="brand-overlay"
                    className="text-xs font-semibold text-fg-muted uppercase"
                  >
                    Brand Overlay
                  </label>
                  <input
                    id="brand-overlay"
                    type="text"
                    className="input"
                    placeholder="Enter brand name/handle"
                    disabled={!clip || applying}
                    maxLength={40}
                    value={look.look.brand_overlay ?? ""}
                    onChange={(e) =>
                      setLook(setIn(look, "look.brand_overlay", e.target.value))
                    }
                  />
                </div>
              </div>
            </div>
          </div>

          {/* Sticky Bottom Action Bar */}
          <div className="p-4 border-t border-line bg-surface-1 flex items-center justify-between shrink-0">
            <span
              className={`text-xs ${error || clip?.status === "error" ? "text-red" : "text-fg-muted"}`}
            >
              {error ||
                (clip?.status === "error" ? clip.error : "") ||
                statusNote}
            </span>
            <div className="flex items-center gap-3">
              <Button
                variant="secondary"
                onClick={handleSave}
                disabled={!clip || applying || rendering}
                loading={applying}
              >
                {clip?.status === "error" ? "Save and re-make" : "Save changes"}
              </Button>
              <Button
                variant="secondary"
                onClick={handleExportAll}
                disabled={!clip || applying || rendering}
              >
                Export all three
              </Button>
              <Button
                variant="primary"
                onClick={handleExportClip}
                disabled={
                  !clip ||
                  clip.status !== "done" ||
                  applying ||
                  lookChanged ||
                  trimChanged
                }
              >
                Download clip
              </Button>
            </div>
          </div>
        </div>
      </section>
      <section
        id="editor-panel-styles"
        role="tabpanel"
        aria-labelledby="editor-tab-styles"
        hidden={view !== "styles"}
        tabIndex={0}
      >
        {templates.payload ? (
          <StyleLibrary
            payload={templates.payload}
            loading={templates.loading}
            loadError={templates.error}
            onReload={templates.reload}
            onChange={templates.update}
            onDirtyChange={setStyleDirty}
            clipLook={clip && !applying ? look.look : null}
            safePreset={safePreset}
            onApply={applyTemplate}
          />
        ) : (
          <div className="stack">
            {templates.loading && (
              <p role="status" className="muted">
                Loading saved styles…
              </p>
            )}
            {templates.error && (
              <div className="notice error" role="alert">
                {templates.error}{" "}
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={templates.reload}
                  disabled={templates.loading}
                >
                  Retry styles
                </button>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
