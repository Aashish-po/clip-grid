/* Check saved clip styles and legacy links.

Reopen the selected clip and verify that redirects preserve job parameters and
the URL fragment.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Studio from "./Studio";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));
vi.mock("../components/Layout", async () => ({
  default: (await import("react-router-dom")).Outlet,
}));

it("opens a completed clip ahead of a newer failed download", async () => {
  const job = {
    id: "ready",
    status: "done",
    clips: [{ id: "c", start: 1, end: 8 }],
  };
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (path === "/api/jobs") return [{ id: "failed", status: "error" }, job];
    if (path === "/api/jobs/ready") return job;
    return { templates: [], anims: [], layouts: {}, fonts: {} };
  });
  const router = createMemoryRouter([{ path: "/", element: <Studio /> }]);
  render(<RouterProvider router={router} />);
  await waitFor(() =>
    expect(apiFetch).toHaveBeenCalledWith("/api/jobs/ready", expect.anything()),
  );
});

it("saves the selected clip and restores its look on reopening", async () => {
  const clip = { id: "c", start: 1, end: 8, status: "done", look: undefined };
  const job = { id: "j", title: "Fixture", duration: 10, clips: [clip] };
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/jobs") return [job];
    if (path === "/api/jobs/j/clips/c" && options?.method === "PATCH") {
      clip.look = JSON.parse(String(options.body)).look;
    }
    if (path.startsWith("/api/jobs/j")) return job;
    return { templates: [], anims: [], layouts: {}, fonts: {} };
  });
  function open() {
    const router = createMemoryRouter(
      [{ path: "/app/studio", element: <Studio /> }],
      {
        initialEntries: ["/app/studio?job=j&clip=c"],
      },
    );
    return render(<RouterProvider router={router} />);
  }
  const view = open();
  await waitFor(() =>
    expect(screen.getByLabelText("Brand Overlay")).toBeEnabled(),
  );
  fireEvent.change(screen.getByLabelText("Brand Overlay"), {
    target: { value: "New brand" },
  });
  fireEvent.click(screen.getByText("Save changes"));
  await waitFor(() =>
    expect(clip.look).toMatchObject({ brand_overlay: "New brand" }),
  );
  view.unmount();
  open();
  await waitFor(() =>
    expect(screen.getByLabelText("Brand Overlay")).toHaveValue("New brand"),
  );
});

it.each(["error", "done", "queued", "rendering"])(
  "handles saving an unchanged %s clip",
  async (status) => {
    const clip = {
      id: "c",
      start: 1,
      end: 8,
      status,
      error: "Download timed out.",
    };
    const job = { id: "j", duration: 10, clips: [clip] };
    vi.mocked(apiFetch).mockClear();
    vi.mocked(apiFetch).mockImplementation(async (path, options) => {
      if (path === "/api/jobs") return [job];
      if (options?.method === "PATCH") {
        return { ...job, clips: [{ ...clip, status: "queued" }] };
      }
      if (path.startsWith("/api/jobs/j")) return job;
      return { templates: [], anims: [], layouts: {}, fonts: {} };
    });
    const router = createMemoryRouter(
      [{ path: "/app/studio", element: <Studio /> }],
      { initialEntries: ["/app/studio?job=j&clip=c"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() =>
      expect(screen.getByLabelText("Brand Overlay")).toBeEnabled(),
    );
    const button = screen.getByRole("button", {
      name: status === "error" ? "Save and re-make" : "Save changes",
    });
    if (status === "queued" || status === "rendering")
      expect(button).toBeDisabled();
    fireEvent.click(button);
    if (status === "error") {
      await waitFor(() =>
        expect(apiFetch).toHaveBeenCalledWith(
          "/api/jobs/j/clips/c",
          expect.objectContaining({ method: "PATCH" }),
        ),
      );
      expect(
        screen.getByRole("button", { name: "Save changes" }),
      ).toBeDisabled();
    } else {
      expect(
        vi
          .mocked(apiFetch)
          .mock.calls.some(([, options]) => options?.method === "PATCH"),
      ).toBe(false);
    }
  },
);

it("toggles the platform UI safe-zone guide over the preview", async () => {
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    if (path === "/api/jobs") return [];
    return { templates: [], anims: [], layouts: {}, fonts: {} };
  });
  const router = createMemoryRouter([{ path: "/", element: <Studio /> }]);
  render(<RouterProvider router={router} />);
  const toggle = await screen.findByRole("button", { name: "Show UI zones" });
  expect(toggle).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(toggle);
  expect(screen.getByRole("button", { name: "Hide UI zones" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("replaces legacy Styles history and keeps the job, other parameters and hash", async () => {
  history.replaceState(null, "", "/app/styles?job=j&tab=old&ref=test#preview");
  const length = history.length;
  const { default: App } = await import("../App");
  render(<App />);
  await waitFor(() => expect(location.pathname).toBe("/app/studio"));
  expect(location.search + location.hash).toBe(
    "?job=j&tab=styles&ref=test#preview",
  );
  expect(history.length).toBe(length);
});
