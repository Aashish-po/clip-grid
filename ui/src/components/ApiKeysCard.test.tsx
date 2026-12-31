// @vitest-environment jsdom
/* Check API key management: list, create, revoke. */
import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import ApiKeysCard from "./ApiKeysCard";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

interface MockKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: number;
  last_used_at: number | null;
  expires_at: number | null;
  revoked_at: number | null;
}

function mockApi(initialKeys: MockKey[] = []) {
  let keys = [...initialKeys];
  vi.mocked(apiFetch).mockImplementation(async (path, options) => {
    if (path === "/api/v1/console/keys" && !options?.method) {
      return { keys };
    }
    if (path === "/api/v1/console/keys" && options?.method === "POST") {
      const created = {
        id: "k1",
        name: "My key",
        prefix: "cgk_abcd",
        scopes: ["read"],
        secret: "cgk_secret_value",
      };
      keys = [
        ...keys,
        {
          id: created.id,
          name: created.name,
          prefix: created.prefix,
          scopes: created.scopes,
          created_at: 0,
          last_used_at: null,
          expires_at: null,
          revoked_at: null,
        },
      ];
      return created;
    }
    if (path === "/api/v1/console/usage") {
      return { requests_used: 1, credits_used: 0, in_flight_jobs: 0 };
    }
    if (
      path.startsWith("/api/v1/console/keys/") &&
      options?.method === "DELETE"
    ) {
      const id = path.split("/").pop();
      keys = keys.filter((k) => k.id !== id);
      return { ok: true };
    }
    return {};
  });
}

it("creates a key and shows the secret once", async () => {
  mockApi();
  render(<ApiKeysCard />);
  await screen.findByText(/No API keys yet/);
  fireEvent.change(screen.getByLabelText("Key name"), {
    target: { value: "My key" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText("cgk_secret_value")).toBeVisible();
});

it("revokes a listed key", async () => {
  mockApi([
    {
      id: "k1",
      name: "Existing",
      prefix: "cgk_abcd",
      scopes: ["read"],
      created_at: 0,
      last_used_at: null,
      expires_at: null,
      revoked_at: null,
    },
  ]);
  render(<ApiKeysCard />);
  const revoke = await screen.findByRole("button", { name: "Revoke" });
  fireEvent.click(revoke);
  await waitFor(() =>
    expect(apiFetch).toHaveBeenCalledWith("/api/v1/console/keys/k1", {
      method: "DELETE",
    }),
  );
  await screen.findByText(/No API keys yet/);
});
