// @vitest-environment jsdom
/* Check delivery filtering, polling and batch scheduling.

Exercise delayed responses and navigation, then verify that only failed clips
remain selected for retry. */

import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import SchedulerPage, { queueClips } from "./Scheduler";

vi.mock("../lib/api", () => ({
  apiFetch: vi.fn(),
  ApiError: class extends Error {},
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

const row = (id: string, state = "scheduled") => ({
  id,
  state,
  clipId: id,
  jobId: "job",
  platform: "youtube",
  accountId: "Studio",
  decision: { message: "Please review" },
});
const page = (
  items: ReturnType<typeof row>[],
  nextCursor: string | null = null,
) => ({
  items,
  nextCursor,
  capabilities: { platforms: [], accounts: [] },
  counts: { scheduled: 1, published: 9999 },
});

it("loads history only on demand and keeps search, priority, grouping and global status filters", async () => {
  const reads: URLSearchParams[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (path === "/api/jobs")
      return [
        {
          id: "job",
          clips: [{ id: "archive", title: "Goal", status: "done" }],
        },
      ];
    if (path === "/api/creator-profiles") return [];
    const query = new URL(path, location.href).searchParams;
    reads.push(query);
    if (query.has("state")) return page([row("archive", "published")]);
    if (query.has("cursor"))
      return page([row("next"), row("archive", "published")]);
    return page([row("next")], "more+/");
  });
  render(<SchedulerPage />);
  const more = await screen.findByRole("button", {
    name: "Load more deliveries",
  });
  expect(reads).toHaveLength(1);
  expect(reads[0].get("view")).toBe("priority");
  expect(reads[0].get("limit")).toBe("200");
  const input = screen.getByLabelText("Search deliveries");
  fireEvent.change(input, { target: { value: "goal" } });
  expect(screen.getByText(/No matches in the deliveries loaded/)).toBeVisible();
  fireEvent.click(more);
  expect(await screen.findByText("Goal")).toBeVisible();
  expect(reads[1].get("cursor")).toBe("more+/");
  fireEvent.change(input, { target: { value: "STUDIO" } });
  const rows = screen.getAllByRole("article");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Clip next");
  expect(rows[1]).toHaveTextContent("Goal");
  fireEvent.click(screen.getByRole("button", { name: "Group by status" }));
  fireEvent.click(screen.getByRole("button", { name: "Published 9999" }));
  expect(
    await screen.findByRole("heading", { name: "Published · 1" }),
  ).toBeVisible();
  expect(input).toHaveValue("STUDIO");
  expect(reads[2].get("state")).toBe("published");
  expect(reads[2].has("cursor")).toBe(false);
  expect(
    screen.getByRole("button", { name: "All deliveries 10000" }),
  ).toBeVisible();
});

it("waits for slow polls, supersedes them on cancellation and ignores stale responses", async () => {
  vi.useFakeTimers();
  const signals: AbortSignal[] = [];
  let finishPoll!: (value: unknown) => void;
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (options?.method === "DELETE") return;
    if (!path.startsWith("/api/schedule?")) return [];
    signals.push(options!.signal!);
    if (signals.length === 2)
      return new Promise((resolve) => {
        finishPoll = resolve;
      });
    return page(
      [row("one", signals.length === 1 ? "scheduled" : "cancelled")],
      "next",
    );
  });
  await act(async () => {
    render(<SchedulerPage />);
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(46_000);
  });
  expect(signals).toHaveLength(2);
  expect(vi.mocked(apiFetch).mock.calls).toHaveLength(4);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  });
  expect(signals[1].aborted).toBe(true);
  await act(async () => {
    finishPoll(page([row("stale")]));
  });
  expect(screen.getByRole("article")).toHaveTextContent("Cancelled");
  expect(screen.queryByText("Clip stale")).toBeNull();
});

it("pauses deliveries while hidden or browsing history and resumes on the first page", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  const paths: string[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (!path.startsWith("/api/schedule?")) return [];
    paths.push(path);
    return path.includes("cursor=")
      ? page([row("two")])
      : page([row("one")], "next");
  });
  render(<SchedulerPage />);
  expect(apiFetch).not.toHaveBeenCalled();
  hidden.mockReturnValue(false);
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await act(async () => {
    fireEvent.click(screen.getByText("Load more deliveries"));
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(45_000);
  });
  expect(paths).toHaveLength(2);
  expect(screen.getAllByRole("article")).toHaveLength(2);
  await act(async () => {
    fireEvent.click(screen.getByText("Resume live updates"));
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(15_000);
  });
  expect(paths).toEqual([paths[0], paths[1], paths[0], paths[0]]);
  expect(screen.getAllByRole("article")).toHaveLength(1);
});

