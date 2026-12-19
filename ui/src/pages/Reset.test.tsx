/* Check both steps of password recovery.

Request a link and verify that the form submits the token supplied in the URL. */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Reset from "./Reset";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

it("requests a link and submits the token from that link", async () => {
  vi.mocked(apiFetch)
    .mockResolvedValueOnce({})
    .mockRejectedValueOnce(new Error("Link expired"));
  const view = render(
    <MemoryRouter>
      <Reset />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByRole("textbox"), {
    target: { value: "test@example.invalid" },
  });
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByText(/reset link has been sent/)).toBeVisible();
  expect(apiFetch).toHaveBeenCalledWith(
    "/api/auth/forgot",
    expect.objectContaining({ method: "POST" }),
  );
  view.unmount();
  render(
    <MemoryRouter initialEntries={["/reset?t=fixture"]}>
      <Reset />
    </MemoryRouter>,
  );
  for (const input of screen.getAllByLabelText(/password/i)) {
    fireEvent.change(input, { target: { value: "new-password" } });
  }
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByText("Link expired")).toBeVisible();
  expect(apiFetch).toHaveBeenLastCalledWith("/api/auth/reset", {
    method: "POST",
    body: JSON.stringify({ token: "fixture", password: "new-password" }),
  });
});
