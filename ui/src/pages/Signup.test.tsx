/* Check registration form validation.

Verify that the password passes validation before the page requests email
verification.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import Signup from "./Signup";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

it("validates the password before requesting email verification", async () => {
  vi.mocked(apiFetch).mockResolvedValue({ user: { verified: false } });
  render(
    <MemoryRouter>
      <Signup />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText("Email"), {
    target: { value: "test@example.invalid" },
  });
  fireEvent.change(screen.getByLabelText("Name"), {
    target: { value: "Test" },
  });
  const password = screen.getByLabelText("Password");
  fireEvent.submit(password.closest("form")!);
  expect(screen.getByText(/at least 8 characters/)).toBeVisible();
  expect(apiFetch).not.toHaveBeenCalled();
  fireEvent.change(password, { target: { value: "test-password" } });
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Check your email",
  );
  expect(screen.getByText("Continue to ClipGrid")).toHaveAttribute(
    "href",
    "/app",
  );
});
