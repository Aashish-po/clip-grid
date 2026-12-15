import { afterEach, expect, it, vi } from 'vitest'
import { apiFetch } from './api'

afterEach(() => { vi.unstubAllGlobals() })

it('reads creator scores from sync when the profile route is missing', async () => {
  const creators = [{ id: 'one', post_min_score: 90 }]
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json({ detail: 'Not Found' }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ creators }))
  vi.stubGlobal('fetch', request)
  await expect(apiFetch('/api/creator-profiles')).resolves.toEqual(creators)
  expect(request.mock.calls[1][0]).toBe('/api/sync')
})

it('never retries a creator write through sync', async () => {
  const request = vi.fn().mockResolvedValue(Response.json({ detail: 'Not Found' }, { status: 404 }))
  vi.stubGlobal('fetch', request)
  await expect(apiFetch('/api/creator-profiles', { method: 'POST' })).rejects.toThrow('Restart Clip Grid')
  expect(request).toHaveBeenCalledTimes(1)
})
