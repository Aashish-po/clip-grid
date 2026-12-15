// @vitest-environment jsdom
/* Check destination selection for publishing.

Use accounts with similar names and unavailable connections to exercise the post
dialog and scheduler.
*/
import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import SchedulerPage from "../pages/Scheduler";
import PostClipsDialog from "./PostClipsDialog";

vi.mock("../lib/api", () => ({
  apiFetch: vi.fn(),
  ApiError: class extends Error {},
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const accountIds = ["yt1", "yt2", "tt1"];
const capabilities = {
  platforms: [
    { id: "youtube", label: "YouTube" },
    { id: "tiktok", label: "TikTok" },
  ],
  accounts: [...accountIds, "other", "offline"].map((id) => ({
    id,
    platform: id.startsWith("yt") ? "youtube" : "tiktok",
    displayName: id.startsWith("yt")
      ? "Studio"
      : id === "tt1"
        ? "Highlights"
        : id,
    publishingAvailable: id !== "offline",
    reason: id === "offline" ? "Reconnect account" : "",
  })),
};
const clip = {
  id: "c",
  title: "Final play",
  start: 0,
  end: 10,
  score: 90,
  status: "done",
  version: 4,
};
const postPath = "/api/jobs/j/clips/c/post";

function mockQueue(ids = accountIds) {
  const deliveries = ids.map((accountId, i) => ({
    id: `delivery-${i}`,
    jobId: "j",
    clipId: "c",
    accountId,
    platform: capabilities.accounts[i].platform,
    state: i === 1 ? "pending_review" : "scheduled",
    decision: { message: "Review required" },
    replayed: false,
  }));
  const requests: { path: string; body: unknown }[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/jobs") return [{ id: "j", clips: [clip] }];
    if (path === "/api/creator-profiles") return [];
    if (path.startsWith("/api/schedule?")) {
      return {
        capabilities,
        items: requests.length ? deliveries : [],
        nextCursor: null,
      };
    }
    if (options?.method !== "POST")
      throw new Error(`Unexpected request ${path}`);
    requests.push({ path, body: JSON.parse(String(options.body)) });
    if (path === postPath)
      return { deliveries, queuedCount: ids.length - 1, pendingReviewCount: 1 };
    if (path === "/api/schedule")
      return { items: deliveries, createdCount: ids.length, replayedCount: 0 };
    throw new Error(`Unexpected POST ${path}`);
  });
  return requests;
}

async function selectAccounts() {
  const group = within(
    await screen.findByRole("group", {
      name: /Publishing accounts .*0 selected/,
    }),
  );
  expect(group.getAllByRole("checkbox", { checked: false })).toHaveLength(5);
  expect(
    group.getByRole("checkbox", { name: /Reconnect account/ }),
  ).toBeDisabled();
  for (const name of [
    "YouTube Studio (yt1)",
    "YouTube Studio (yt2)",
    "TikTok Highlights (tt1)",
  ]) {
    fireEvent.click(group.getByRole("checkbox", { name }));
  }
  expect(
    group.getByRole("group", { name: /YouTube .*2 selected/ }),
  ).toBeVisible();
  expect(
    group.getByRole("group", { name: /TikTok .*1 selected/ }),
  ).toBeVisible();
  expect(group.getByText(/1 clip .*3 accounts = 3 deliveries/)).toBeVisible();
}

it.each([2, 3])(
  "queues only the %i checked accounts in one immediate request",
  async (count) => {
    const ids = accountIds.slice(0, count);
    const requests = mockQueue(ids);
    const complete = vi.fn();
    render(
      <MemoryRouter>
        <PostClipsDialog
          clips={[
            {
              ...clip,
              clip,
              jobId: "j",
              clipId: "c",
              clipVersion: 4,
              creator: null,
              duration: 10,
            },
          ]}
          onComplete={complete}
          onCancel={vi.fn()}
        />
      </MemoryRouter>,
    );
    const confirm = screen.getByRole("button", { name: "Queue clips" });
    expect(confirm).toBeDisabled();
    await selectAccounts();
    if (count === 2)
      fireEvent.click(screen.getByRole("checkbox", { name: /Highlights/ }));
    expect(
      screen.getByRole("group", {
        name: new RegExp(`Publishing accounts .*${count} selected`),
      }),
    ).toBeVisible();
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(complete).toHaveBeenCalledWith(
        ["j:c"],
        count === 2
          ? "1 delivery queued. 1 delivery needs review."
          : "2 deliveries queued. 1 delivery needs review.",
        [],
      ),
    );
    expect(requests).toEqual([
      { path: postPath, body: { accountIds: ids, expectedClipVersion: 4 } },
    ]);
  },
);

it.each(["Schedule", "Post now"])(
  "%s keeps each account's delivery and controls separate",
  async (mode) => {
    const requests = mockQueue();
    render(
      <MemoryRouter>
        <SchedulerPage />
      </MemoryRouter>,
    );
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "Schedule clips" }))[0],
    );
    fireEvent.click(
      await screen.findByRole("checkbox", { name: /Final play/ }),
    );
    expect(screen.getByRole("button", { name: "Schedule (0)" })).toBeDisabled();
    await selectAccounts();
    const time = "2032-06-15T12:30";
    fireEvent.change(screen.getByLabelText("Local date and time"), {
      target: { value: time },
    });
    if (mode === "Post now")
      fireEvent.click(screen.getByRole("button", { name: mode }));
    fireEvent.click(screen.getByRole("button", { name: `${mode} (3)` }));
    const scheduled = within(
      await screen.findByRole("article", { name: /Studio \(yt1\)/ }),
    );
    expect(scheduled.getByText("Scheduled")).toBeVisible();
    expect(scheduled.getByRole("button", { name: "Reschedule" })).toBeEnabled();
    const review = within(
      screen.getByRole("article", { name: /Studio \(yt2\)/ }),
    );
    expect(review.getByText("Needs review")).toBeVisible();
    expect(review.getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(
      screen.getByRole("article", { name: /Highlights \(tt1\) .*TikTok/ }),
    ).toBeVisible();
    const body = { accountIds, expectedClipVersion: 4 };
    expect(requests).toEqual([
      mode === "Post now"
        ? { path: postPath, body }
        : {
            path: "/api/schedule",
            body: {
              ...body,
              jobId: "j",
              clipId: "c",
              scheduledFor: new Date(time).toISOString(),
            },
          },
    ]);
  },
);
