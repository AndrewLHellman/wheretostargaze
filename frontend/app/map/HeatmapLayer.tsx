'use client'

import { useMap } from 'react-leaflet'
import { memo, useEffect } from 'react'
import L from 'leaflet'
import type { HeatmapPoint } from '@/lib/types'
import {
  DEFAULT_GRADIENT,
  buildGradientLUT,
  buildSpatialGrid,
  getLutOffset,
  interpolateIntensityFromGrid,
  tileIntersectsBounds,
} from './heatmapUtils'

interface LeafletHeatOverlayProps {
  points: HeatmapPoint[]
  maxDistance?: number
  blur?: number
  opacity?: number
  gradient?: Record<number, string>
}

interface TileBoundsGridLayer extends L.GridLayer {
  _tileCoordsToBounds(coords: L.Coords): L.LatLngBounds
}

const HeatmapLayer = memo(function HeatmapLayer({
  points,
  maxDistance = 0.02,
  blur = 15,
  opacity = 0.3,
  gradient = DEFAULT_GRADIENT,
}: LeafletHeatOverlayProps) {
  const map = useMap()

  useEffect(() => {
    if (!map || points.length === 0) return

    // Ensure a pane above base tiles
    if (!map.getPane('heatmap')) {
      const pane = map.createPane('heatmap')
      pane.style.zIndex = '400'
      pane.style.pointerEvents = 'none'
    }

    const spatialIndex = buildSpatialGrid(points, maxDistance)
    const gradientLUT = buildGradientLUT(gradient, opacity)

    class HeatGrid extends L.GridLayer {
      createTile(coords: L.Coords, done: L.DoneCallback): HTMLElement {
        const tile = document.createElement('canvas')
        const size = this.getTileSize()
        tile.width = size.x
        tile.height = size.y

        const bounds = (this as unknown as TileBoundsGridLayer)._tileCoordsToBounds(coords)
        const nw = bounds.getNorthWest()
        const se = bounds.getSouthEast()

        const tileMinLat = Math.min(nw.lat, se.lat)
        const tileMaxLat = Math.max(nw.lat, se.lat)
        const tileMinLon = Math.min(nw.lng, se.lng)
        const tileMaxLon = Math.max(nw.lng, se.lng)

        if (!tileIntersectsBounds(tileMinLat, tileMaxLat, tileMinLon, tileMaxLon, spatialIndex, maxDistance)) {
          // Async done to ensure Leaflet emits load reliably even for blank tiles
          setTimeout(() => done(undefined, tile), 0)
          return tile
        }

        const ctx = tile.getContext('2d')!
        const image = ctx.createImageData(size.x, size.y)
        const data = image.data

        const step = 20 // draw blocks for speed
        const invMaxScore = 1 / spatialIndex.maxScore
        const latSpan = se.lat - nw.lat
        const lonSpan = se.lng - nw.lng

        for (let y = 0; y < size.y; y += step) {
          const lat = nw.lat + (latSpan * y) / size.y
          for (let x = 0; x < size.x; x += step) {
            const lon = nw.lng + (lonSpan * x) / size.x

            const rawIntensity = interpolateIntensityFromGrid(lat, lon, spatialIndex, maxDistance)
            if (rawIntensity <= 0) continue

            const normalized = rawIntensity * invMaxScore
            const lutOffset = getLutOffset(normalized > 1 ? 1 : normalized)
            if (lutOffset === 0) continue

            const r = gradientLUT[lutOffset]
            const g = gradientLUT[lutOffset + 1]
            const b = gradientLUT[lutOffset + 2]
            const a = gradientLUT[lutOffset + 3]

            for (let dy = 0; dy < step && y + dy < size.y; dy++) {
              const rowOffset = (y + dy) * size.x
              for (let dx = 0; dx < step && x + dx < size.x; dx++) {
                const idx = (rowOffset + x + dx) * 4
                data[idx] = r
                data[idx + 1] = g
                data[idx + 2] = b
                data[idx + 3] = a
              }
            }
          }
        }

        ctx.putImageData(image, 0, 0)
        if (blur > 0) {
          ctx.filter = `blur(${blur}px)`
          ctx.drawImage(tile, 0, 0)
          ctx.filter = 'none'
        }

        // Async done to ensure Leaflet emits load reliably
        setTimeout(() => done(undefined, tile), 0)
        return tile
      }
    }

    const layer = new HeatGrid({ pane: 'heatmap', tileSize: 256, opacity: 1 })
    layer.addTo(map)
    // if (layer.setZIndex) {
    //   layer.setZIndex(-100000)
    // } else console.error('No layer set z index')

    // When GridLayer finishes current batch
    const onLoad = () => window.dispatchEvent(new CustomEvent('heatmap:ready'))
    layer.on('load', onLoad)

    // Safety: if 'load' doesn't fire (all cached), still notify next frame
    const raf = requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('heatmap:ready'))
    })

    return () => {
      cancelAnimationFrame(raf)
      layer.off('load', onLoad)
      map.removeLayer(layer)
    }
  }, [map, points, maxDistance, blur, opacity, gradient])

  return null
})

export default HeatmapLayer
