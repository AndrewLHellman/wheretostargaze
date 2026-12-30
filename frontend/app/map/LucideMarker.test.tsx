import React, { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'

const divIconMock = vi.fn((options: Record<string, unknown>) => ({ options }))
const markerRenderSpy = vi.fn()

vi.mock('leaflet', () => ({
  default: {
    divIcon: (options: Record<string, unknown>) => divIconMock(options),
  },
}))

vi.mock('react-leaflet', () => ({
  Marker: (props: {
    position: unknown
    icon: unknown
    eventHandlers?: {
      click?: () => void
      contextmenu?: (e: { originalEvent: { preventDefault: () => void } }) => void
    }
    children?: ReactNode
  }) => {
    markerRenderSpy(props)
    return <div data-testid='leaflet-marker'>{props.children}</div>
  },
}))

import LucideMarker, { buildMarkerButtonHtml, buildMarkerSvg, clearIconCache } from './LucideMarker'

describe('LucideMarker', () => {
  beforeEach(() => {
    clearIconCache()
    divIconMock.mockClear()
    markerRenderSpy.mockClear()
  })

  afterEach(() => {
    cleanup()
  })

  it('generates static SVG markup for telescope and flag-triangle-right icons', () => {
    const telescopeSvg = buildMarkerSvg('telescope', 28, '#ffffffff')
    expect(telescopeSvg).toContain('width="28" height="28"')
    expect(telescopeSvg).toContain('stroke="#ffffffff"')
    expect(telescopeSvg).toContain('class="lucide lucide-telescope"')
    expect(telescopeSvg).toContain('<circle cx="12" cy="13" r="2"></circle>')

    const flagSvg = buildMarkerSvg('flag-triangle-right', 24, 'red')
    expect(flagSvg).toContain('width="24" height="24"')
    expect(flagSvg).toContain('stroke="red"')
    expect(flagSvg).toContain('class="lucide lucide-flag-triangle-right"')
  })

  it('escapes special characters in the color attribute to prevent broken SVG markup', () => {
    const svg = buildMarkerSvg('telescope', 24, 'red" onload="alert(1)<>&\'')
    expect(svg).toContain('stroke="red&quot; onload=&quot;alert(1)&lt;&gt;&amp;&#39;"')
    expect(svg).not.toContain('onload="alert(1)"')
  })

  it('caches L.divIcon instances by icon, size, color, align, and serialized anchor', () => {
    const { rerender } = render(
      <LucideMarker position={[38.94, -92.32]} size={28} color='#ffffffff' align='bottom' icon='telescope' />,
    )
    expect(divIconMock).toHaveBeenCalledTimes(1)
    const firstIcon = markerRenderSpy.mock.calls[0][0].icon

    // Re-rendering with identical props reuses cached L.divIcon
    rerender(
      <LucideMarker position={[38.95, -92.33]} size={28} color='#ffffffff' align='bottom' icon='telescope' />,
    )
    expect(divIconMock).toHaveBeenCalledTimes(1)
    expect(markerRenderSpy.mock.calls[1][0].icon).toBe(firstIcon)

    // Distinct numeric anchor arrays must not share the same L.divIcon
    rerender(
      <LucideMarker position={[38.95, -92.33]} size={28} color='#ffffffff' anchor={[0.5, 1]} icon='telescope' />,
    )
    expect(divIconMock).toHaveBeenCalledTimes(2)
    const anchorIconA = markerRenderSpy.mock.calls[2][0].icon
    expect(anchorIconA).not.toBe(firstIcon)

    rerender(
      <LucideMarker position={[38.95, -92.33]} size={28} color='#ffffffff' anchor={[0.5, 0.5]} icon='telescope' />,
    )
    expect(divIconMock).toHaveBeenCalledTimes(3)
    const anchorIconB = markerRenderSpy.mock.calls[3][0].icon
    expect(anchorIconB).not.toBe(anchorIconA)

    // A fresh array with identical numeric anchor values hits the cache
    rerender(
      <LucideMarker position={[38.95, -92.33]} size={28} color='#ffffffff' anchor={[0.5, 1]} icon='telescope' />,
    )
    expect(divIconMock).toHaveBeenCalledTimes(3)
    expect(markerRenderSpy.mock.calls[4][0].icon).toBe(anchorIconA)
  })

  it('forwards click and right-click handlers to Leaflet Marker', () => {
    const onClick = vi.fn()
    const onRightClick = vi.fn()
    const preventDefault = vi.fn()

    render(
      <LucideMarker
        position={[38.94, -92.32]}
        icon='telescope'
        onClick={onClick}
        onRightClick={onRightClick}
      />,
    )

    const handlers = markerRenderSpy.mock.calls[0][0].eventHandlers
    handlers.click()
    expect(onClick).toHaveBeenCalledTimes(1)

    handlers.contextmenu({ originalEvent: { preventDefault } })
    expect(preventDefault).toHaveBeenCalledTimes(1)
    expect(onRightClick).toHaveBeenCalledTimes(1)
  })

  it('renders a native accessible button inside L.divIcon with aria-label, aria-pressed, and aria-hidden SVG', () => {
    const html = buildMarkerButtonHtml(
      'telescope',
      28,
      '#ffffffff',
      'Inspect O\'Brien\'s "Dark" Sky, score 0.91',
      true,
      '38.94,-92.32,spot',
    )

    expect(html).toContain('<button type="button"')
    expect(html).toContain('class="lucide-marker-btn lucide-marker-btn--selected"')
    expect(html).toContain('aria-label="Inspect O&#39;Brien&#39;s &quot;Dark&quot; Sky, score 0.91"')
    expect(html).toContain('aria-pressed="true"')
    expect(html).toContain('data-spot-marker-key="38.94,-92.32,spot"')
    expect(html).toContain('aria-hidden="true"')

    render(
      <LucideMarker
        position={[38.94, -92.32]}
        icon='telescope'
        ariaLabel='Inspect Rock Bridge, score 0.89'
        selected={false}
      />,
    )

    const markerProps = markerRenderSpy.mock.calls[0][0]
    expect(markerProps.keyboard).toBe(false)
    const iconOptions = divIconMock.mock.calls[0][0]
    expect(iconOptions.html).toContain('<button type="button"')
    expect(iconOptions.html).toContain('aria-label="Inspect Rock Bridge, score 0.89"')
    expect(iconOptions.html).toContain('aria-pressed="false"')
  })
})
