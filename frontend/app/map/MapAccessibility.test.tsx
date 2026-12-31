import React, { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { RecommendedSpot, SpotResponse } from '@/lib/types'

const mapMock = {
  getPane: vi.fn(() => ({ style: {} })),
  createPane: vi.fn(() => ({ style: {} })),
  removeLayer: vi.fn(),
  flyTo: vi.fn(),
  getZoom: vi.fn(() => 13),
  getCenter: vi.fn(() => ({ lat: 39.1234, lng: -92.5678 })),
}

const lucideMarkerPropsSpy = vi.fn()

vi.mock('leaflet', () => {
  class MockGridLayer {
    addTo = vi.fn()
    on = vi.fn()
    off = vi.fn()
  }
  return {
    default: {
      GridLayer: MockGridLayer,
      divIcon: vi.fn(() => ({})),
    },
  }
})

vi.mock('react-leaflet', () => ({
  MapContainer: ({ children }: { children?: ReactNode }) => <div data-testid='map-container'>{children}</div>,
  TileLayer: () => null,
  Tooltip: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  useMap: () => mapMock,
  useMapEvents: vi.fn(() => mapMock),
}))

vi.mock('leaflet/dist/leaflet.css', () => ({}))

vi.mock('@/components/UserMarker', () => ({
  default: ({ position }: { position: [number, number] }) => (
    <div data-testid='user-marker' data-lat={position[0]} data-lng={position[1]} />
  ),
}))

vi.mock('./LucideMarker', () => ({
  default: (props: {
    onClick?: () => void
    onRightClick?: () => void
    ariaLabel?: string
    selected?: boolean
    markerKey?: string
    children?: ReactNode
  }) => {
    lucideMarkerPropsSpy(props)
    return (
      <button
        type='button'
        data-testid='spot-marker'
        aria-label={props.ariaLabel}
        aria-pressed={props.selected ? 'true' : 'false'}
        data-spot-marker-key={props.markerKey}
        onClick={props.onClick}
      >
        {props.children}
      </button>
    )
  },
}))

import MapWithWaypoints from './MapWithWaypoints'
import RecommendedSpotsList from '@/components/RecommendedSpotsList'
import SpotInformation from '@/components/SpotInformation'
import { UserLocationProvider, useSharedUserLocation } from '@/components/UserLocationProvider'

const sampleSpots: RecommendedSpot[] = [
  {
    name: 'Rock Bridge Observatory',
    lat: 38.9452,
    lon: -92.3288,
    pollution_score: 0.22,
    stargazing_score: 0.89,
    place_type: 'state_park',
  },
  {
    name: 'Finger Lakes Dark Sky Overlook',
    lat: 39.0821,
    lon: -92.3105,
    pollution_score: 0.15,
    stargazing_score: 0.94,
    place_type: 'park',
  },
]

const sampleData: SpotResponse = {
  heatmap: [{ lat: 38.9452, lon: -92.3288, pollution_score: 0.3, stargazing_score: 0.85 }],
  recommended_spots: sampleSpots,
}

describe('Map accessibility and keyboard controls', () => {
  beforeEach(() => {
    lucideMarkerPropsSpy.mockClear()
    vi.clearAllMocks()
    localStorage.clear()
    global.fetch = vi.fn().mockResolvedValue({
      json: async () => ({ celestial_bodies: {} }),
    }) as unknown as typeof fetch
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('exposes role="region" and aria-label on the map wrapper and sets location to map center', () => {
    function LocationDisplay() {
      const { location } = useSharedUserLocation()
      return <div data-testid='loc-readout'>{location ? `${location.lat},${location.lng}` : 'none'}</div>
    }

    const { getByRole, getByTestId } = render(
      <UserLocationProvider>
        <LocationDisplay />
        <MapWithWaypoints data={sampleData} />
      </UserLocationProvider>,
    )

    const region = getByRole('region', { name: 'Interactive stargazing map' })
    expect(region).toBeTruthy()

    const centerBtn = getByRole('button', { name: 'Set location to map center' })
    fireEvent.click(centerBtn)

    expect(mapMock.getCenter).toHaveBeenCalledTimes(1)
    expect(getByTestId('loc-readout').textContent).toBe('39.1234,-92.5678')
  })

  it('passes descriptive aria-label to LucideMarker without binding window.alert onRightClick', () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const { getAllByTestId } = render(
      <UserLocationProvider>
        <MapWithWaypoints data={sampleData} />
      </UserLocationProvider>,
    )

    const markers = getAllByTestId('spot-marker')
    expect(markers).toHaveLength(2)
    expect(markers[0].getAttribute('aria-label')).toBe(
      'Inspect Rock Bridge Observatory, score 0.89',
    )
    expect(markers[1].getAttribute('aria-label')).toBe(
      'Inspect Finger Lakes Dark Sky Overlook, score 0.94',
    )
    for (const [props] of lucideMarkerPropsSpy.mock.calls) {
      expect(props.onRightClick).toBeUndefined()
    }
    expect(alertSpy).not.toHaveBeenCalled()
    alertSpy.mockRestore()
  })

  it('opens SpotInformation from RecommendedSpotsList and closes cleanly with Escape', async () => {
    const onClose = vi.fn()
    const { getByRole } = render(<SpotInformation spot={sampleSpots[0]} onClose={onClose} />)

    const dialog = getByRole('dialog', { name: 'Rock Bridge Observatory details' })
    expect(dialog).toBeTruthy()

    const closeBtn = getByRole('button', { name: 'Close' })
    expect(document.activeElement).toBe(closeBtn)

    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => {
      expect(onClose).toHaveBeenCalledTimes(1)
    })
  })

  it('renders synchronized RecommendedSpotsList with aria-pressed reflecting selected spot', () => {
    const onSelect = vi.fn()
    const { getByRole } = render(
      <RecommendedSpotsList
        spots={sampleSpots}
        selectedSpot={sampleSpots[1]}
        onSelectSpot={onSelect}
      />,
    )

    const firstBtn = getByRole('button', { name: /Rock Bridge Observatory/i })
    const secondBtn = getByRole('button', { name: /Finger Lakes Dark Sky Overlook/i })

    expect(firstBtn.getAttribute('aria-pressed')).toBe('false')
    expect(secondBtn.getAttribute('aria-pressed')).toBe('true')

    fireEvent.click(firstBtn)
    expect(onSelect).toHaveBeenCalledWith(sampleSpots[0], firstBtn)
  })
})
