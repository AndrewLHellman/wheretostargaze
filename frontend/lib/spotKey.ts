import { RecommendedSpot } from './types'

export function getSpotKey(spot: Pick<RecommendedSpot, 'name' | 'lat' | 'lon'>): string {
  return `${spot.lat.toFixed(6)},${spot.lon.toFixed(6)},${spot.name}`
}
