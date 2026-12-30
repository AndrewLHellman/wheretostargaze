import React, { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, cleanup } from '@testing-library/react'
import { SpotResponse } from '@/lib/types'

const mapMock = {
  getPane: vi.fn(() => ({ style: {} })),
  createPane: vi.fn(() => ({ style: {} })),
  removeLayer: vi.fn(),
  flyTo: vi.fn(),
  getZoom: vi.fn(() => 13),
}

const gridLayerInstances: Array<{ addTo: ReturnType<typeof vi.fn>; on: ReturnType<typeof vi.fn>; off: ReturnType<typeof vi.fn> }> = []

vi.mock('leaflet', () => {
  const extend = vi.fn(() => {
    return function MockHeatGrid(this: {
      addTo: ReturnType<typeof vi.fn>
      on: ReturnType<typeof vi.fn>
      off: ReturnType<typeof vi.fn>
    }) {
      this.addTo = vi.fn()
      this.on = vi.fn()
      this.off = vi.fn()
      gridLayerInstances.push(this)
    }
  })

  return {
    default: {
      GridLayer: { extend },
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
  default: () => <div data-testid='user-marker' />,
}))

vi.mock('./LucideMarker', () => ({
  default: ({ onClick, children }: { onClick?: () => void; children?: ReactNode }) => (
    <button type='button' data-testid='spot-marker' onClick={onClick}>
      {children}
    </button>
  ),
}))

vi.mock('@/components/SpotInformation', () => ({
  default: ({ spot, onClose }: { spot: { name: string }; onClose: () => void }) => (
    <div data-testid='spot-information'>
      <span>{spot.name}</span>
      <button type='button' data-testid='close-spot-info' onClick={onClose}>
        Close
      </button>
    </div>
  ),
}))

import MapWithWaypoints from './MapWithWaypoints'
import HeatmapLayer from './HeatmapLayer'
import { UserLocationProvider, useSharedUserLocation } from '@/components/UserLocationProvider'

const sampleData: SpotResponse = {
  heatmap: [
    { lat: 38.9452, lon: -92.3288, pollution_score: 0.3, stargazing_score: 0.85 },
    { lat: 38.95, lon: -92.32, pollution_score: 0.2, stargazing_score: 0.92 },
  ],
  recommended_spots: [
    {
      name: 'Rock Bridge Observatory',
      lat: 38.9452,
      lon: -92.3288,
      pollution_score: 0.22,
      stargazing_score: 0.89,
      place_type: 'park',
    },
  ],
}

describe('HeatmapLayer and MapWithWaypoints stability', () => {
  beforeEach(() => {
    gridLayerInstances.length = 0
    vi.clearAllMocks()
    localStorage.setItem('userLocation', JSON.stringify({ lat: 38.9452, lng: -92.3288 }))
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('does not recreate the Leaflet GridLayer when MapWithWaypoints re-renders with unchanged data', () => {
    const { rerender, getByTestId, queryByTestId } = render(
      <UserLocationProvider>
        <MapWithWaypoints data={sampleData} />
      </UserLocationProvider>,
    )

    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)

    // Re-render parent with unchanged data reference (e.g., mobile BottomSheet toggle)
    rerender(
      <UserLocationProvider>
        <MapWithWaypoints data={sampleData} />
      </UserLocationProvider>,
    )

    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)

    // Click a spot marker to open SpotInformation, then close it
    fireEvent.click(getByTestId('spot-marker'))
    expect(getByTestId('spot-information')).toBeTruthy()
    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)

    fireEvent.click(getByTestId('close-spot-info'))
    expect(queryByTestId('spot-information')).toBeNull()
    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)
  })

  it('rebuilds the layer when data.heatmap changes and removes it when data resets to null', () => {
    const { rerender } = render(
      <UserLocationProvider>
        <MapWithWaypoints data={sampleData} />
      </UserLocationProvider>,
    )

    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)

    // Submitting new search settings produces a new data.heatmap array
    const nextData: SpotResponse = {
      ...sampleData,
      heatmap: [{ lat: 38.96, lon: -92.31, pollution_score: 0.1, stargazing_score: 0.95 }],
    }
    rerender(
      <UserLocationProvider>
        <MapWithWaypoints data={nextData} />
      </UserLocationProvider>,
    )

    expect(gridLayerInstances).toHaveLength(2)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(1)

    // Resetting data to null unmounts HeatmapLayer and removes the layer cleanly
    rerender(
      <UserLocationProvider>
        <MapWithWaypoints data={null} />
      </UserLocationProvider>,
    )

    expect(gridLayerInstances).toHaveLength(2)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(2)
  })

  it('rebuilds HeatmapLayer when a custom gradient prop changes', () => {
    const gradientA = { 0: '0,0,255', 1: '255,255,255' }
    const gradientB = { 0: '255,0,0', 1: '0,255,0' }

    const { rerender } = render(<HeatmapLayer points={sampleData.heatmap} gradient={gradientA} />)
    expect(gridLayerInstances).toHaveLength(1)

    // Same gradient reference does not rebuild
    rerender(<HeatmapLayer points={sampleData.heatmap} gradient={gradientA} />)
    expect(gridLayerInstances).toHaveLength(1)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(0)

    // New custom gradient triggers rebuild
    rerender(<HeatmapLayer points={sampleData.heatmap} gradient={gradientB} />)
    expect(gridLayerInstances).toHaveLength(2)
    expect(mapMock.removeLayer).toHaveBeenCalledTimes(1)
  })

  it('keeps UserLocationProvider context value reference stable across parent re-renders', () => {
    const seenValues: Array<ReturnType<typeof useSharedUserLocation>> = []

    function Consumer() {
      const ctx = useSharedUserLocation()
      seenValues.push(ctx)
      return null
    }

    const { rerender } = render(
      <UserLocationProvider>
        <Consumer />
      </UserLocationProvider>,
    )

    const beforeRerender = seenValues[seenValues.length - 1]

    rerender(
      <UserLocationProvider>
        <Consumer />
      </UserLocationProvider>,
    )

    const afterRerender = seenValues[seenValues.length - 1]
    expect(afterRerender).toBe(beforeRerender)
    expect(afterRerender.onLocationChange).toBe(beforeRerender.onLocationChange)
  })
})
