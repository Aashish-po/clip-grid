import { useState, useEffect, useRef, useCallback } from 'react'

export interface User {
  id: string
  email: string
  name?: string
  role?: string
}

export interface SyncState {
  v: string
  jobs?: any[]
  creators?: any[]
  accounts?: any
  ai?: any
  unread?: number
}

export class ApiError extends Error {
  readonly status: number
  readonly code?: string
  readonly meta?: unknown

  constructor(
    message: string,
    status: number,
    code?: string,
    meta?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.meta = meta
  }
}

// Requests that never answer must not leave a caller's spinner stuck forever.
const API_TIMEOUT_MS = 30_000

export async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  if (!(options?.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const timeout = AbortSignal.timeout(API_TIMEOUT_MS)
  const signal = options?.signal
    ? AbortSignal.any([options.signal, timeout])
    : timeout
  const res = await fetch(path, {
    ...options,
    headers,
    signal,
    credentials: 'include',
  })
  if (!res.ok) {
    const body: unknown = await res.json().catch(() => undefined)
    const record = body && typeof body === 'object'
      ? body as Record<string, unknown>
      : {}
    // A running desktop server can predate the updated UI bundle.
    if (res.status === 404 && record.detail === 'Not Found' && /^\/api\/creator-profiles(?:\/|$)/.test(path)) {
      if (path === '/api/creator-profiles' && (options?.method ?? 'GET') === 'GET') {
        const sync = await apiFetch<SyncState>('/api/sync', { signal: options?.signal })
        if (Array.isArray(sync.creators)) return sync.creators as T
      }
      throw new ApiError('Restart Clip Grid to use creator settings.', 404)
    }
    const nested = record.detail && typeof record.detail === 'object'
      ? record.detail as Record<string, unknown>
      : {}
    const message = [record.detail, nested.detail, record.error, nested.error]
      .find((value): value is string => typeof value === 'string')
      || res.statusText
      || `HTTP ${res.status}`
    const code = [record.code, nested.code]
      .find((value): value is string => typeof value === 'string')
    throw new ApiError(message, res.status, code, record.meta ?? nested.meta)
  }
  if (res.status === 204) return undefined as T
  return res.json()
}

export interface PollState<T> {
  data: T | null
  loading: boolean
  error: string
  reload: () => void
}

export function usePoll<T>(
  fn: (signal: AbortSignal) => Promise<T>,
  ms: number,
  enabled = true,
): PollState<T> {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(enabled)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const fnRef = useRef(fn)

  const reload = useCallback(() => setRevision((value) => value + 1), [])

  useEffect(() => {
    fnRef.current = fn
  }, [fn])

  useEffect(() => {
    if (!enabled) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let controller: AbortController | undefined

    let pending = false
    const poll = async () => {
      if (!active || pending || document.visibilityState !== 'visible') return
      pending = true
      const current = new AbortController()
      controller = current
      try {
        const next = await fnRef.current(current.signal)
        if (active && !current.signal.aborted) {
          setData(next)
          setError('')
        }
      } catch (reason) {
        if (active && !current.signal.aborted) {
          setError(reason instanceof Error ? reason.message : 'Could not refresh this page.')
        }
      } finally {
        pending = false
        if (active && !current.signal.aborted) {
          setLoading(false)
          if (document.visibilityState === 'visible') {
            timer = setTimeout(() => void poll(), ms)
          }
        }
      }
    }

    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        if (timer) clearTimeout(timer)
        controller?.abort()
      } else {
        if (timer) clearTimeout(timer)
        void poll()
      }
    }

    document.addEventListener('visibilitychange', onVisibilityChange)
    if (document.visibilityState === 'visible') void poll()
    return () => {
      active = false
      if (timer) clearTimeout(timer)
      controller?.abort()
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [enabled, ms, revision])

  return { data, loading: enabled && loading, error, reload }
}

export function useSync(): SyncState | null {
  const [syncState, setSyncState] = useState<SyncState | null>(null)
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let controller: AbortController | undefined
    const poll = async () => {
      if (!active || document.visibilityState !== 'visible') return
      const current = new AbortController()
      controller = current
      try {
        const data = await apiFetch<SyncState>('/api/sync', { signal: current.signal })
        if (active && !current.signal.aborted) setSyncState(data)
      } catch {
        // silent retry on network blip
      } finally {
        if (active && document.visibilityState === 'visible') {
          timer = setTimeout(() => void poll(), 3000)
        }
      }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        if (timer) clearTimeout(timer)
        controller?.abort()
      } else {
        if (timer) clearTimeout(timer)
        void poll()
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    if (document.visibilityState === 'visible') queueMicrotask(poll)
    return () => {
      active = false
      if (timer) clearTimeout(timer)
      controller?.abort()
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [])
  return syncState
}
