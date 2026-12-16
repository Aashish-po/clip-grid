/* Check links to individual clips.

Verify focus and selection after polling and clear the URL parameter so later
refreshes respect deselection. */

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import InboxPage from "./Inbox";
import { apiFetch, usePoll } from "../lib/api";
import type { ClipItem } from "../lib/clips";

vi.mock("../lib/api", () => ({
  apiFetch: vi.fn(),
  usePoll: vi.fn(),
}));

vi.mock("../components/PostClipsDialog", () => ({
  default: () => <div data-testid="post-clips-dialog" />,
}));

const MOCK_CLIPS: ClipItem[] = [
  {
    jobId: "job_100",
    clipId: "clip_live_1",
    title: "Opening Keynote Highlight",
    creator: "DevChannel",
    start: 10,
    end: 40,
    duration: 30,
    score: 0.88,
    clip: {
      id: "clip_live_1",
      start: 10,
      end: 40,
      file: "/media/job_100/clip_live_1.mp4",
      thumb: "/media/job_100/clip_live_1_thumb.jpg",
      cover: "/media/job_100/clip_live_1_cover.jpg",
    },
  } as ClipItem,
  {
    jobId: "job_200",
    clipId: "clip_live_2",
    title: "Clutch Boss Fight",
    creator: "SpeedGamer",
    start: 120,
    end: 180,
    duration: 60,
    score: 0.94,
    clip: {
      id: "clip_live_2",
      start: 120,
      end: 180,
      file: "/media/job_200/clip_live_2.mp4",
      thumb: "/media/job_200/clip_live_2_thumb.jpg",
      cover: "/media/job_200/clip_live_2_cover.jpg",
    },
  } as ClipItem,
];

function SearchParamsSpy() {
  const location = useLocation();
  return <span data-testid="current-search">{location.search}</span>;
}

