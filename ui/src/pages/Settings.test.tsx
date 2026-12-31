/* Check settings and usage reporting.

Cover account limits, save retries, desktop controls, usage refreshes and
provider-specific token pricing. */

import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import SettingsPage, {
  AIUsageSummaryCard,
  estimateRowCostUsd,
  formatUsd,
} from "./Settings";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

function mockSettings(
  accounts = [
    { id: "channel-1", platform: "youtube", name: "Studio Sessions" },
  ],
  admin = true,
) {
  let updated = false;
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    switch (path.split("?")[0]) {
      case "/api/status":
        return {
          user: { is_admin: admin },
          connect: { youtube: true, instagram: true, tiktok: true },
        };
      case "/api/accounts":
        return accounts;
      case "/api/settings":
        if (options?.method === "PUT") throw new Error("Settings unavailable");
        return {};
      case "/api/apps":
        return {};
      case "/api/ai":
        return {
          ready: false,
          providers: [],
          models: [],
          model: "",
          base_url: "",
        };
      case "/api/ai/usage":
        return { usage: [] };
      case "/api/app/capabilities":
        return {
          launch: false,
          quit: false,
          reason: "Desktop controls require a local connection.",
        };
      case "/api/system/version":
        return {
          branch: "main",
          commit: "abc1234",
          running_commit: "abc1234",
          installed_commit: updated ? "def5678" : "abc1234",
          restart_required: updated,
        };
      case "/api/system/update":
        updated = options?.method === "POST";
        return { ok: updated, updated, restart_required: updated };
      case "/api/site-cookies":
        return {
          site: "youtube",
          saved: false,
          updated: 0,
          ...(options?.method === "PUT" ? { saved: true } : {}),
        };
      case "/api/v1/console/keys":
        return { keys: [] };
      case "/api/v1/console/usage":
        return {
          requests_used: 0,
          credits_used: 0,
          in_flight_jobs: 0,
        };
      case "/api/v1/console/webhooks":
        return { webhooks: [] };
      default:
        throw new Error(`Unexpected request: ${path}`);
    }
  });
}

