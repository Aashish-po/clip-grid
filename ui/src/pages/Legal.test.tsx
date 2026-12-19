// @vitest-environment jsdom
/* Check navigation between legal documents.

Verify that switching pages replaces the previous document with the requested
content. */

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Legal from "./Legal";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

it("replaces the current document when switching legal pages", async () => {
  vi.mocked(apiFetch).mockImplementation(async (path) => ({
    title: path.split("/").pop(),
    desc: path,
  }));
  const view = render(
    <MemoryRouter>
      <Legal page="privacy" />
    </MemoryRouter>,
  );
  for (const page of [
    "privacy",
    "terms",
    "acceptable-use",
    "cookie",
    "dmca",
    "data-deletion",
  ]) {
    view.rerender(
      <MemoryRouter>
        <Legal page={page} />
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: page });
    expect(screen.getByText(`/api/legal/${page}`)).toBeTruthy();
  }
});
