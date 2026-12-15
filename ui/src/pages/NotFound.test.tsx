// @vitest-environment jsdom
/* Check recovery from unknown URLs.

Verify that public and workspace routes each offer a way back to a valid page.
 */

import { act, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("../components/Layout", async () => ({
  default: (await import("react-router-dom")).Outlet,
}));

it("offers recovery links on both the public and workspace wildcards", async () => {
  history.replaceState(null, "", "/unknown");
  const { default: App } = await import("../App");
  render(<App />);
  await screen.findByRole("heading", { name: "404" });
  for (const path of ["/unknown", "/app/unknown"]) {
    await act(async () => {
      history.pushState(null, "", path);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(
      screen.getAllByRole("link").map((link) => link.getAttribute("href")),
    ).toEqual(["/", "/app"]);
  }
});
