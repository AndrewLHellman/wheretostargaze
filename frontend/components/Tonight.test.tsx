import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, act, waitFor } from '@testing-library/react'
import Tonight from './Tonight'
import { UserLocationProvider, useSharedUserLocation } from './UserLocationProvider'

const sampleAstroResponse = {
  events: [
    { id: 'sunset-1', title: 'Sunset', start: '2026-12-30T00:00:00.000Z', kind: 'sun' },
    {
      id: 'Jupiter-1',
      title: 'Jupiter visible',
      start: '2026-12-30T01:00:00.000Z',
      end: '2026-12-30T05:00:00.000Z',
      kind: 'planet',
    },
  ],
}

function mockGeolocation(
  impl: (
    success: PositionCallback,
    error?: PositionErrorCallback | null,
    options?: PositionOptions,
  ) => void,
) {
  Object.defineProperty(navigator, 'geolocation', {
    value: {
      getCurrentPosition: vi.fn(impl),
    },
    configurable: true,
  })
}

describe('Tonight with unified UserLocationProvider', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
    vi.useRealTimers()
  })

  it('does not fetch before geolocation resolves, then fetches once without cache: no-store', async () => {
    let resolveGeo: PositionCallback | null = null
    mockGeolocation((success) => {
      resolveGeo = success
    })

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => sampleAstroResponse,
    })
    vi.stubGlobal('fetch', fetchMock)

    const { getByText } = render(
      <UserLocationProvider>
        <Tonight />
      </UserLocationProvider>,
    )

    // Still waiting on geolocation -> 0 fetches
    expect(fetchMock).toHaveBeenCalledTimes(0)
    expect(getByText('Loading…')).toBeTruthy()

    // Resolve geolocation
    await act(async () => {
      resolveGeo?.({
        coords: { latitude: 37.7749, longitude: -122.4194 } as GeolocationCoordinates,
        timestamp: Date.now(),
        toJSON: () => ({}),
      })
    })

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toContain('/api/astro?')
    expect(url).toContain('lat=37.7749')
    expect(url).toContain('lon=-122.4194')
    expect(url).toContain('mode=tonight')
    expect(init?.cache).toBeUndefined()
    expect(init?.signal).toBeInstanceOf(AbortSignal)

    await waitFor(() => {
      expect(getByText('Sunset')).toBeTruthy()
      expect(getByText('Jupiter visible')).toBeTruthy()
    })
  })

  it('falls back to { lat: 38.95, lng: -92.33 } and fetches once when geolocation is denied', async () => {
    mockGeolocation((_success, error) => {
      error?.({
        code: 1,
        message: 'User denied Geolocation',
        PERMISSION_DENIED: 1,
        POSITION_UNAVAILABLE: 2,
        TIMEOUT: 3,
      } as GeolocationPositionError)
    })

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => sampleAstroResponse,
    })
    vi.stubGlobal('fetch', fetchMock)

    render(
      <UserLocationProvider>
        <Tonight />
      </UserLocationProvider>,
    )

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })

    const [url] = fetchMock.mock.calls[0]
    expect(url).toContain('lat=38.95')
    expect(url).toContain('lon=-92.33')
    expect(url).toContain('mode=tonight')
  })

  it('falls back to default coordinates after 4000ms geolocation timeout', async () => {
    vi.useFakeTimers()
    mockGeolocation(() => {
      // Simulate stalled geolocation that never invokes callbacks
    })

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => sampleAstroResponse,
    })
    vi.stubGlobal('fetch', fetchMock)

    render(
      <UserLocationProvider>
        <Tonight />
      </UserLocationProvider>,
    )

    expect(fetchMock).toHaveBeenCalledTimes(0)

    await act(async () => {
      vi.advanceTimersByTime(3999)
    })
    expect(fetchMock).toHaveBeenCalledTimes(0)

    await act(async () => {
      vi.advanceTimersByTime(1)
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url] = fetchMock.mock.calls[0]
    expect(url).toContain('lat=38.95')
    expect(url).toContain('lon=-92.33')
  })

  it('aborts in-flight /api/astro request on location change and unmount without unhandled AbortError', async () => {
    localStorage.setItem('userLocation', JSON.stringify({ lat: 38.95, lng: -92.33 }))

    const signals: AbortSignal[] = []
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      const signal = init?.signal as AbortSignal
      signals.push(signal)
      return new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'))
        })
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    let triggerLocationChange: ((loc: { lat: number; lng: number }) => void) | null = null
    function LocationUpdater() {
      const { onLocationChange } = useSharedUserLocation()
      triggerLocationChange = onLocationChange
      return null
    }

    const { unmount } = render(
      <UserLocationProvider>
        <LocationUpdater />
        <Tonight />
      </UserLocationProvider>,
    )

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
    expect(signals[0].aborted).toBe(false)

    // Changing location should abort the first in-flight request and start a second
    await act(async () => {
      triggerLocationChange?.({ lat: 40.71, lng: -74.01 })
    })

    expect(signals[0].aborted).toBe(true)
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })
    expect(signals[1].aborted).toBe(false)

    // Unmounting should abort the second in-flight request cleanly
    unmount()
    expect(signals[1].aborted).toBe(true)
  })
})
