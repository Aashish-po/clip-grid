import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import SettingsPage from "./Settings";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

function mockSettings(
  accounts = [{ id: "channel-1", platform: "youtube", name: "Studio Sessions" }],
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
    const youtube = within(await social.findByRole("article", { name: "YouTube" }));
    expect(await youtube.findByText("Studio Sessions")).toBeVisible();
    expect(youtube.getByText("1 of 5 connected")).toBeVisible();
    expect(youtube.getByRole("link", { name: "Add another YouTube account" }))
      .toHaveAttribute("href", "/oauth/youtube/start");
    expect(social.getByRole("link", { name: "Setup guide" })).toHaveAttribute(
      "href",
      "https://aashish-po.github.io/clip-grid/handbook/apps.html",
    );
  });

  it("offers only reconnect at five while other platforms can still connect", async () => {
    mockSettings([
      ...Array.from({ length: 5 }, (_, index) => ({
        id: `tt_${index}`,
        platform: "tiktok",
        name: "TikTok account",
      })),
      { id: "ig_1", platform: "instagram", name: "@studio" },
    ], false);
    render(<SettingsPage />);
    const tiktok = within(await screen.findByRole("article", { name: "TikTok" }));
    expect(await tiktok.findByText("5 of 5 connected")).toBeVisible();
    const rows = tiktok.getAllByRole("listitem");
    expect(rows).toHaveLength(5);
    rows.forEach((row, index) => {
      expect(row).toHaveTextContent(`TikTok account (tt_${index})`);
    });
    expect(tiktok.getAllByRole("link")).toHaveLength(1);
    expect(tiktok.getByRole("link", { name: "Reconnect TikTok" }))
      .toHaveAttribute("href", "/oauth/tiktok/start");
    const instagram = within(screen.getByRole("article", { name: "Instagram" }));
    expect(instagram.getByText("@studio")).toBeVisible();
    expect(instagram.getByText("1 of 5 connected")).toBeVisible();
    expect(instagram.getByRole("link", { name: "Add another Instagram account" }))
      .toHaveAttribute("href", "/oauth/instagram/start");
    expect(screen.getByText("0 of 5 connected")).toBeVisible();
    expect(screen.getByRole("link", { name: "Connect YouTube" }))
      .toHaveAttribute("href", "/oauth/youtube/start");
  });

  it("only disconnects the confirmed account and reloads available slots", async () => {
    const channels = Array.from({ length: 5 }, (_, index) => ({
      id: `yt_${index}`,
      platform: "youtube",
      name: "Studio",
    }));
    mockSettings(channels, false);
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    render(<SettingsPage />);
    const button = await screen.findByRole("button", { name: "Disconnect Studio (yt_2) from YouTube" });
    fireEvent.click(button);
    expect(confirm).toHaveBeenCalledWith("Disconnect YouTube account Studio (yt_2) from ClipGrid?");
    expect(vi.mocked(apiFetch).mock.calls.some(([, opts]) => opts?.method === "DELETE")).toBe(false);

    vi.mocked(apiFetch)
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce(channels.filter(({ id }) => id !== "yt_2"));
    fireEvent.click(button);
    expect(apiFetch).toHaveBeenCalledWith("/api/accounts/yt_2", { method: "DELETE" });
    expect(await screen.findByText("4 of 5 connected")).toBeVisible();
    expect(vi.mocked(apiFetch).mock.calls.filter(([path]) => path === "/api/accounts")).toHaveLength(2);
    expect(screen.queryByText("Studio (yt_2)")).not.toBeInTheDocument();
    expect(screen.getByText("Studio (yt_3)")).toBeVisible();
    expect(screen.getByRole("link", { name: "Add another YouTube account" })).toBeVisible();
  });

  it("keeps the account connected and shows the pending post guard", async () => {
    const reason = "Cancel pending posts or wait for publishing to finish before disconnecting this account.";
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<SettingsPage />);
    const button = await screen.findByRole("button", { name: "Disconnect Studio Sessions from YouTube" });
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
