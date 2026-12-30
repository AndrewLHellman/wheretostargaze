'use client'

import { Marker } from 'react-leaflet'
import L, { LatLngExpression, PointTuple } from 'leaflet'
import React, { PropsWithChildren, useMemo } from 'react'

type Align = 'center' | 'bottom' | 'bottom-left' | 'bottom-right' | 'top' | 'top-left' | 'top-right' | 'left' | 'right'

export type MarkerIconName = 'flag-triangle-right' | 'telescope'

const ICON_INNER_MARKUP: Record<MarkerIconName, string> = {
  'flag-triangle-right':
    '<path d="M6 22V2.8a.8.8 0 0 1 1.17-.71l11.38 5.69a.8.8 0 0 1 0 1.44L6 15.5"></path>',
  telescope:
    '<path d="m10.065 12.493-6.18 1.318a.934.934 0 0 1-1.108-.702l-.537-2.15a1.07 1.07 0 0 1 .691-1.265l13.504-4.44"></path>' +
    '<path d="m13.56 11.747 4.332-.924"></path>' +
    '<path d="m16 21-3.105-6.21"></path>' +
    '<path d="M16.485 5.94a2 2 0 0 1 1.455-2.425l1.09-.272a1 1 0 0 1 1.212.727l1.515 6.06a1 1 0 0 1-.727 1.213l-1.09.272a2 2 0 0 1-2.425-1.455z"></path>' +
    '<path d="m6.158 8.633 1.114 4.456"></path>' +
    '<path d="m8 21 3.105-6.21"></path>' +
    '<circle cx="12" cy="13" r="2"></circle>',
}

function escapeSvgAttribute(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
}

export function buildMarkerSvg(iconName: MarkerIconName, size: number, color: string): string {
  const safeSize = Number.isFinite(size) && size > 0 ? size : 24
  const safeColor = escapeSvgAttribute(color)
  const inner = ICON_INNER_MARKUP[iconName]
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${safeSize}" height="${safeSize}" viewBox="0 0 24 24" fill="none" stroke="${safeColor}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="lucide lucide-${iconName}" aria-hidden="true">${inner}</svg>`
}

export function buildMarkerButtonHtml(
  iconName: MarkerIconName,
  size: number,
  color: string,
  ariaLabel = 'Map marker',
  selected = false,
  markerKey?: string,
): string {
  const safeAriaLabel = escapeSvgAttribute(ariaLabel)
  const pressedAttr = selected ? ' aria-pressed="true"' : ' aria-pressed="false"'
  const selectedClass = selected ? ' lucide-marker-btn--selected' : ''
  const keyAttr = markerKey ? ` data-spot-marker-key="${escapeSvgAttribute(markerKey)}"` : ''
  const svg = buildMarkerSvg(iconName, size, color)
  return `<button type="button" class="lucide-marker-btn${selectedClass}" aria-label="${safeAriaLabel}"${pressedAttr}${keyAttr}>${svg}</button>`
}

const iconCache = new Map<string, L.DivIcon>()

export function clearIconCache(): void {
  iconCache.clear()
}

function getDivIcon(
  iconName: MarkerIconName,
  size: number,
  color: string,
  align: Align,
  anchor?: PointTuple,
  ariaLabel = 'Map marker',
  selected = false,
  markerKey?: string,
): L.DivIcon {
  const anchorKey = anchor ? `${anchor[0]},${anchor[1]}` : ''
  const cacheKey = `${iconName}|${size}|${color}|${align}|${anchorKey}|${ariaLabel}|${selected ? '1' : '0'}|${markerKey ?? ''}`
  const cached = iconCache.get(cacheKey)
  if (cached) return cached

  const html = buildMarkerButtonHtml(iconName, size, color, ariaLabel, selected, markerKey)

  // Map alignment strings to iconAnchor coordinates
  const anchors: Record<Align, [number, number]> = {
    center: [size / 2, size / 2],
    bottom: [size / 2, size],
    top: [size / 2, 0],
    left: [0, size / 2],
    right: [size, size / 2],
    'bottom-left': [0, size],
    'bottom-right': [size, size],
    'top-left': [0, 0],
    'top-right': [size, 0],
  }

  const leafletIcon = L.divIcon({
    html,
    className: '', // remove default styles
    iconSize: [size, size],
    iconAnchor: anchor ? (anchor.map(it => it * size) as PointTuple) : anchors[align],
  })

  iconCache.set(cacheKey, leafletIcon)
  return leafletIcon
}

type Props = {
  position: LatLngExpression
  size?: number
  color?: string
  align?: Align
  anchor?: PointTuple
  onRightClick?: () => void
  onClick?: () => void
  icon?: MarkerIconName
  ariaLabel?: string
  selected?: boolean
  markerKey?: string
}

export default function LucideMarker({
  position,
  size = 24,
  color = 'red',
  align = 'center',
  anchor,
  onRightClick,
  onClick,
  icon = 'flag-triangle-right',
  ariaLabel = 'Map marker',
  selected = false,
  markerKey,
  children,
}: PropsWithChildren<Props>) {
  const anchorX = anchor?.[0]
  const anchorY = anchor?.[1]

  const leafletIcon = useMemo(() => {
    const resolvedAnchor: PointTuple | undefined =
      anchorX !== undefined && anchorY !== undefined ? [anchorX, anchorY] : undefined
    return getDivIcon(icon, size, color, align, resolvedAnchor, ariaLabel, selected, markerKey)
  }, [icon, size, color, align, anchorX, anchorY, ariaLabel, selected, markerKey])

  return (
    <Marker
      position={position}
      icon={leafletIcon}
      keyboard={false}
      eventHandlers={{
        contextmenu: e => {
          e.originalEvent.preventDefault() // prevent browser menu
          onRightClick?.()
        },
        click: () => {
          onClick?.()
        },
      }}
    >
      {children}
    </Marker>
  )
}