function renderInbox(initialEntry = "/app/inbox?clipId=clip_live_2") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route
          path="/app/inbox"
          element={
            <>
              <InboxPage />
              <SearchParamsSpy />
            </>
          }
        />
        <Route path="/app/dashboard" element={<div>Dashboard</div>} />
        <Route path="/app/studio" element={<div>Studio</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();

  Element.prototype.scrollIntoView = vi.fn();
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(
    (cb: FrameRequestCallback) => {
      cb(performance.now());
      return 0;
    },
  );

  vi.mocked(usePoll).mockReturnValue({
    data: { clips: MOCK_CLIPS },
    loading: false,
    error: null,
    reload: vi.fn(),
  } as unknown as ReturnType<typeof usePoll>);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it.each([1, 2])("refreshes once after rejecting %i clip(s)", async (count) => {
  const reload = vi.fn();
  vi.mocked(usePoll).mockReturnValue({
    data: { clips: MOCK_CLIPS, failures: [] },
    loading: false,
    error: "",
    reload,
  });
  renderInbox("/app/inbox");
  if (count === 1) fireEvent.click(screen.getAllByText("Reject")[0]);
  else {
    for (const checkbox of screen.getAllByRole("checkbox"))
      fireEvent.click(checkbox);
    fireEvent.click(screen.getByText("Reject Selected"));
  }
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
  expect(apiFetch).toHaveBeenCalledTimes(count);
  expect(apiFetch).toHaveBeenCalledWith(
    expect.stringMatching(/\/clips\/clip_live_\d\/reject$/),
    expect.objectContaining({ method: "POST" }),
  );
});

it.each(["", "Offline"])(
  "distinguishes an empty inbox from a failed read: %s",
  (error) => {
    vi.mocked(usePoll).mockReturnValue({
      data: { clips: [], failures: [] },
      loading: false,
      error,
      reload: vi.fn(),
    });
    renderInbox("/app/inbox");
    expect(
      screen.getByText(
        error ? /Could not load inbox: Offline/ : "Inbox is empty",
      ),
    ).toBeVisible();
  },
);

it("directs an offline-channel failure to Live Console", () => {
  vi.mocked(usePoll).mockReturnValue({
    data: {
      clips: [],
      failures: [
        {
          id: "offline",
          title: "Channel",
          error: "This channel is offline. Start recording when it goes live.",
        },
      ],
    },
    loading: false,
    error: "",
    reload: vi.fn(),
  });
  renderInbox("/app/inbox");
  expect(
    screen.getByRole("link", { name: "Open Live Console" }),
  ).toHaveAttribute("href", "/app/live-console");
});

describe("InboxPage ?clipId= deep linking", () => {
  it("auto-selects, highlights, scrolls to, and focuses the matching clip from ?clipId=", async () => {
    renderInbox("/app/inbox?clipId=clip_live_2");

    const targetCard = await screen.findByRole("article", {
      name: "Clutch Boss Fight",
    });
    expect(targetCard.className).toContain("border-primary-500");

    const targetCheckbox = screen.getByRole("checkbox", {
      name: "Select Clutch Boss Fight",
    });
    expect(targetCheckbox).toBeChecked();

    const otherCheckbox = screen.getByRole("checkbox", {
      name: "Select Opening Keynote Highlight",
    });
    expect(otherCheckbox).not.toBeChecked();

    expect(screen.getByText("1 clip selected")).toBeInTheDocument();
    expect(
      screen.getByText(
        'Highlighted clip "Clutch Boss Fight" from Live Console.',
      ),
    ).toBeInTheDocument();

    expect(Element.prototype.scrollIntoView).toHaveBeenCalledWith({
      behavior: "smooth",
      block: "center",
    });
    expect(document.activeElement).toBe(targetCard);
  });

  it("clears ?clipId= from the URL so subsequent polls or user deselection do not re-select it", async () => {
    renderInbox("/app/inbox?clipId=clip_live_2");

    await screen.findByText("1 clip selected");

    await waitFor(() => {
      expect(screen.getByTestId("current-search")).toHaveTextContent("");
    });

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));

    expect(screen.queryByText("1 clip selected")).not.toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: "Select Clutch Boss Fight" }),
    ).not.toBeChecked();
  });

  it("waits until initial inbox polling finishes before selecting ?clipId=", async () => {
    const reloadMock = vi.fn();

    vi.mocked(usePoll).mockReturnValueOnce({
      data: null,
      loading: true,
      error: null,
      reload: reloadMock,
    } as unknown as ReturnType<typeof usePoll>);

    const { rerender } = render(
      <MemoryRouter initialEntries={["/app/inbox?clipId=clip_live_1"]}>
        <Routes>
          <Route
            path="/app/inbox"
            element={
              <>
                <InboxPage />
                <SearchParamsSpy />
              </>
            }
          />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText(/Loading inbox/i)).toBeInTheDocument();
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();

    vi.mocked(usePoll).mockReturnValue({
      data: { clips: MOCK_CLIPS },
      loading: false,
      error: null,
      reload: reloadMock,
    } as unknown as ReturnType<typeof usePoll>);

    rerender(
      <MemoryRouter initialEntries={["/app/inbox?clipId=clip_live_1"]}>
        <Routes>
          <Route
            path="/app/inbox"
            element={
              <>
                <InboxPage />
                <SearchParamsSpy />
              </>
            }
          />
        </Routes>
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("checkbox", {
        name: "Select Opening Keynote Highlight",
      }),
    ).toBeChecked();
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("current-search")).toHaveTextContent("");
  });

  it("shows a non-blocking waiting notice while ?clipId= is still processing, then auto-selects once a poll delivers it", async () => {
    const reloadMock = vi.fn();

    // Poll 1: clip_not_ready_yet is not in /api/inbox yet
    vi.mocked(usePoll).mockReturnValue({
      data: { clips: MOCK_CLIPS },
      loading: false,
      error: null,
      reload: reloadMock,
    } as unknown as ReturnType<typeof usePoll>);

    const { rerender } = render(
      <MemoryRouter initialEntries={["/app/inbox?clipId=clip_live_3"]}>
        <Routes>
          <Route
            path="/app/inbox"
            element={
              <>
                <InboxPage />
                <SearchParamsSpy />
              </>
            }
          />
        </Routes>
      </MemoryRouter>,
    );

    await screen.findByRole("article", { name: "Opening Keynote Highlight" });

    // Non-blocking notice is shown while ?clipId= remains in the URL
    expect(
      screen.getByText(/Waiting for clip "clip_live_3" to finish processing/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/clip selected/i)).not.toBeInTheDocument();
    expect(screen.getByTestId("current-search")).toHaveTextContent(
      "?clipId=clip_live_3",
    );

    // Poll 2: clip_live_3 finishes rendering and arrives in /api/inbox
    const withNewClip: ClipItem[] = [
      ...MOCK_CLIPS,
      {
        jobId: "job_300",
        clipId: "clip_live_3",
        title: "Fresh Live Highlight",
        creator: "DevChannel",
        start: 200,
        end: 245,
        duration: 45,
        score: 0.91,
        clip: {
          id: "clip_live_3",
          start: 200,
          end: 245,
          file: "/media/job_300/clip_live_3.mp4",
          thumb: "/media/job_300/clip_live_3_thumb.jpg",
          cover: "/media/job_300/clip_live_3_cover.jpg",
        },
      } as ClipItem,
    ];

    vi.mocked(usePoll).mockReturnValue({
      data: { clips: withNewClip },
      loading: false,
      error: null,
      reload: reloadMock,
    } as unknown as ReturnType<typeof usePoll>);

    rerender(
      <MemoryRouter initialEntries={["/app/inbox?clipId=clip_live_3"]}>
        <Routes>
          <Route
            path="/app/inbox"
            element={
              <>
                <InboxPage />
                <SearchParamsSpy />
              </>
            }
          />
        </Routes>
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("checkbox", {
        name: "Select Fresh Live Highlight",
      }),
    ).toBeChecked();
    expect(
      screen.getByText(
        'Highlighted clip "Fresh Live Highlight" from Live Console.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByTestId("current-search")).toHaveTextContent("");
  });
});
