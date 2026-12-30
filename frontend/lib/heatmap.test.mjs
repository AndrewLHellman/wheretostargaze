import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  DEFAULT_HEATMAP_MAX_DISTANCE,
  HEATMAP_MAX_DISTANCE_MULTIPLIER,
  computeHeatmapMaxDistance,
} from './heatmap.ts'

test('computeHeatmapMaxDistance defaults to 0.02 when spacing is omitted or invalid', () => {
  assert.equal(computeHeatmapMaxDistance(undefined), DEFAULT_HEATMAP_MAX_DISTANCE)
  assert.equal(computeHeatmapMaxDistance(0), DEFAULT_HEATMAP_MAX_DISTANCE)
  assert.equal(computeHeatmapMaxDistance(-0.05), DEFAULT_HEATMAP_MAX_DISTANCE)
  assert.equal(computeHeatmapMaxDistance(Number.NaN), DEFAULT_HEATMAP_MAX_DISTANCE)
  assert.equal(computeHeatmapMaxDistance(Number.POSITIVE_INFINITY), DEFAULT_HEATMAP_MAX_DISTANCE)
})

test('computeHeatmapMaxDistance enforces 0.02 floor and >= 1.25 * grid_spacing_degrees', () => {
  const spacings = [0.01, 0.02, 0.05, 0.1, 0.24]
  for (const spacing of spacings) {
    const maxDistance = computeHeatmapMaxDistance(spacing)
    assert.ok(
      maxDistance >= DEFAULT_HEATMAP_MAX_DISTANCE,
      `Expected maxDistance (${maxDistance}) >= ${DEFAULT_HEATMAP_MAX_DISTANCE} for spacing ${spacing}`,
    )
    assert.ok(
      maxDistance >= spacing * HEATMAP_MAX_DISTANCE_MULTIPLIER - 1e-12,
      `Expected maxDistance (${maxDistance}) >= ${spacing * HEATMAP_MAX_DISTANCE_MULTIPLIER} for spacing ${spacing}`,
    )
    // Diagonal distance from cell center to nearest grid corner is (spacing * sqrt(2)) / 2
    const diagonalGap = (spacing * Math.SQRT2) / 2
    assert.ok(
      maxDistance > diagonalGap,
      `Expected maxDistance (${maxDistance}) > diagonalGap (${diagonalGap}) for spacing ${spacing}`,
    )
  }

  assert.equal(computeHeatmapMaxDistance(0.01), 0.02)
  assert.equal(computeHeatmapMaxDistance(0.02), 0.025)
  assert.equal(computeHeatmapMaxDistance(0.05), 0.0625)
  assert.equal(computeHeatmapMaxDistance(0.1), 0.125)
})

test('MapWithWaypoints passes scaled maxDistance to HeatmapLayer', () => {
  const source = readFileSync(new URL('../app/map/MapWithWaypoints.tsx', import.meta.url), 'utf8')
  assert.match(source, /computeHeatmapMaxDistance\(data\?\.grid_spacing_degrees\)/)
  assert.match(source, /<HeatmapLayer\s+points=\{data\?\.heatmap \|\| \[\]\}\s+maxDistance=\{heatmapMaxDistance\}\s*\/>/)
})
