import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { NextRequest } from 'next/server'

function makeUsnoResponse(dateISO: string) {
  return {
    properties: {
      data: {
        day: Number(dateISO.slice(8, 10)),
        sundata: [
          { phen: 'Begin Civil Twilight', time: '12:30' },
          { phen: 'Rise', time: '13:00' },
          { phen: 'Set', time: '23:15' },
          { phen: 'End Civil Twilight', time: '23:45' },
        ],
      },
    },
  }
}

describe('/api/astro route rounding and caching', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('rounds coordinates to 2 decimal places, caches per bucket and UTC date, and sets Cache-Control', async () => {
    const fetchMock = vi.fn(async (url: string) => {
      const dateMatch = url.match(/date=(\d{4}-\d{2}-\d{2})/)
      const dateISO = dateMatch ? dateMatch[1] : '2026-12-30'
      return {
        ok: true,
        status: 200,
        json: async () => makeUsnoResponse(dateISO),
      }
    })
    vi.stubGlobal('fetch', fetchMock)

    const { GET } = await import('./route')

    // First request with unrounded coords (rounds to 37.77, -122.42)
    const req1 = new NextRequest('http://localhost:3000/api/astro?lat=37.7749&lon=-122.4194&mode=tonight')
    const res1 = await GET(req1)
    expect(res1.status).toBe(200)
    expect(res1.headers.get('Cache-Control')).toBe(
      'public, max-age=300, s-maxage=1800, stale-while-revalidate=3600',
    )

    const body1 = await res1.json()
    expect(Array.isArray(body1.events)).toBe(true)
    expect(body1.events.some((e: { kind: string }) => e.kind === 'sun')).toBe(true)

    // 2 upstream USNO calls (today + tomorrow) using rounded coordinates
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[0][0]).toContain('coords=37.77,-122.42')
    expect(fetchMock.mock.calls[1][0]).toContain('coords=37.77,-122.42')

    // Second request with slightly different coords in the same 0.01° bucket
    const req2 = new NextRequest('http://localhost:3000/api/astro?lat=37.7712&lon=-122.4241&mode=tonight')
    const res2 = await GET(req2)
    expect(res2.status).toBe(200)
    expect(res2.headers.get('Cache-Control')).toBe(
      'public, max-age=300, s-maxage=1800, stale-while-revalidate=3600',
    )

    const body2 = await res2.json()
    expect(body2).toEqual(body1)

    // 0 additional upstream USNO calls
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not cache 500 errors or empty fallback responses when USNO fails', async () => {
    let callNum = 0
    const fetchMock = vi.fn(async (url: string) => {
      callNum += 1
      if (callNum <= 2) {
        return { ok: false, status: 503, json: async () => ({}) }
      }
      if (callNum <= 4) {
        return { ok: true, status: 200, json: async () => ({ properties: { data: { sundata: [] } } }) }
      }
      const dateMatch = url.match(/date=(\d{4}-\d{2}-\d{2})/)
      const dateISO = dateMatch ? dateMatch[1] : '2026-12-30'
      return {
        ok: true,
        status: 200,
        json: async () => makeUsnoResponse(dateISO),
      }
    })
    vi.stubGlobal('fetch', fetchMock)

    const { GET } = await import('./route')

    // 1) USNO 503 -> 500 response, not cached, generic error message
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const resErr = await GET(new NextRequest('http://localhost:3000/api/astro?lat=38.95&lon=-92.33&mode=tonight'))
    expect(resErr.status).toBe(500)
    expect(resErr.headers.get('Cache-Control')).toBeNull()
    expect(await resErr.json()).toEqual({ error: 'Internal server error' })
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    consoleErrorSpy.mockRestore()

    // 2) USNO empty sundata -> empty events, not cached
    const resEmpty = await GET(new NextRequest('http://localhost:3000/api/astro?lat=38.95&lon=-92.33&mode=tonight'))
    expect(resEmpty.status).toBe(200)
    expect(resEmpty.headers.get('Cache-Control')).toBeNull()
    expect(await resEmpty.json()).toEqual({ events: [] })

    // 3) USNO recovers -> succeeds and caches
    const resOk = await GET(new NextRequest('http://localhost:3000/api/astro?lat=38.95&lon=-92.33&mode=tonight'))
    expect(resOk.status).toBe(200)
    expect(resOk.headers.get('Cache-Control')).toBe(
      'public, max-age=300, s-maxage=1800, stale-while-revalidate=3600',
    )
    const bodyOk = await resOk.json()
    expect(bodyOk.events.length).toBeGreaterThan(0)
  })

  it('logs internal errors server-side and never leaks raw exception messages on HTTP 500', async () => {
    const secretMessage = 'ECONNREFUSED /internal/secret/path:5432'
    const fetchMock = vi.fn(async () => {
      throw new Error(secretMessage)
    })
    vi.stubGlobal('fetch', fetchMock)
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})

    const { GET } = await import('./route')
    const res = await GET(new NextRequest('http://localhost:3000/api/astro?lat=38.95&lon=-92.33&mode=tonight'))

    expect(res.status).toBe(500)
    const text = await res.text()
    expect(JSON.parse(text)).toEqual({ error: 'Internal server error' })
    expect(text).not.toContain(secretMessage)
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    expect(consoleErrorSpy.mock.calls[0][1]).toBeInstanceOf(Error)
  })
})
