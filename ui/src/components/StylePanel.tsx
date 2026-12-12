import { FRAME_W, geometryFor, previewWords, type ClipLook } from "../lib/look";

interface PreviewProps {
  look: ClipLook;
  cover?: string;
  words: string;
  aspectRatio?: "9:16" | "1:1" | "16:9" | "4:5";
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

export function ClipPreview({ look, cover, words, aspectRatio = "9:16" }: PreviewProps) {
  const geo = geometryFor(look.look.layout);
  const shown = previewWords(words, look.look.cap.per, look.look.cap.upper);
  const pct = (value: number) => `${(value * 100).toFixed(2)}%`;
  const capSize = `${((look.look.cap.size * 0.78) / FRAME_W) * 100}cqw`;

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
            top: `${look.look.cap.y}%`,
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

export function StylePanel({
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
