import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_GRADIENT,
  buildGradientLUT,
  buildSpatialGrid,
  getLutOffset,
  interpolateIntensityFromGrid,
  tileIntersectsBounds,
} from './heatmapUtils.ts'

/** Original brute-force interpolateIntensity for parity comparison */
function originalInterpolateIntensity(lat, lon, points, maxDistance = 0.05) {
  let numerator = 0
  let denominator = 0
  const epsilon = 0.00001

  points.forEach(p => {
    const dist = Math.sqrt((p.lat - lat) ** 2 + (p.lon - lon) ** 2)
    if (dist > maxDistance) return
    const weight = 1 / (dist + epsilon)
    numerator += weight * p.stargazing_score
    denominator += weight
  })

  if (denominator === 0) return 0
  return numerator / denominator
}

/** Original getColorFromGradient for parity comparison */
function originalGetColorFromGradient(value, gradient, opacity) {
  const stops = Object.keys(gradient)
    .map(Number)
    .sort((a, b) => a - b)
  if (value === 0) return [0, 0, 0, 0]
  if (value <= stops[0]) return [...gradient[stops[0]].split(',').map(Number).slice(0, 3), 255 * opacity]
  if (value >= stops[stops.length - 1])
    return [...gradient[stops[stops.length - 1]].split(',').map(Number).slice(0, 3), 255 * opacity]
  let lo = stops[0],
    hi = stops[stops.length - 1]
  for (let i = 0; i < stops.length - 1; i++) {
    if (value >= stops[i] && value <= stops[i + 1]) {
      lo = stops[i]
      hi = stops[i + 1]
      break
    }
  }
  const t = (value - lo) / (hi - lo)
  const ca = gradient[lo].split(',').map(Number).slice(0, 3)
  const cb = gradient[hi].split(',').map(Number).slice(0, 3)
  const out = ca.map((c, i) => c + (cb[i] - c) * t)
  return [...out, 255 * opacity]
}

test('interpolateIntensityFromGrid matches original across cell boundaries and negative coordinates', () => {
  const maxDistance = 0.02
  const points = [
    // Western hemisphere (negative lon) around Columbia, MO
    { lat: 38.94, lon: -92.34, pollution_score: 0.4, stargazing_score: 0.6 },
    { lat: 38.9599, lon: -92.3201, pollution_score: 0.3, stargazing_score: 0.85 },
    { lat: 38.9601, lon: -92.3199, pollution_score: 0.2, stargazing_score: 0.95 },
    { lat: 38.98, lon: -92.3, pollution_score: 0.5, stargazing_score: 0.35 },
    // Southern & Western hemisphere (both negative)
    { lat: -33.86, lon: -70.66, pollution_score: 0.2, stargazing_score: 0.75 },
    { lat: -33.8799, lon: -70.6401, pollution_score: 0.1, stargazing_score: 0.9 },
    // Crossing 0,0
    { lat: -0.005, lon: -0.005, pollution_score: 0.2, stargazing_score: 0.5 },
    { lat: 0.005, lon: 0.005, pollution_score: 0.1, stargazing_score: 1.0 },
  ]

  const index = buildSpatialGrid(points, maxDistance)
  assert.equal(index.count, points.length)
  assert.equal(index.maxScore, 1.0)

  const queries = [
    // Exact cell boundary in negative lon
    [38.96, -92.32],
    // Slightly inside adjacent cells
    [38.955, -92.325],
    [38.965, -92.315],
    // Just within maxDistance of a boundary point
    [38.94 + 0.0199, -92.34],
    // Just outside maxDistance
    [38.94 + 0.0201, -92.34],
    // Sparse area far from all points
    [40.5, -95.0],
    // Southern hemisphere negative lat/lon
    [-33.87, -70.65],
    [-33.88, -70.64],
    // Origin crossing
    [0, 0],
    [-0.01, 0.01],
  ]

  for (const [lat, lon] of queries) {
    const expected = originalInterpolateIntensity(lat, lon, points, maxDistance)
    const actual = interpolateIntensityFromGrid(lat, lon, index, maxDistance)
    assert.ok(
      Math.abs(actual - expected) < 1e-12,
      `Mismatch at (${lat}, ${lon}): expected ${expected}, got ${actual}`,
    )
  }
})

