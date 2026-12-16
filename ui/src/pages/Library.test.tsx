/* Check library actions.

Hide actions for an empty library and verify that rejection uses the stable clip
ID before refreshing. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import Library from "./Library";
import { apiFetch, usePoll } from "../lib/api";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn(), usePoll: vi.fn() }));

it("shows the empty library without clip actions", () => {
  vi.mocked(usePoll).mockReturnValue({
    data: { clips: [], unaddressableCount: 0 },
    loading: false,
    error: "",
    reload: vi.fn(),
  });
  render(
    <MemoryRouter>
      <Library />
    </MemoryRouter>,
  );
  expect(screen.getByText("No clips yet")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Post" })).toBeNull();
});

it("rejects by stable clip ID and refreshes", async () => {
  const reload = vi.fn();
  const clips = [
    {
      jobId: "j",
      clipId: "c",
      title: "Highlight",
      clip: { id: "c" },
      duration: 10,
      score: 80,
    },
  ];
  vi.mocked(usePoll).mockReturnValue({
    data: { clips, unaddressableCount: 0 },
    loading: false,
    error: "",
    reload,
  });
  render(
    <MemoryRouter>
      <Library />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Reject"));
  await screen.findByText("Clip rejected.");
  expect(apiFetch).toHaveBeenCalledWith("/api/jobs/j/clips/c/reject", {
    method: "POST",
  });
  expect(reload).toHaveBeenCalledOnce();
});

it("falls back to the job thumbnail and explains an unavailable clip", () => {
  const clips = [
    {
      jobId: "j",
      clipId: "c",
      title: "Failed highlight",
      clipVersion: 0,
      clip: { id: "c", cover: "c.jpg", status: "error" },
      duration: 10,
      score: 80,
    },
  ];
  vi.mocked(usePoll).mockReturnValue({
    data: { clips, unaddressableCount: 0 },
    loading: false,
    error: "",
    reload: vi.fn(),
  });
  render(
    <MemoryRouter>
      <Library />
    </MemoryRouter>,
  );
  fireEvent.error(screen.getByRole("img", { name: "Failed highlight" }));
  expect(screen.getByRole("img", { name: "Failed highlight" })).toHaveAttribute(
    "src",
    "/media/j/thumb.jpg",
  );
  fireEvent.error(screen.getByRole("img", { name: "Failed highlight" }));
  expect(screen.queryByRole("img", { name: "Failed highlight" })).toBeNull();
  expect(screen.getByText("Clip could not be created")).toBeVisible();
});
