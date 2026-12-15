// @vitest-environment jsdom
/* Check navigation from the public home page.

Verify links to the workspace, sign-in and registration. */

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import Landing from "./Landing";

it("links visitors to the workspace, sign-in and signup", () => {
  render(<MemoryRouter><Landing /></MemoryRouter>);
  const paths = screen.getAllByRole("link").map(link => link.getAttribute("href"));
  expect(paths).toEqual(expect.arrayContaining(["/app", "/login", "/signup"]));
});
