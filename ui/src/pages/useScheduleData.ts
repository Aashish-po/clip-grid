import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../lib/api";
import { fetchSchedule, type ScheduleResponse } from "../lib/schedule";

interface SchedulerClip {
  id: string;
  title?: string;
  hook?: string;
  status?: string;
  rejected?: boolean;
  version?: number;
  score?: number;
}

export interface SchedulerJob {
  id: string;
  title?: string;
  creator?: string | null;
  clips?: SchedulerClip[];
}

export interface SchedulerCreator {
  id: string;
  post_min_score?: number;
}

// Schedule the next read only after the previous one settles. A new read
// function (filter, cursor or manual refresh) invalidates outstanding reads.
function useRefresh<T>(read: (signal: AbortSignal) => Promise<T>, ms: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let timer: number | undefined;
    let current: AbortController | undefined;
    let complete = false;
    function stop() {
      window.clearTimeout(timer);
      current?.abort();
    }
    async function start() {
      stop();
      if (document.hidden || (complete && !ms)) return;
      current = new AbortController();
      const { signal } = current;
      try {
        const result = await read(signal);
        if (!signal.aborted) {
          setData(result);
          setError("");
        }
      } catch (reason) {
        if (!signal.aborted) setError(reason instanceof Error ? reason.message : "Please try again.");
      } finally {
        if (!signal.aborted) {
          complete = true;
          if (ms) timer = window.setTimeout(start, ms);
        }
      }
    }
    document.addEventListener("visibilitychange", start);
    void start();
    return () => {
      document.removeEventListener("visibilitychange", start);
      stop();
    };
  }, [read, ms, revision]);
  return { data, error, reload: () => setRevision((n) => n + 1) };
}

const readJobs = (signal: AbortSignal) => apiFetch<SchedulerJob[]>("/api/jobs", { signal });
const readCreators = (signal: AbortSignal) => apiFetch<SchedulerCreator[]>("/api/creator-profiles", { signal });

export function useScheduleData() {
  const jobs = useRefresh(readJobs, 60_000);
  const creators = useRefresh(readCreators, 300_000);
  const [request, setRequest] = useState<{ filter: string; previous?: ScheduleResponse }>({ filter: "" });
  const { filter, previous } = request;
  const readPage = useCallback(async (signal: AbortSignal) => {
    const result = await fetchSchedule(signal, 200, previous?.nextCursor ?? undefined, {
      view: "priority", state: filter,
    });
    if (!previous) return { ...result, filter, expanded: false };
    // A delivery can move across a page boundary between requests.
    const rows = new Map(previous.items.map((item) => [item.id, item]));
    for (const item of result.items) rows.set(item.id, item);
    return { ...result, filter, items: [...rows.values()], expanded: true };
  }, [filter, previous]);
  // Freeze the expanded list while browsing. Refreshing only its first page
  // could silently lose a delivery when rows move across a page boundary.
  const schedule = useRefresh(readPage, previous ? 0 : 15_000);
  const page = schedule.data?.filter === filter ? schedule.data : null;

  return {
    filter,
    setFilter: (state: string) => setRequest({ filter: state }),
    items: page?.items ?? [],
    counts: schedule.data?.counts,
    capabilities: schedule.data?.capabilities ?? { accounts: [], platforms: [] },
    jobs: jobs.data ?? [],
    creators: jobs.error || creators.error ? null : creators.data,
    jobsError: jobs.error,
    creatorsError: creators.error,
    retryJobs: jobs.reload,
    retryCreators: creators.reload,
    loadError: schedule.error,
    loading: !page && !schedule.error,
    loadingMore: previous === page && !schedule.error,
    expanded: page?.expanded || (!!previous && !!schedule.error),
    hasMore: !!page?.nextCursor,
    loadMore: () => {
      if (previous === page) schedule.reload();
      else if (page?.nextCursor) setRequest({ filter, previous: page });
    },
    retry: schedule.reload,
    refresh: () => {
      setRequest((current) => ({ filter: current.filter }));
      schedule.reload();
      jobs.reload();
    },
  };
}