test('buildGradientLUT and getLutOffset match original getColorFromGradient within quantization tolerance', () => {
  const opacities = [0, 0.3, 0.75, 1]
  const gradients = [
    DEFAULT_GRADIENT,
    { 0.9: '10,20,30', 0.2: '200,100,50', 0.5: '100,200,150' }, // unsorted keys & inset endpoints
    { 0.5: '120,60,240' }, // single stop
  ]

  for (const gradient of gradients) {
    for (const opacity of opacities) {
      const lut = buildGradientLUT(gradient, opacity)
      assert.equal(lut.length, 256 * 4)

      // Zero maps to transparent [0, 0, 0, 0]
      const zeroOffset = getLutOffset(0)
      assert.equal(zeroOffset, 0)
      assert.deepEqual(Array.from(lut.slice(0, 4)), [0, 0, 0, 0])

      // Very small positive value maps to non-transparent entry 1
      const tinyOffset = getLutOffset(0.0005)
      assert.equal(tinyOffset, 4)

      for (let step = 1; step <= 100; step++) {
        const value = step / 100
        const expected = new Uint8ClampedArray(originalGetColorFromGradient(value, gradient, opacity))
        const offset = getLutOffset(value)
        const actual = lut.slice(offset, offset + 4)

        for (let ch = 0; ch < 4; ch++) {
          assert.ok(
            Math.abs(actual[ch] - expected[ch]) <= 3,
            `Channel ${ch} mismatch at value=${value}, opacity=${opacity}: expected ${expected[ch]}, got ${actual[ch]}`,
          )
        }
      }
    }
  }
})

test('handles maxScore === 0, negative scores, maxDistance <= 0, and empty points without NaN/Infinity', () => {
  const zeroScorePoints = [
    { lat: 38.94, lon: -92.33, pollution_score: 0, stargazing_score: 0 },
    { lat: 38.95, lon: -92.32, pollution_score: 0, stargazing_score: 0 },
  ]
  const zeroIndex = buildSpatialGrid(zeroScorePoints, 0.02)
  assert.equal(zeroIndex.maxScore, 0)
  assert.equal(tileIntersectsBounds(38.9, 39.0, -92.4, -92.2, zeroIndex, 0.02), false)
  assert.equal(interpolateIntensityFromGrid(38.94, -92.33, zeroIndex, 0.02), 0)

  const negativeScorePoints = [{ lat: 38.94, lon: -92.33, pollution_score: 0, stargazing_score: -5 }]
  const negIndex = buildSpatialGrid(negativeScorePoints, 0.02)
  assert.equal(negIndex.maxScore, 0)
  assert.equal(tileIntersectsBounds(38.9, 39.0, -92.4, -92.2, negIndex, 0.02), false)

  const validPoints = [{ lat: 38.94, lon: -92.33, pollution_score: 0.5, stargazing_score: 0.8 }]
  for (const badDist of [0, -0.02, Number.NaN, Number.POSITIVE_INFINITY]) {
    const badIndex = buildSpatialGrid(validPoints, badDist)
    assert.equal(badIndex.count, 0)
    assert.equal(interpolateIntensityFromGrid(38.94, -92.33, badIndex, badDist), 0)
    assert.equal(tileIntersectsBounds(38.9, 39.0, -92.4, -92.2, badIndex, badDist), false)
  }

  const emptyIndex = buildSpatialGrid([], 0.02)
  assert.equal(emptyIndex.count, 0)
  assert.equal(emptyIndex.maxScore, 0)
  assert.equal(tileIntersectsBounds(38.9, 39.0, -92.4, -92.2, emptyIndex, 0.02), false)

  assert.equal(getLutOffset(Number.NaN), 0)
  assert.equal(getLutOffset(-0.5), 0)
  assert.equal(getLutOffset(Number.POSITIVE_INFINITY), 0)
})

test('tileIntersectsBounds skips disjoint tiles and includes tiles within maxDistance padding', () => {
  const maxDistance = 0.02
  const points = [
    { lat: 38.9, lon: -92.4, pollution_score: 0.2, stargazing_score: 0.5 },
    { lat: 39.0, lon: -92.2, pollution_score: 0.1, stargazing_score: 0.9 },
  ]
  const index = buildSpatialGrid(points, maxDistance)

  // Overlapping tile
  assert.equal(tileIntersectsBounds(38.92, 38.98, -92.35, -92.25, index, maxDistance), true)

  // Tile outside raw bounds but within maxDistance padding (north of 39.0 by 0.015)
  assert.equal(tileIntersectsBounds(39.015, 39.1, -92.35, -92.25, index, maxDistance), true)

  // Disjoint tile (north of 39.0 + 0.02)
  assert.equal(tileIntersectsBounds(39.025, 39.1, -92.35, -92.25, index, maxDistance), false)

  // Disjoint tile (west of -92.4 - 0.02)
  assert.equal(tileIntersectsBounds(38.9, 39.0, -92.6, -92.425, index, maxDistance), false)
})