beforeEach(() => mockSettings());

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("Settings", () => {
  it("scrolls to Apps and allows retry after a save error", async () => {
    const scroll = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scroll;
    history.replaceState(
      null,
      "",
      "/app/settings?connected=youtube#apps-title",
    );
    try {
      render(<SettingsPage />);
      await screen.findByText("Running abc1234");
      const save = await screen.findByRole("button", { name: "Save Webhooks" });
      fireEvent.click(save);
      expect(await screen.findByText("Settings unavailable")).toBeVisible();
      expect(save).toBeEnabled();
      expect(scroll.mock.contexts).toContain(
        document.getElementById("apps-title"),
      );
    } finally {
      Element.prototype.scrollIntoView = original;
      history.replaceState(null, "", "/");
    }
  });
  it("omits the YouTube Cookies card even for admins", async () => {
    render(<SettingsPage />);
    await screen.findByText("Running abc1234");
    expect(
      screen.queryByRole("heading", { name: /youtube cookies/i }),
    ).not.toBeInTheDocument();
  });

  it("shows the connected channel and links to the social apps handbook", async () => {
    render(<SettingsPage />);
    const social = within(
      screen.getByRole("region", { name: "Connected Social Accounts" }),
    );
    const youtube = within(
      await social.findByRole("article", { name: "YouTube" }),
    );
    expect(await youtube.findByText("Studio Sessions")).toBeVisible();
    expect(youtube.getByText("1 of 5 connected")).toBeVisible();
    expect(
      youtube.getByRole("link", { name: "Add another YouTube account" }),
    ).toHaveAttribute("href", "/oauth/youtube/start");
    expect(social.getByRole("link", { name: "Setup guide" })).toHaveAttribute(
      "href",
      "https://aashish-po.github.io/clip-grid/handbook/apps.html",
    );
  });

  it("offers only reconnect at five while other platforms can still connect", async () => {
    mockSettings(
      [
        ...Array.from({ length: 5 }, (_, index) => ({
          id: `tt_${index}`,
          platform: "tiktok",
          name: "TikTok account",
        })),
        { id: "ig_1", platform: "instagram", name: "@studio" },
      ],
      false,
    );
    render(<SettingsPage />);
    const tiktok = within(
      await screen.findByRole("article", { name: "TikTok" }),
    );
    expect(await tiktok.findByText("5 of 5 connected")).toBeVisible();
    const rows = tiktok.getAllByRole("listitem");
    expect(rows).toHaveLength(5);
    rows.forEach((row, index) => {
      expect(row).toHaveTextContent(`TikTok account (tt_${index})`);
    });
    expect(tiktok.getAllByRole("link")).toHaveLength(1);
    expect(
      tiktok.getByRole("link", { name: "Reconnect TikTok" }),
    ).toHaveAttribute("href", "/oauth/tiktok/start");
    const instagram = within(
      screen.getByRole("article", { name: "Instagram" }),
    );
    expect(instagram.getByText("@studio")).toBeVisible();
    expect(instagram.getByText("1 of 5 connected")).toBeVisible();
    expect(
      instagram.getByRole("link", { name: "Add another Instagram account" }),
    ).toHaveAttribute("href", "/oauth/instagram/start");
    expect(screen.getByText("0 of 5 connected")).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Connect YouTube" }),
    ).toHaveAttribute("href", "/oauth/youtube/start");
  });

  it("only disconnects the confirmed account and reloads available slots", async () => {
    const channels = Array.from({ length: 5 }, (_, index) => ({
      id: `yt_${index}`,
      platform: "youtube",
      name: "Studio",
    }));
    mockSettings(channels, false);
    const confirm = vi
      .spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    render(<SettingsPage />);
    const button = await screen.findByRole("button", {
      name: "Disconnect Studio (yt_2) from YouTube",
    });
    fireEvent.click(button);
    expect(confirm).toHaveBeenCalledWith(
      "Disconnect YouTube account Studio (yt_2) from ClipGrid?",
    );
    expect(
      vi
        .mocked(apiFetch)
        .mock.calls.some(([, opts]) => opts?.method === "DELETE"),
    ).toBe(false);

    vi.mocked(apiFetch)
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce(channels.filter(({ id }) => id !== "yt_2"));
    fireEvent.click(button);
    expect(apiFetch).toHaveBeenCalledWith("/api/accounts/yt_2", {
      method: "DELETE",
    });
    expect(await screen.findByText("4 of 5 connected")).toBeVisible();
    expect(
      vi
        .mocked(apiFetch)
        .mock.calls.filter(([path]) => path === "/api/accounts"),
    ).toHaveLength(2);
    expect(screen.queryByText("Studio (yt_2)")).not.toBeInTheDocument();
    expect(screen.getByText("Studio (yt_3)")).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Add another YouTube account" }),
    ).toBeVisible();
  });

  it("keeps the account connected and shows the pending post guard", async () => {
    const reason =
      "Cancel pending posts or wait for publishing to finish before disconnecting this account.";
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<SettingsPage />);
    const button = await screen.findByRole("button", {
      name: "Disconnect Studio Sessions from YouTube",
    });
    vi.mocked(apiFetch).mockRejectedValueOnce(new Error(reason));
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent(reason);
    expect(screen.getByText("1 of 5 connected")).toBeVisible();
    expect(button).toBeEnabled();
  });

  it("explains why desktop controls are unavailable and disables both actions", async () => {
    render(<SettingsPage />);
    expect(
      await screen.findByText("Desktop controls require a local connection."),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Create shortcut" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Close ClipGrid" }),
    ).toBeDisabled();
  });

  it("shows the installed version and blocks another update until restart", async () => {
    render(<SettingsPage />);
    await screen.findByText("Installed abc1234");
    fireEvent.click(screen.getByRole("button", { name: "Update ClipGrid" }));
    expect(await screen.findByText("Installed def5678")).toBeVisible();
    expect(screen.getByText("Running abc1234")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Restart required" }),
    ).toBeDisabled();
  });
});

const fetchUsage = vi.mocked(apiFetch);
const row = {
  provider: "openai",
  model_id: "primary",
  requests: 4,
  input_tokens: 800,
  output_tokens: 200,
  cached_tokens: 400,
  avg_latency_ms: 500,
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  fetchUsage.mockReset();
});

