/* Check library actions.

Hide actions for an empty library and verify that rejection uses the stable clip
ID before refreshing. */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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

it("removes by stable clip ID through the library delete route and refreshes", async () => {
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
  await screen.findByText("Clip removed.");
  expect(apiFetch).toHaveBeenCalledWith("/api/library/j/c", {
    method: "DELETE",
  });
  expect(screen.queryByRole("heading", { name: "Highlight" })).toBeNull();
  expect(reload).toHaveBeenCalledOnce();
});

it("hides clips already marked rejected by the server", () => {
  vi.mocked(usePoll).mockReturnValue({
    data: {
      clips: [
        {
          jobId: "j",
          clipId: "c",
          title: "Rejected highlight",
          clip: { id: "c", rejected: true },
          duration: 10,
          score: 80,
        },
      ],
      unaddressableCount: 0,
    },
    loading: false,
    error: "",
    reload: vi.fn(),
  });
  render(
    <MemoryRouter>
      <Library />
    </MemoryRouter>,
  );
  expect(screen.queryByText("Rejected highlight")).toBeNull();
  expect(screen.getByText("No clips yet")).toBeVisible();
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

it.each([false, true])(
  "re-makes failed clips and handles request failure: %s",
  async (fails) => {
    const reload = vi.fn();
    vi.mocked(apiFetch).mockClear();
    let finish!: () => void;
    vi.mocked(apiFetch).mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          finish = () =>
            fails ? reject(new Error("Could not queue clip.")) : resolve({});
        }),
    );
    vi.mocked(usePoll).mockReturnValue({
      data: {
        clips: [
          {
            jobId: "job/1",
            clipId: "clip/1",
            title: "Failed highlight",
            start: 12,
            end: 22,
            duration: 10,
            clip: {
              id: "clip/1",
              status: "error",
              error: "Download timed out.",
            },
          },
        ],
        unaddressableCount: 0,
      },
      loading: false,
      error: "",
      reload,
    });
    render(
      <MemoryRouter>
        <Library />
      </MemoryRouter>,
    );
    expect(screen.getByText("Download timed out.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Save and re-make" }));
    expect(
      screen.getByRole("button", { name: "Queuing clip..." }),
    ).toBeDisabled();
    expect(apiFetch).toHaveBeenCalledWith("/api/jobs/job%2F1/clips/clip%2F1", {
      method: "PATCH",
      body: JSON.stringify({ start: 12 }),
    });
    finish();
    await screen.findByText(
      fails ? "Could not queue clip." : "Making this clip again.",
    );
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Save and re-make" }),
      ).toBeEnabled(),
    );
    expect(reload).toHaveBeenCalledTimes(fails ? 0 : 1);
  },
);
