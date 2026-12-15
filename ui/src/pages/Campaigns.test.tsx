/* Check campaign edits.

Reload the campaign from the server to verify that the page displays the saved
values.
 */

import { fireEvent, render, screen } from "@testing-library/react";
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
    title: "Original",
    mine: true,
    ready: true,
    platforms: [],
    hashtags: [],
    brand: "Brand",
    brief: "Brief",
    budget: 5,
    rate: 1,
    url: "",
  };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/campaigns/own-1" && options?.method === "PUT") {
      campaign = { ...campaign, title: JSON.parse(String(options.body)).name };
      return campaign;
    }
    return { campaigns: [campaign], source: "own", own: 1, public: false };
  });
  const view = render(<Campaigns />);
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByLabelText("Name"), {
    target: { value: "Updated" },
  });
  fireEvent.click(screen.getByText("Save campaign"));
  await screen.findByText("Campaign saved.");
  view.unmount();
  render(<Campaigns />);
  expect(await screen.findByText("Updated")).toBeVisible();
});
