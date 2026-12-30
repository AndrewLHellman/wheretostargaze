import type { HeatmapPoint } from '@/lib/types'

export const DEFAULT_GRADIENT: Record<number, string> = {
  0: '255,0,0', // red
  0.4: '255,80,0', // reddish-orange
  0.6: '255,180,0', // orange-yellow
  0.8: '200,255,0', // yellow-green
  1: '0,255,0', // green
}

export interface SpatialGridIndex {
  cellSize: number
  buckets: Map<number, Map<number, HeatmapPoint[]>>
  minLat: number
  maxLat: number
  minLon: number
  maxLon: number
  maxScore: number
  count: number
}

const INTERPOLATION_EPSILON = 0.00001

/**
 * Build a uniform 2D spatial grid index keyed by integer cell coordinates
 * Math.floor(lat / maxDistance) and Math.floor(lon / maxDistance), while
 * tracking dataset bounds and maxScore in a single pass.
 */
export function buildSpatialGrid(points: HeatmapPoint[], maxDistance: number): SpatialGridIndex {
  const buckets = new Map<number, Map<number, HeatmapPoint[]>>()

  if (points.length === 0 || maxDistance <= 0 || !Number.isFinite(maxDistance)) {
    return {
      cellSize: maxDistance,
      buckets,
      minLat: Infinity,
      maxLat: -Infinity,
      minLon: Infinity,
      maxLon: -Infinity,
      maxScore: 0,
      count: 0,
    }
  }

  let minLat = Infinity
  let maxLat = -Infinity
  let minLon = Infinity
  let maxLon = -Infinity
  let maxScore = 0

  for (let i = 0; i < points.length; i++) {
    const p = points[i]
    if (p.lat < minLat) minLat = p.lat
    if (p.lat > maxLat) maxLat = p.lat
    if (p.lon < minLon) minLon = p.lon
    if (p.lon > maxLon) maxLon = p.lon
    if (p.stargazing_score > maxScore) maxScore = p.stargazing_score

    const cellLat = Math.floor(p.lat / maxDistance)
    const cellLon = Math.floor(p.lon / maxDistance)

    let row = buckets.get(cellLat)
    if (!row) {
      row = new Map<number, HeatmapPoint[]>()
      buckets.set(cellLat, row)
    }

    let bucket = row.get(cellLon)
    if (!bucket) {
      bucket = []
      row.set(cellLon, bucket)
    }
    bucket.push(p)
  }

  return {
    cellSize: maxDistance,
    buckets,
    minLat,
    maxLat,
    minLon,
    maxLon,
    maxScore,
    count: points.length,
  }
}

/**
 * Returns true if a tile bounding box intersects the dataset bounding box
 * padded by maxDistance.
 */
export function tileIntersectsBounds(
  tileMinLat: number,
  tileMaxLat: number,
  tileMinLon: number,
  tileMaxLon: number,
  index: SpatialGridIndex,
  maxDistance: number,
): boolean {
  if (index.count === 0 || maxDistance <= 0 || index.maxScore <= 0) {
    return false
  }
  return !(
    tileMaxLat < index.minLat - maxDistance ||
    tileMinLat > index.maxLat + maxDistance ||
    tileMaxLon < index.minLon - maxDistance ||
    tileMinLon > index.maxLon + maxDistance
  )
}

/**
 * Single-pass inverse distance weighting over the 3x3 grid cells around (lat, lon).
 * Filters by squared distance before computing Math.sqrt.
 * Returns 0 when no points fall within maxDistance (denominator === 0).
 */
export function interpolateIntensityFromGrid(
  lat: number,
  lon: number,
  index: SpatialGridIndex,
  maxDistance: number,
): number {
  if (index.count === 0 || maxDistance <= 0) return 0

  const cellSize = index.cellSize
  const cellLat = Math.floor(lat / cellSize)
  const cellLon = Math.floor(lon / cellSize)
  const maxDistSq = maxDistance * maxDistance

  let numerator = 0
  let denominator = 0

  for (let dLat = -1; dLat <= 1; dLat++) {
    const row = index.buckets.get(cellLat + dLat)
    if (!row) continue

    for (let dLon = -1; dLon <= 1; dLon++) {
      const bucket = row.get(cellLon + dLon)
      if (!bucket) continue

      for (let i = 0; i < bucket.length; i++) {
        const p = bucket[i]
        const dLatPt = p.lat - lat
        const dLonPt = p.lon - lon
        const distSq = dLatPt * dLatPt + dLonPt * dLonPt
        if (distSq > maxDistSq) continue

        const weight = 1 / (Math.sqrt(distSq) + INTERPOLATION_EPSILON)
        numerator += weight * p.stargazing_score
        denominator += weight
      }
    }
  }

  if (denominator === 0) return 0
  return numerator / denominator
}

interface ParsedStop {
  pos: number
  r: number
  g: number
  b: number
}

/**
 * Precompute a 256-entry RGBA lookup table (length 1024) from gradient stops and opacity.
 * Index 0 is transparent [0, 0, 0, 0]. Entries 1..255 map normalized values i/255 in (0, 1]
 * to RGBA bytes with alpha = 255 * opacity.
 */
export function buildGradientLUT(gradient: Record<number, string>, opacity: number): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 4)

  const parsedStops: ParsedStop[] = Object.keys(gradient)
    .map(key => {
      const pos = Number(key)
      const parts = gradient[pos].split(',').map(Number)
      return {
        pos,
        r: parts[0] ?? 0,
        g: parts[1] ?? 0,
        b: parts[2] ?? 0,
      }
    })
    .filter(s => Number.isFinite(s.pos))
    .sort((a, b) => a.pos - b.pos)

  if (parsedStops.length === 0) {
    return lut
  }

  const alpha = 255 * opacity
  const first = parsedStops[0]
  const last = parsedStops[parsedStops.length - 1]

  // Entry 0 stays [0, 0, 0, 0] (transparent)
  for (let i = 1; i < 256; i++) {
    const value = i / 255
    const offset = i * 4

    if (value <= first.pos) {
      lut[offset] = first.r
      lut[offset + 1] = first.g
      lut[offset + 2] = first.b
      lut[offset + 3] = alpha
      continue
    }

    if (value >= last.pos) {
      lut[offset] = last.r
      lut[offset + 1] = last.g
      lut[offset + 2] = last.b
      lut[offset + 3] = alpha
      continue
    }

    let lo = first
    let hi = last
    for (let s = 0; s < parsedStops.length - 1; s++) {
      if (value >= parsedStops[s].pos && value <= parsedStops[s + 1].pos) {
        lo = parsedStops[s]
        hi = parsedStops[s + 1]
        break
      }
    }

    const span = hi.pos - lo.pos
    const t = span > 0 ? (value - lo.pos) / span : 0
    lut[offset] = lo.r + (hi.r - lo.r) * t
    lut[offset + 1] = lo.g + (hi.g - lo.g) * t
    lut[offset + 2] = lo.b + (hi.b - lo.b) * t
    lut[offset + 3] = alpha
  }

  return lut
}

/**
 * Maps a normalized intensity in [0, 1] to a byte offset in the 256-entry RGBA LUT.
 * Any value <= 0 (or non-finite) maps to offset 0 (transparent).
 * Any positive value maps to entries 1..255 so small positive intensities remain visible.
 */
export function getLutOffset(normalizedIntensity: number): number {
  if (!Number.isFinite(normalizedIntensity) || normalizedIntensity <= 0) {
    return 0
  }
  const idx = Math.round(normalizedIntensity * 255)
  const clamped = idx < 1 ? 1 : idx > 255 ? 255 : idx
  return clamped * 4
}
