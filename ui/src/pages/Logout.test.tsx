/* Check sign-out ordering.

Verify that the page submits the logout request before navigating to sign-in. */

import { act, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Logout from "./Logout";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));
afterEach(() => {
  vi.unstubAllGlobals();
});

it("posts sign-out before redirecting to login", async () => {
  vi.stubGlobal("window", { ...window, location: { href: "/logout" } });
  vi.mocked(apiFetch).mockResolvedValue({});
  await act(async () => {
    render(<Logout />);
  });
  expect(apiFetch).toHaveBeenCalledWith("/api/auth/logout", {
    method: "POST",
    credentials: "include",
  });
  expect(window.location.href).toBe("/login");
});