it("shows attempt counts, legacy rows and request-weighted latency", async () => {
  fetchUsage.mockResolvedValue({
    usage: [
      { ...row, failed_requests: 2, fallback_requests: 0 },
      { ...row, model_id: "legacy", requests: 1, avg_latency_ms: 3000 },
    ],
  });
  render(<AIUsageSummaryCard />);
  const primary = await screen.findByRole("row", { name: /primary/ });
  expect(within(primary).getByRole("cell", { name: "2" })).toBeVisible();
  expect(within(primary).getByRole("cell", { name: "0" })).toBeVisible();
  const legacy = screen.getByRole("row", { name: /legacy/ });
  const cells = within(legacy).getAllByRole("cell");
  expect(cells[2]).toHaveTextContent("—");
  expect(cells[3]).toHaveTextContent("—");
  expect(screen.getByText("1.00s")).toBeVisible();
  expect(screen.getByText("2,000")).toBeVisible();
  expect(screen.getByText(/each retry or fallback/i)).toBeVisible();
});

it("cancels the previous task and keeps the filter on manual refresh", async () => {
  fetchUsage
    .mockResolvedValueOnce({ usage: [row] })
    .mockResolvedValueOnce({ usage: [] })
    .mockResolvedValueOnce({
      usage: [{ ...row, model_id: "backup", fallback_requests: 3 }],
    });
  render(<AIUsageSummaryCard />);
  await screen.findByText("primary");
  fireEvent.click(screen.getByRole("button", { name: "Captions" }));
  expect(fetchUsage.mock.calls[0][1]?.signal?.aborted).toBe(true);
  expect(screen.queryByText("primary")).toBeNull();
  await screen.findByText(/No AI calls recorded for "captions"/);
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  const backup = await screen.findByRole("row", { name: /backup/ });
  expect(within(backup).getByRole("cell", { name: "3" })).toBeVisible();
  expect(fetchUsage.mock.calls.map(([path]) => path)).toEqual([
    "/api/ai/usage",
    "/api/ai/usage?task=captions",
    "/api/ai/usage?task=captions",
  ]);
});

it("polls only while visible, preserves rows during refresh and cleans up", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  let resolve!: (data: unknown) => void;
  const pending = new Promise((done) => {
    resolve = done;
  });
  fetchUsage
    .mockResolvedValueOnce({ usage: [row] })
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce({ usage: [] });
  const { unmount } = render(<AIUsageSummaryCard />);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });
  expect(fetchUsage).toHaveBeenCalledTimes(2);
  expect(screen.getByText("primary")).toBeVisible();
  await act(async () => resolve({ usage: [{ ...row, model_id: "updated" }] }));
  expect(screen.getByText("updated")).toBeVisible();
  hidden.mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(fetchUsage).toHaveBeenCalledTimes(2);
  hidden.mockReturnValue(false);
  await act(async () => {
    fireEvent(document, new Event("visibilitychange"));
  });
  expect(screen.getByText(/No AI calls recorded/)).toBeVisible();
  unmount();
  expect(fetchUsage.mock.calls[2][1]?.signal?.aborted).toBe(true);
  fireEvent(document, new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(30_000);
  expect(fetchUsage).toHaveBeenCalledTimes(3);
});