it("aborts cursor and lookup reads on navigation", async () => {
  const signals: AbortSignal[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path.startsWith("/api/schedule?") && !path.includes("cursor="))
      return page([row("one")], "next");
    signals.push(options!.signal!);
    return new Promise(() => {});
  });
  const view = render(<SchedulerPage />);
  fireEvent.click(
    await screen.findByRole("button", { name: "Load more deliveries" }),
  );
  expect(signals).toHaveLength(3);
  view.unmount();
  expect(signals.every((signal) => signal.aborted)).toBe(true);
});

it("keeps deliveries usable and suspends bulk rejection when creator settings fail", async () => {
  let offline = true;
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (path === "/api/creator-profiles") {
      if (offline) throw new Error("Offline");
      return [{ id: "creator", post_min_score: 80 }];
    }
    if (path === "/api/jobs")
      return [
        {
          id: "job",
          creator: "creator",
          clips: [{ id: "one", score: 30, status: "done" }],
        },
      ];
    return page([row("one")]);
  });
  render(<SchedulerPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "creator score settings",
  );
  expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
  expect(screen.queryByText(/Reject below minimum/)).toBeNull();
  offline = false;
  fireEvent.click(screen.getByText("Retry creators"));
  expect(await screen.findByText("Reject below minimum (1)")).toBeEnabled();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("leaves only the failed clip checked when retrying from the dialog", async () => {
  const posts: string[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/creator-profiles") return [];
    if (path === "/api/jobs")
      return [
        {
          id: "j",
          clips: ["first", "second"].map((id) => ({ id, status: "done" })),
        },
      ];
    if (path.startsWith("/api/schedule?"))
      return {
        ...page([]),
        capabilities: {
          platforms: [{ id: "youtube", label: "YouTube" }],
          accounts: [
            {
              id: "yt",
              displayName: "Channel",
              platform: "youtube",
              publishingAvailable: true,
            },
          ],
        },
      };
    if (options?.method === "POST") posts.push(path);
    if (path === "/api/schedule/batch")
      return { outcomes: [{ items: [row("first")] }, { error: "Busy" }] };
    return { deliveries: [row("second")] };
  });
  render(
    <MemoryRouter>
      <SchedulerPage />
    </MemoryRouter>,
  );
  fireEvent.click(
    (await screen.findAllByRole("button", { name: "Schedule clips" }))[0],
  );
  const first = await screen.findByRole("checkbox", { name: /first/ });
  const second = screen.getByRole("checkbox", { name: /second/ });
  fireEvent.click(first);
  fireEvent.click(second);
  fireEvent.click(screen.getByRole("checkbox", { name: /Channel/ }));
  fireEvent.click(screen.getByRole("button", { name: "Post now" }));
  fireEvent.click(screen.getByRole("button", { name: "Post now (2)" }));
  await waitFor(() => expect(first).not.toBeChecked());
  expect(second).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Post now (1)" }));
  await waitFor(() =>
    expect(posts).toEqual([
      "/api/schedule/batch",
      "/api/jobs/j/clips/second/post",
    ]),
  );
});

it("sends ordered batches and keeps only unsuccessful clips selected", async () => {
  const clips = Array.from({ length: 22 }, (_, i) => ({
    jobId: "video123",
    key: "key" + i,
    id: String(i),
    version: i,
  }));
  const requests: number[] = [];
  vi.mocked(apiFetch).mockImplementation(async (url, options) => {
    expect(url).toBe("/api/schedule/batch");
    const body = JSON.parse(String(options?.body));
    expect(body.scheduledFor).toBeNull();
    requests.push(body.clips.length);
    return {
      outcomes: body.clips.map(({ clipId }: { clipId: string }) =>
        clipId === "1"
          ? { error: "Still rendering" }
          : { items: [{ id: clipId }] },
      ),
    };
  });
  const { results, failures } = await queueClips(clips, ["yt_1"], "");
  expect(requests).toEqual([20, 2]);
  expect(results.map((item) => item.id)).toEqual(
    clips.filter((c) => c.id !== "1").map((c) => c.id),
  );
  expect([...failures.keys()]).toEqual(["key1"]);
  vi.mocked(apiFetch).mockResolvedValueOnce({ deliveries: [{ id: "1" }] });
  await queueClips(
    clips.filter((clip) => failures.has(clip.key)),
    ["yt_1"],
    "",
  );
  expect(apiFetch).toHaveBeenCalledTimes(3);
  expect(apiFetch).toHaveBeenLastCalledWith(
    "/api/jobs/video123/clips/1/post",
    expect.objectContaining({ method: "POST" }),
  );
});
