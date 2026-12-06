import React, { useState, useEffect, useCallback, useRef } from "react";
import { apiFetch } from "../lib/api";

type Platform = "youtube" | "twitch" | "tiktok";

interface ScheduledItem {
  id: string;
  title: string;
  platform: Platform;
  scheduledTime: string;
  status: "scheduled" | "posted" | "failed";
}

interface ScheduleMutationResponse {
  ok?: boolean;
  id?: string;
}

function toLocalDateKey(isoOrLocal: string): string {
  const dt = new Date(isoOrLocal);
  if (Number.isNaN(dt.getTime())) {
    return isoOrLocal.split("T")[0] || "unscheduled";
  }
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function defaultDatetimeLocal(): string {
  const dt = new Date();
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  return `${y}-${m}-${d}T${hh}:${mm}`;
}

export default function AutopilotPage() {
  const [scheduledItems, setScheduledItems] = useState<ScheduledItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState("");
  const [loadError, setLoadError] = useState("");
  const [showScheduleModal, setShowScheduleModal] = useState(false);
  const [newItem, setNewItem] = useState<Omit<ScheduledItem, "id" | "status">>({
    title: "",
    platform: "youtube",
    scheduledTime: defaultDatetimeLocal(),
  });
  const [actionLoading, setActionLoading] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const res = await apiFetch<ScheduledItem[]>("/api/schedule");
      setScheduledItems(Array.isArray(res) ? res : []);
      setErrorMessage("");
      setLoadError("");
    } catch (err: unknown) {
      setLoadError(
        err instanceof Error
          ? `Could not load scheduled posts: ${err.message}. Reload to try again.`
          : "Could not load scheduled posts. Reload to try again.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  const loadDataRef = useRef(loadData);

  useEffect(() => {
    loadDataRef.current = loadData;
  }, [loadData]);

  useEffect(() => {
    const start = () => void loadDataRef.current();
    start();

    const interval = setInterval(start, 10000);
    return () => clearInterval(interval);
  }, []);

  const handleScheduleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setActionLoading("schedule");
    setErrorMessage("");
    try {
      await apiFetch<ScheduleMutationResponse>("/api/schedule", {
        method: "POST",
        body: JSON.stringify({
          ...newItem,
          title: newItem.title.trim(),
        }),
      });
      setNewItem({
        title: "",
        platform: "youtube",
        scheduledTime: defaultDatetimeLocal(),
      });
      setShowScheduleModal(false);
      await loadData();
    } catch (err: unknown) {
      setErrorMessage(
        err instanceof Error ? err.message : "Failed to schedule item",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const handleCancelSchedule = async (id: string) => {
    setActionLoading(`cancel-${id}`);
    setErrorMessage("");
    try {
      await apiFetch<ScheduleMutationResponse>(
        `/api/schedule/${encodeURIComponent(id)}`,
        {
          method: "DELETE",
        },
      );
      await loadData();
    } catch (err: unknown) {
      setErrorMessage(
        err instanceof Error ? err.message : "Failed to cancel schedule",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const groupedByDate = scheduledItems.reduce<Record<string, ScheduledItem[]>>(
    (acc, item) => {
      const dateKey = toLocalDateKey(item.scheduledTime);
      if (!acc[dateKey]) {
        acc[dateKey] = [];
      }
      acc[dateKey].push(item);
      return acc;
    },
    {},
  );

  const sortedDates = Object.keys(groupedByDate).sort();

  if (loading) {
    return (
      <div className="p-10 text-sm text-fg-muted">Loading autopilot...</div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto space-y-8">
      <div className="flex justify-between items-center mb-6">
        <div>
          <h2 className="text-2xl font-bold tracking-tight text-fg">
            Autopilot &amp; Calendar
          </h2>
          <p className="text-sm text-fg-secondary mt-1">
            Automate posting across your platforms.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            setErrorMessage("");
            setShowScheduleModal(true);
          }}
          className="bg-primary-400 hover:bg-primary-hover text-ink font-semibold px-5 py-2 rounded-md text-sm transition-colors"
        >
          + Schedule New Post
        </button>
      </div>

      {(errorMessage || loadError) && !showScheduleModal && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          {errorMessage || loadError}
        </div>
      )}

      <div className="card stack">
        <h3 className="card-title">Content Calendar</h3>
        {loadError && sortedDates.length === 0 ? (
          <p className="muted small">
            The calendar could not be refreshed. Resolve the error above to see
            your latest scheduled posts.
          </p>
        ) : sortedDates.length === 0 ? (
          <div className="empty">
            <h4>No scheduled posts</h4>
            <p className="muted small">
              Click &ldquo;+ Schedule New Post&rdquo; to add items to your
              calendar.
            </p>
          </div>
        ) : (
          <div className="space-y-6">
            {sortedDates.map((date) => {
              const displayDate = new Date(`${date}T00:00:00`);
              return (
                <div key={date}>
                  <h4 className="text-base font-semibold text-primary-500 mb-3">
                    {Number.isNaN(displayDate.getTime())
                      ? date
                      : displayDate.toLocaleDateString("en-US", {
                          weekday: "long",
                          year: "numeric",
                          month: "long",
                          day: "numeric",
                        })}
                  </h4>
                  <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {groupedByDate[date].map((item) => {
                      const timeObj = new Date(item.scheduledTime);
                      return (
                        <div
                          key={item.id}
                          className="bg-bg border border-line rounded-lg p-4 flex flex-col justify-between"
                        >
                          <div>
                            <div className="flex items-center justify-between text-xs text-fg-muted mb-1">
                              <span>{item.platform.toUpperCase()}</span>
                              <span className="capitalize">{item.status}</span>
                            </div>
                            <p className="text-base font-medium text-fg mb-2">
                              {item.title}
                            </p>
                            <p className="text-sm text-fg-muted">
                              {Number.isNaN(timeObj.getTime())
                                ? item.scheduledTime
                                : timeObj.toLocaleTimeString("en-US", {
                                    hour: "2-digit",
                                    minute: "2-digit",
                                  })}
                            </p>
                          </div>
                          <div className="mt-3 flex justify-end">
                            <button
                              type="button"
                              onClick={() => void handleCancelSchedule(item.id)}
                              disabled={actionLoading === `cancel-${item.id}`}
                              className="text-danger text-sm hover:opacity-80 disabled:opacity-50"
                            >
                              {actionLoading === `cancel-${item.id}`
                                ? "Cancelling…"
                                : "Cancel"}
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {showScheduleModal && (
        <div className="fixed inset-0 bg-black/75 flex items-center justify-center z-50">
          <div className="card w-full max-w-md stack">
            <h3 className="card-title">Schedule New Post</h3>
            <form onSubmit={handleScheduleSubmit} className="stack">
              <div>
                <label
                  htmlFor="title"
                  className="block text-sm font-medium text-fg mb-1"
                >
                  Title
                </label>
                <input
                  type="text"
                  id="title"
                  value={newItem.title}
                  onChange={(e) =>
                    setNewItem({ ...newItem, title: e.target.value })
                  }
                  className="input"
                  required
                />
              </div>
              <div>
                <label
                  htmlFor="platform"
                  className="block text-sm font-medium text-fg mb-1"
                >
                  Platform
                </label>
                <select
                  id="platform"
                  value={newItem.platform}
                  onChange={(e) =>
                    setNewItem({
                      ...newItem,
                      platform: e.target.value as Platform,
                    })
                  }
                  className="input"
                  required
                >
                  <option value="youtube">YouTube</option>
                  <option value="twitch">Twitch</option>
                  <option value="tiktok">TikTok</option>
                </select>
              </div>
              <div>
                <label
                  htmlFor="scheduledTime"
                  className="block text-sm font-medium text-fg mb-1"
                >
                  Scheduled Time
                </label>
                <input
                  type="datetime-local"
                  id="scheduledTime"
                  value={newItem.scheduledTime}
                  onChange={(e) =>
                    setNewItem({ ...newItem, scheduledTime: e.target.value })
                  }
                  className="input"
                  required
                />
              </div>
              {errorMessage && (
                <p className="text-xs text-danger">{errorMessage}</p>
              )}
              <div className="row end">
                <button
                  type="button"
                  onClick={() => setShowScheduleModal(false)}
                  className="btn-secondary"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={actionLoading === "schedule"}
                  className="btn-primary"
                >
                  {actionLoading === "schedule" ? "Scheduling…" : "Schedule"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
