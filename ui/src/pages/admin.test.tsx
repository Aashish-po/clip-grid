// @vitest-environment jsdom
/* Check role-based loading of the admin page.

Verify that only administrators trigger a request for the overview.
 */

import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Admin from "./admin";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("stops before loading admin data for a regular user", async () => {
  vi.mocked(apiFetch).mockResolvedValue({ user: { is_admin: false } });
  render(
    <MemoryRouter>
      <Admin />
    </MemoryRouter>,
  );
  await screen.findByText(/Only administrators/);
  expect(apiFetch).toHaveBeenCalledTimes(1);
});

it("loads the overview for an administrator", async () => {
  vi.mocked(apiFetch).mockImplementation(async (path) =>
    path === "/api/status" ? { user: { is_admin: true } } : {},
  );
  render(
    <MemoryRouter>
      <Admin />
    </MemoryRouter>,
  );
  await screen.findByText("Admin Panel");
  expect(apiFetch).toHaveBeenCalledWith("/api/admin/overview");
});
