/* Check creator profile updates.

Verify that the page refreshes the profile after an edit. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Creators from "./Creators";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

it("refreshes the profile after editing", async () => {
  const profile = {
    id: "one",
    name: "First",
    channel: "https://twitch.tv/first",
  };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (options?.method === "PUT" && path === "/api/creator-profiles/one") {
      profile.name = JSON.parse(String(options.body)).name;
      return profile;
    }
    return [{ ...profile }];
  });
  render(
    <MemoryRouter>
      <Creators />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByLabelText("Edit First"));
  fireEvent.change(screen.getByDisplayValue("First"), {
    target: { value: "Second" },
  });
  fireEvent.click(screen.getByText("Save Changes"));
  expect(await screen.findByLabelText("Edit Second")).toBeVisible();
  expect(apiFetch).toHaveBeenLastCalledWith("/api/creator-profiles");
});
