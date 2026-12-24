/* Check campaign edits, participation, and earnings views. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Campaigns from "./Campaigns";

vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  apiFetch: vi.fn(),
}));

it("reloads an edited campaign from the server", async () => {
  let campaign = {
    key: "own-1",
    source: "own",
    id: "own-1",
    title: "Original",
    mine: true,
    ready: true,
    platforms: [],
    hashtags: [],
    brand: "Brand",
    category: "",
    about: "Brief",
    brief: "Brief",
    budget: 5,
    spent: 0,
    left: 5,
    creators: 0,
    verified: false,
    apply: false,
    launched: 0,
    thumb: "",
    logo: "",
    rate: 1,
    pool: false,
    url: "",
    color: 0,
    imported_id: "",
  };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/status") return { max_clip_mb: 100 };
    if (path === "/api/campaigns/own-1" && options?.method === "PUT") {
      campaign = { ...campaign, title: JSON.parse(String(options.body)).name };
      return campaign;
    }
    return { campaigns: [campaign], source: "own", own: 1, public: false };
  });
  const view = render(
    <MemoryRouter>
      <Campaigns />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByLabelText("Name"), {
    target: { value: "Updated" },
  });
  fireEvent.click(screen.getByText("Save campaign"));
  await screen.findByText("Campaign saved.");
  view.unmount();
  render(
    <MemoryRouter>
      <Campaigns />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Updated")).toBeVisible();
});

it("joins a campaign optimistically and loads earnings lazily", async () => {
  const baseCampaign = {
    key: "abcd1234",
    source: "own",
    id: "abcd1234",
    title: "Summer Clips",
    mine: true,
    ready: true,
    platforms: ["YouTube"],
    hashtags: ["#summer"],
    brand: "Acme",
    category: "",
    about: "Make shorts",
    brief: "Make shorts",
    budget: 500,
    spent: 0,
    left: 500,
    creators: 10,
    verified: false,
    apply: false,
    launched: 0,
    thumb: "",
    logo: "",
    rate: 5,
    pool: false,
    url: "",
    color: 0,
    imported_id: "",
  };
  const earningsCalls: string[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/status") return { max_clip_mb: 100 };
    if (path === "/api/campaigns/abcd1234/join" && options?.method === "POST") {
      return {
        campaign_key: "abcd1234",
        campaign: {
          ...baseCampaign,
          membership: {
            status: "joined",
            joined_at: "2026-12-24T00:00:00Z",
            submissions: [],
          },
          requirements: {
            min_duration_sec: 15,
            max_duration_sec: 60,
            aspect_ratio: "9:16",
            required_hashtags: ["#summer"],
          },
        },
        membership: {
          status: "joined",
          joined_at: "2026-12-24T00:00:00Z",
          submissions: [],
        },
      };
    }
    if (path.startsWith("/api/campaigns/earnings")) {
      earningsCalls.push(path);
      return {
        total_estimated_cents: 1200,
        pending_cents: 0,
        payable_cents: 0,
        paid_cents: 0,
        currency: "USD",
        entries: [
          {
            id: "earn_1",
            campaign_key: "abcd1234",
            campaign_title: "Summer Clips",
            brand: "Acme",
            submission_id: "sub_abc12345",
            platform: "youtube",
            post_url: "https://youtube.com/shorts/1",
            views: 2400,
            rpm_cents: 500,
            amount_cents: 1200,
            status: "estimated",
            source: "manual",
            updated_at: "2026-12-24T00:00:00Z",
          },
        ],
      };
    }
    return { campaigns: [baseCampaign], source: "own", own: 1, public: false };
  });

  render(
    <MemoryRouter initialEntries={["/app/campaigns"]}>
      <Campaigns />
    </MemoryRouter>,
  );

  expect(earningsCalls).toHaveLength(0);
  fireEvent.click(await screen.findByRole("button", { name: "Join" }));
  expect(await screen.findByRole("button", { name: "Upload Clip" })).toBeVisible();

  fireEvent.click(screen.getByRole("tab", { name: "Earnings" }));
  expect(await screen.findByText("Estimated Total")).toBeVisible();
  expect(await screen.findAllByText("$12")).not.toHaveLength(0);
  expect(earningsCalls).toHaveLength(1);
});
