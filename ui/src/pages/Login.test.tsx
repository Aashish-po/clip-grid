/* Check recovery from a failed sign-in.

Verify that users can retry invalid credentials and enter the workspace after
success. */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Login from "./Login";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));
afterEach(() => {
  vi.unstubAllGlobals();
});

it("allows retry after invalid credentials and opens the workspace on success", async () => {
  const assign = vi.fn();
  vi.stubGlobal("window", { ...window, document, location: { assign } });
  vi.mocked(apiFetch)
    .mockRejectedValueOnce(new Error("Invalid credentials"))
    .mockResolvedValue({});
  render(
    <MemoryRouter>
      <Login />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText("Email"), {
    target: { value: "test@example.invalid" },
  });
  fireEvent.change(screen.getByLabelText("Password"), {
    target: { value: "fixture" },
  });
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByText("Invalid credentials")).toBeVisible();
  expect(assign).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button"));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("/app"));
});
