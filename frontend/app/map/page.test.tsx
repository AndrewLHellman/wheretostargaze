import React, { useEffect } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, waitFor } from '@testing-library/react'

const tonightMountTracker = vi.fn()

vi.mock('next/dynamic', () => ({
  default: () => {
    const MockMap = () => <div data-testid='mock-map' />
    return MockMap
  },
}))

vi.mock('@/components/SettingsMenu', () => ({
  default: () => <div data-testid='mock-settings' />,
}))

vi.mock('@/components/NewSpotForm', () => ({
  default: () => <div data-testid='mock-new-spot' />,
}))

vi.mock('@/components/Tonight', () => ({
  default: function MockTonight() {
    useEffect(() => {
      tonightMountTracker()
    }, [])
    return <div data-testid='mock-tonight'>Tonight</div>
  },
}))

import MapPage from './page'

function mockMatchMedia(matches: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
}

describe('MapPage Tonight single-mount behavior', () => {
  beforeEach(() => {
    tonightMountTracker.mockClear()
    localStorage.setItem('userLocation', JSON.stringify({ lat: 38.95, lng: -92.33 }))
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('mounts Tonight exactly once on mobile viewports (never mounts desktop sidebar first)', async () => {
    mockMatchMedia(true)

    const { queryByRole, getAllByTestId } = render(<MapPage />)

    await waitFor(() => {
      expect(getAllByTestId('mock-tonight')).toHaveLength(1)
    })

    expect(tonightMountTracker).toHaveBeenCalledTimes(1)
    expect(queryByRole('complementary')).toBeNull()
  })

  it('mounts Tonight exactly once on desktop viewports', async () => {
    mockMatchMedia(false)

    const { getByRole, getAllByTestId } = render(<MapPage />)

    await waitFor(() => {
      expect(getAllByTestId('mock-tonight')).toHaveLength(1)
    })

    expect(tonightMountTracker).toHaveBeenCalledTimes(1)
    expect(getByRole('complementary')).toBeTruthy()
  })
})
