import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import { AIUsageSummaryCard } from "./AIUsageSummaryCard";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));
const fetchUsage = vi.mocked(apiFetch);
const row = {
  provider: "openai",
  model_id: "primary",
  requests: 4,
  input_tokens: 800,
  output_tokens: 200,
  cached_tokens: 400,
  avg_latency_ms: 500,
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  fetchUsage.mockReset();
});

it("shows attempt counts, legacy rows and request-weighted latency", async () => {
  fetchUsage.mockResolvedValue({
    usage: [
      { ...row, failed_requests: 2, fallback_requests: 0 },
      { ...row, model_id: "legacy", requests: 1, avg_latency_ms: 3000 },
    ],
  });
  render(<AIUsageSummaryCard />);
  const primary = await screen.findByRole("row", { name: /primary/ });
  expect(within(primary).getByRole("cell", { name: "2" })).toBeVisible();
  expect(within(primary).getByRole("cell", { name: "0" })).toBeVisible();
  const legacy = screen.getByRole("row", { name: /legacy/ });
  const cells = within(legacy).getAllByRole("cell");
  expect(cells[2]).toHaveTextContent("—");
  expect(cells[3]).toHaveTextContent("—");
  expect(screen.getByText("1.00s")).toBeVisible();
  expect(screen.getByText("2,000")).toBeVisible();
  expect(screen.getByText(/each retry or fallback/i)).toBeVisible();
});

it("cancels the previous task and keeps the filter on manual refresh", async () => {
  fetchUsage.mockResolvedValueOnce({ usage: [row] })
    .mockResolvedValueOnce({ usage: [] })
    .mockResolvedValueOnce({ usage: [{ ...row, model_id: "backup", fallback_requests: 3 }] });
  render(<AIUsageSummaryCard />);
  await screen.findByText("primary");
  fireEvent.click(screen.getByRole("button", { name: "Captions" }));
  expect(fetchUsage.mock.calls[0][1]?.signal?.aborted).toBe(true);
  expect(screen.queryByText("primary")).toBeNull();
  await screen.findByText(/No AI calls recorded for "captions"/);
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  const backup = await screen.findByRole("row", { name: /backup/ });
  expect(within(backup).getByRole("cell", { name: "3" })).toBeVisible();
  expect(fetchUsage.mock.calls.map(([path]) => path)).toEqual([
    "/api/ai/usage",
    "/api/ai/usage?task=captions",
    "/api/ai/usage?task=captions",
  ]);
});

it("polls only while visible, preserves rows during refresh and cleans up", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  let resolve!: (data: unknown) => void;
  const pending = new Promise((done) => { resolve = done; });
  fetchUsage.mockResolvedValueOnce({ usage: [row] })
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce({ usage: [] });
  const { unmount } = render(<AIUsageSummaryCard />);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(fetchUsage).toHaveBeenCalledTimes(2);
  expect(screen.getByText("primary")).toBeVisible();
  await act(async () => resolve({ usage: [{ ...row, model_id: "updated" }] }));
  expect(screen.getByText("updated")).toBeVisible();
  hidden.mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(fetchUsage).toHaveBeenCalledTimes(2);
  hidden.mockReturnValue(false);
  await act(async () => { fireEvent(document, new Event("visibilitychange")); });
  expect(screen.getByText(/No AI calls recorded/)).toBeVisible();
  unmount();
  expect(fetchUsage.mock.calls[2][1]?.signal?.aborted).toBe(true);
  fireEvent(document, new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(30_000);
  expect(fetchUsage).toHaveBeenCalledTimes(3);
});
