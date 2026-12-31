import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'

const markerRenderSpy = vi.fn()

vi.mock('leaflet', () => ({
  icon: vi.fn((options: Record<string, unknown>) => ({ options })),
}))

vi.mock('react-leaflet', () => ({
  Marker: (props: Record<string, unknown>) => {
    markerRenderSpy(props)
    return <div data-testid='user-leaflet-marker' />
  },
}))

import UserMarker from './UserMarker'

describe('UserMarker', () => {
  afterEach(() => {
    cleanup()
    markerRenderSpy.mockClear()
  })

  it('sets alt and title to "Your selected location" on the Leaflet Marker', () => {
    render(<UserMarker position={[38.9452, -92.3288]} />)

    expect(markerRenderSpy).toHaveBeenCalledTimes(1)
    const props = markerRenderSpy.mock.calls[0][0]
    expect(props.alt).toBe('Your selected location')
    expect(props.title).toBe('Your selected location')
  })
})
