export const DEFAULT_HEATMAP_MAX_DISTANCE = 0.02
export const HEATMAP_MAX_DISTANCE_MULTIPLIER = 1.25

/**
 * Compute the HeatmapLayer interpolation cutoff distance (in degrees) from the
 * backend's adaptive grid spacing so adjacent grid cells always overlap without
 * leaving holes or disconnected dots.
 */
export function computeHeatmapMaxDistance(gridSpacingDegrees?: number): number {
  if (
    typeof gridSpacingDegrees !== 'number' ||
    !Number.isFinite(gridSpacingDegrees) ||
    gridSpacingDegrees <= 0
  ) {
    return DEFAULT_HEATMAP_MAX_DISTANCE
  }
  return Math.max(
    DEFAULT_HEATMAP_MAX_DISTANCE,
    gridSpacingDegrees * HEATMAP_MAX_DISTANCE_MULTIPLIER,
  )
}
