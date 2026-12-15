export interface CapLook {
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
}

export interface HookLook {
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

export interface ClipLook {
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

export const FRAME_W = 1080;
export const FRAME_H = 1920;

const FILLS = new Set(["crop", "left", "right", "gameplay"]);

export interface Geometry {
  band: number;
  top: number;
  hook: number;
  cap: number;
  fill: boolean;
}

export function geometryFor(layout: string, srcW = 1920, srcH = 1080): Geometry {
  let chosen = layout;
  if (srcH >= srcW && chosen !== "crop") chosen = "crop";
  if (!FILLS.has(chosen) && !["blur", "zoom", "fit", "split"].includes(chosen)) chosen = "blur";
  let bandPx: number;
  if (chosen === "blur" || chosen === "fit") {
    bandPx = Math.min(FRAME_H, Math.round((FRAME_W * srcH) / Math.max(1, srcW) / 2) * 2);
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
  return { band: bandPx / FRAME_H, top: topPx / FRAME_H, hook: hookPx / FRAME_H, cap: capPx / FRAME_H, fill: FILLS.has(chosen) };
}

export function defaultLook(): ClipLook {
  return {
    template: "bounce",
    style: "bounce",
    layout: "blur",
    captions: true,
    hook: "",
    look: {
      cap: { show: true, anim: "pop", font: "Poppins ExtraBold", color: "FFFFFF", hi: "00F0FF", key: "FFFFFF", outline: 7, shadow: 0, size: 132, per: 3, upper: true, pop: 112, y: 72, bg: false, bgc: "000000" },
      hook: { show: true, y: 16, font: "Poppins ExtraBold", color: "14100E", bg: true, bgc: "FFFFFF", outline: 0, size: 96, upper: false },
      cam: null,
      cam_style: { r: 12, bw: 0, bc: "FFFFFF" },
      cam_src: null,
      game_src: null,
      layout: "blur",
    },
  };
}

export function lookOf(clip: { template?: string; look?: ClipLook["look"]; style?: string; layout?: string; captions?: boolean; hook?: string } | null): ClipLook {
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

export function setIn(look: ClipLook, path: string, value: unknown): ClipLook {
  const copy = structuredClone(look);
  const parts = path.split(".");
  let node: Record<string, unknown> = copy as unknown as Record<string, unknown>;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const next = node[parts[i]];
    if (typeof next === "object" && next !== null) node = next as Record<string, unknown>;
  }
  node[parts.at(-1) || ""] = value;
  if (path === "look.layout") copy.layout = String(value);
  if (path === "look.cap.show") copy.captions = Boolean(value);
  return copy;
}

export function deepEqual(a: ClipLook, b: ClipLook): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function previewWords(text: string, per: number, upper: boolean): string[] {
  const words = text.replace(/[^\p{L}\p{N}' ]/gu, "").split(/\s+/).filter(Boolean).slice(0, Math.max(1, Math.min(per, 6)));
  const shown = words.length ? words : ["wait", "for", "it"].slice(0, per);
  return upper ? shown.map((word) => word.toUpperCase()) : shown;
}