test('full tile pixel output parity between original brute-force and optimized spatial grid + LUT', () => {
  const maxDistance = 0.02
  const opacity = 0.3
  const tileSize = 256
  const step = 20

  const points = []
  for (let i = 0; i < 10; i++) {
    for (let j = 0; j < 10; j++) {
      points.push({
        lat: 38.9 + i * 0.008,
        lon: -92.38 + j * 0.008,
        pollution_score: 0.3,
        stargazing_score: ((i * 7 + j * 13) % 100) / 100,
      })
    }
  }

  const nw = { lat: 38.99, lng: -92.39 }
  const se = { lat: 38.89, lng: -92.29 }

  // Original rendering
  const origData = new Uint8ClampedArray(tileSize * tileSize * 4)
  const origMaxScore = Math.max(...points.map(p => p.stargazing_score))
  for (let y = 0; y < tileSize; y += step) {
    for (let x = 0; x < tileSize; x += step) {
      const lat = nw.lat + ((se.lat - nw.lat) * y) / tileSize
      const lon = nw.lng + ((se.lng - nw.lng) * x) / tileSize
      const nearest = Math.min(...points.map(p => Math.hypot(p.lat - lat, p.lon - lon)))
      let intensity = 0
      if (nearest <= maxDistance) {
        intensity = originalInterpolateIntensity(lat, lon, points, maxDistance)
        intensity = Math.min(intensity / origMaxScore, 1)
      }
      const color = originalGetColorFromGradient(intensity, DEFAULT_GRADIENT, opacity)
      for (let dy = 0; dy < step && y + dy < tileSize; dy++) {
        for (let dx = 0; dx < step && x + dx < tileSize; dx++) {
          const idx = ((y + dy) * tileSize + (x + dx)) * 4
          origData[idx] = color[0]
          origData[idx + 1] = color[1]
          origData[idx + 2] = color[2]
          origData[idx + 3] = color[3]
        }
      }
    }
  }

  // Optimized rendering
  const spatialIndex = buildSpatialGrid(points, maxDistance)
  const gradientLUT = buildGradientLUT(DEFAULT_GRADIENT, opacity)
  const optData = new Uint8ClampedArray(tileSize * tileSize * 4)
  const invMaxScore = 1 / spatialIndex.maxScore

  for (let y = 0; y < tileSize; y += step) {
    const lat = nw.lat + ((se.lat - nw.lat) * y) / tileSize
    for (let x = 0; x < tileSize; x += step) {
      const lon = nw.lng + ((se.lng - nw.lng) * x) / tileSize
      const rawIntensity = interpolateIntensityFromGrid(lat, lon, spatialIndex, maxDistance)
      if (rawIntensity <= 0) continue
      const normalized = rawIntensity * invMaxScore
      const lutOffset = getLutOffset(normalized > 1 ? 1 : normalized)
      if (lutOffset === 0) continue
      const r = gradientLUT[lutOffset]
      const g = gradientLUT[lutOffset + 1]
      const b = gradientLUT[lutOffset + 2]
      const a = gradientLUT[lutOffset + 3]
      for (let dy = 0; dy < step && y + dy < tileSize; dy++) {
        const rowOffset = (y + dy) * tileSize
        for (let dx = 0; dx < step && x + dx < tileSize; dx++) {
          const idx = (rowOffset + x + dx) * 4
          optData[idx] = r
          optData[idx + 1] = g
          optData[idx + 2] = b
          optData[idx + 3] = a
        }
      }
    }
  }

  let maxDiff = 0
  for (let i = 0; i < origData.length; i++) {
    const diff = Math.abs(origData[i] - optData[i])
    if (diff > maxDiff) maxDiff = diff
    // Exact transparency parity on alpha channel
    if (i % 4 === 3) {
      assert.equal(optData[i] === 0, origData[i] === 0, `Alpha transparency mismatch at pixel ${i / 4}`)
    }
  }
  assert.ok(maxDiff <= 3, `Expected max channel diff <= 3 from 256-entry LUT quantization, got ${maxDiff}`)
})
