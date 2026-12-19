/* Check uploads and the Inbox summary.

Start with an empty inbox, retry an upload and verify that the summary
refreshes. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Dashboard from "./Dashboard";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn(), useSync: () => null }));

it("shows the empty Inbox summary", async () => {
  vi.mocked(apiFetch).mockResolvedValue({ clips: [], failures: [] });
  render(
    <MemoryRouter>
      <Dashboard />
    </MemoryRouter>,
  );
  expect(await screen.findByText("No clips yet")).toBeVisible();
  expect(apiFetch).toHaveBeenCalledWith("/api/inbox");
});

it("allows retry and refreshes the Inbox summary after upload", async () => {
  let reads = 0;
  const forms: FormData[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/upload" && options?.method === "POST") {
      forms.push(options.body as FormData);
      if (forms.length === 1) throw new Error("Try later");
    }
    if (path === "/api/inbox") {
      if (++reads === 1) throw new Error("Offline");
      return {
        clips: [
          {
            jobId: "j",
            clipId: "c",
            title: "Highlight",
            clip: {},
            duration: 5,
            score: 70,
          },
        ],
        failures: [],
      };
    }
    return {};
  });
  const { container } = render(
    <MemoryRouter>
      <Dashboard />
    </MemoryRouter>,
  );
  const input = container.querySelector('input[type="file"]')!;
  const file = new File(["abc"], "clip.mp4", { type: "video/mp4" });
  const upload = () => fireEvent.change(input, { target: { files: [file] } });
  upload();
  expect(await screen.findByText("Try later")).toBeVisible();
  expect(input).toBeEnabled();
  upload();
  expect(await screen.findByText(/Clipping has started/)).toBeVisible();
  expect(await screen.findByText("Highlight")).toBeVisible();
  expect(reads).toBe(2);
  expect(forms).toHaveLength(2);
  for (const body of forms)
    expect(Object.fromEntries(body)).toEqual({
      file,
      options: "{}",
      creator: "",
    });
});