describe("estimateRowCostUsd", () => {
  describe("standard hosted model pricing", () => {
    it("calculates uncached input and output token costs accurately", () => {
      // gpt-4o: $2.50 / 1M input, $10.00 / 1M output
      const cost = estimateRowCostUsd({
        provider: "openai",
        modelId: "gpt-4o",
        inputTokens: 400_000, // 0.4M * $2.50 = $1.00
        outputTokens: 150_000, // 0.15M * $10.00 = $1.50
        cachedTokens: 0,
      });

      expect(cost).toBeCloseTo(2.5, 6);
    });

    it("calculates costs across Anthropic and Google Gemini models", () => {
      // claude-sonnet-4-6: $3.00 / 1M input, $15.00 / 1M output
      const claudeCost = estimateRowCostUsd({
        provider: "anthropic",
        modelId: "claude-sonnet-4-6",
        inputTokens: 1_000_000,
        outputTokens: 200_000,
        cachedTokens: 0,
      });
      expect(claudeCost).toBeCloseTo(6.0, 6);

      // gemini-2.5-flash: $0.15 / 1M input, $0.60 / 1M output
      const geminiCost = estimateRowCostUsd({
        provider: "google",
        modelId: "gemini-2.5-flash",
        inputTokens: 2_000_000,
        outputTokens: 500_000,
        cachedTokens: 0,
      });
      expect(geminiCost).toBeCloseTo(0.6, 6);
    });
  });

  describe("cached token discounts", () => {
    it("applies model-specific cached multipliers (0.5x for OpenAI, 0.1x for Anthropic)", () => {
      // gpt-4o: $2.50 / 1M input, cachedMultiplier = 0.5 ($1.25 / 1M)
      // 1,000,000 total input = 200,000 uncached ($0.50) + 800,000 cached ($1.00) = $1.50
      const openaiCached = estimateRowCostUsd({
        provider: "openai",
        modelId: "gpt-4o",
        inputTokens: 1_000_000,
        outputTokens: 0,
        cachedTokens: 800_000,
      });
      expect(openaiCached).toBeCloseTo(1.5, 6);

      // claude-sonnet-4-6: $3.00 / 1M input, cachedMultiplier = 0.1 ($0.30 / 1M)
      // 1,000,000 total input = 0 uncached + 1,000,000 cached ($0.30)
      const anthropicCached = estimateRowCostUsd({
        provider: "anthropic",
        modelId: "claude-sonnet-4-6",
        inputTokens: 1_000_000,
        outputTokens: 0,
        cachedTokens: 1_000_000,
      });
      expect(anthropicCached).toBeCloseTo(0.3, 6);
    });

    it("clamps uncached input tokens at 0 if cachedTokens exceeds inputTokens", () => {
      const cost = estimateRowCostUsd({
        provider: "gemini",
        modelId: "gemini-2.5-pro",
        inputTokens: 100_000,
        outputTokens: 0,
        cachedTokens: 150_000, // Malformed telemetry guard
      });

      // Uncached clamped to 0; 150k * $1.25/1M * 0.25 = $0.046875
      expect(cost).toBeCloseTo(0.046875, 6);
    });
  });

  describe("local provider $0.00 handling", () => {
    it.each(["ollama", "lmstudio", "OLLAMA", " LMStudio "])(
      'returns exactly 0 for local provider "%s" regardless of model ID or token count',
      (provider) => {
        const cost = estimateRowCostUsd({
          provider,
          modelId: "qwen2.5-coder-7b-instruct",
          inputTokens: 5_000_000,
          outputTokens: 1_200_000,
          cachedTokens: 500_000,
        });

        expect(cost).toBe(0);
      },
    );
  });

  describe("model ID normalization & prefix matching", () => {
    it("strips vendor prefixes (openai/, anthropic/, google/) from relay model IDs", () => {
      const cost = estimateRowCostUsd({
        provider: "custom",
        modelId: "openai/gpt-4o-mini",
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // gpt-4o-mini: $0.15 + $0.60 = $0.75
      expect(cost).toBeCloseTo(0.75, 6);
    });

    it("strips trailing -YYYYMMDD date snapshot suffixes", () => {
      const cost = estimateRowCostUsd({
        provider: "anthropic",
        modelId: "claude-haiku-4-5-20251001",
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // claude-haiku-4-5: $0.80 + $4.00 = $4.80
      expect(cost).toBeCloseTo(4.8, 6);
    });

    it("matches versioned suffixes via prefix fallback (e.g., gemini-2.5-flash-preview)", () => {
      const cost = estimateRowCostUsd({
        provider: "google",
        modelId: "gemini-2.5-flash-preview-05-20",
        inputTokens: 1_000_000,
        outputTokens: 1_000_000,
        cachedTokens: 0,
      });

      // gemini-2.5-flash: $0.15 + $0.60 = $0.75
      expect(cost).toBeCloseTo(0.75, 6);
    });
  });

  describe("unknown model fallbacks", () => {
    it("returns null for unrecognized custom or fine-tuned models on hosted providers", () => {
      const cost = estimateRowCostUsd({
        provider: "custom",
        modelId: "ft:my-org:custom-clip-scorer-v2",
        inputTokens: 250_000,
        outputTokens: 50_000,
        cachedTokens: 0,
      });

      expect(cost).toBeNull();
    });
  });
});

describe("formatUsd", () => {
  it("formats null as an em-dash placeholder", () => {
    expect(formatUsd(null)).toBe("—");
  });

  it("formats zero exactly as $0.00", () => {
    expect(formatUsd(0)).toBe("$0.00");
  });

  it("formats non-zero sub-cent amounts as <$0.01", () => {
    expect(formatUsd(0.0001)).toBe("<$0.01");
    expect(formatUsd(0.0099)).toBe("<$0.01");
  });

  it("formats standard dollar amounts with two decimal places and thousands separators", () => {
    expect(formatUsd(0.01)).toBe("$0.01");
    expect(formatUsd(4.256)).toBe("$4.26");
    expect(formatUsd(1284.5)).toBe("$1,284.50");
  });
});
