'use client'

import React, { useCallback, useEffect, useRef, useState } from 'react'
import { MapContainer, TileLayer, Tooltip, useMap, useMapEvents } from 'react-leaflet'
import type L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import LucideMarker from './LucideMarker'
import { SpotResponse, RecommendedSpot } from '@/lib/types'
import { getSpotKey } from '@/lib/spotKey'
import UserMarker from '@/components/UserMarker'
import HeatmapLayer from './HeatmapLayer'
import { computeHeatmapMaxDistance } from '@/lib/heatmap'
import SpotInformation from '@/components/SpotInformation'
import { useSharedUserLocation } from '@/components/UserLocationProvider'

interface Props {
  data: SpotResponse | null
  selectedSpot?: RecommendedSpot | null
  onSelectSpot?: (spot: RecommendedSpot | null, source?: 'marker' | 'list') => void
}

function RecenterMap({ lat, lng }: { lat: number; lng: number }) {
  const map = useMap()
  useEffect(() => {
    map.flyTo([lat, lng], map.getZoom())
  }, [map, lat, lng])
  return null
}

function MapInstanceBridge({ mapRef }: { mapRef: React.MutableRefObject<L.Map | null> }) {
  const map = useMap()
  useEffect(() => {
    mapRef.current = map
    return () => {
      mapRef.current = null
    }
  }, [map, mapRef])
  return null
}

function ClickHandler({ onLocationChange }: { onLocationChange: (loc: { lat: number; lng: number }) => void }) {
  useMapEvents({
    contextmenu(e) {
      onLocationChange({ lat: e.latlng.lat, lng: e.latlng.lng })
    },
  })

  return null
}

export default function MapWithWaypoints({ data, selectedSpot: controlledSelectedSpot, onSelectSpot }: Props) {
  const { location: userLocation, onLocationChange } = useSharedUserLocation()
  const [uncontrolledSelectedSpot, setUncontrolledSelectedSpot] = useState<RecommendedSpot | null>(null)
  const mapRef = useRef<L.Map | null>(null)
  const lastMarkerKeyRef = useRef<string | null>(null)

  const isControlled = onSelectSpot !== undefined
  const activeSelectedSpot = isControlled ? (controlledSelectedSpot ?? null) : uncontrolledSelectedSpot
  const selectedKey = activeSelectedSpot ? getSpotKey(activeSelectedSpot) : null

  const handleSelectSpot = useCallback(
    (spot: RecommendedSpot) => {
      lastMarkerKeyRef.current = getSpotKey(spot)
      if (isControlled) {
        onSelectSpot(spot, 'marker')
      } else {
        setUncontrolledSelectedSpot(spot)
      }
    },
    [isControlled, onSelectSpot],
  )

  const handleCloseSpot = useCallback(() => {
    if (isControlled) {
      onSelectSpot(null)
    } else {
      setUncontrolledSelectedSpot(null)
      const key = lastMarkerKeyRef.current
      if (key) {
        requestAnimationFrame(() => {
          const escapedKey = key.replaceAll('\\', '\\\\').replaceAll('"', '\\"')
          const btn = document.querySelector<HTMLElement>(
            `[data-spot-marker-key="${escapedKey}"]`,
          )
          btn?.focus()
        })
      }
    }
  }, [isControlled, onSelectSpot])

  const handleUseMapCenter = useCallback(() => {
    const map = mapRef.current
    if (!map || typeof map.getCenter !== 'function') return
    const center = map.getCenter()
    onLocationChange({ lat: center.lat, lng: center.lng })
  }, [onLocationChange])

  const heatmapMaxDistance = computeHeatmapMaxDistance(data?.grid_spacing_degrees)
  return (
    <div
      role='region'
      aria-label='Interactive stargazing map'
      className='relative h-full w-full'
    >
      <MapContainer
        style={{ height: '100%', width: '100%' }}
        center={userLocation ? [userLocation.lat, userLocation.lng] : [38.9452, -92.3288]}
        zoom={13}
        attributionControl={false}
      >
        <MapInstanceBridge mapRef={mapRef} />
        <TileLayer
          attribution='&copy; OpenStreetMap contributors &copy; CARTO'
          url='https://{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}'
          subdomains={['mt0', 'mt1', 'mt2', 'mt3']}
        />

        {/* Recenter map on user location updates */}
        {userLocation && <RecenterMap lat={userLocation.lat} lng={userLocation.lng} />}

        {/* Recenter map on selected spot */}
        {activeSelectedSpot && <RecenterMap lat={activeSelectedSpot.lat} lng={activeSelectedSpot.lon} />}

        {/* Heatmap */}
        {data?.heatmap && data.heatmap.length > 0 && (
          <HeatmapLayer points={data.heatmap} maxDistance={heatmapMaxDistance} />
        )}

        {/* User location */}
        {userLocation && <UserMarker position={[userLocation.lat, userLocation.lng]} />}

        {/* Recommended spots */}
        {data?.recommended_spots?.map((spot, i) => {
          const spotKey = getSpotKey(spot)
          const isSelected = spotKey === selectedKey
          return (
            <LucideMarker
              key={spotKey || i}
              position={[spot.lat, spot.lon]}
              size={28}
              color='#ffffffff'
              align='bottom'
              icon='telescope'
              ariaLabel={`Inspect ${spot.name}, score ${spot.stargazing_score.toFixed(2)}`}
              selected={isSelected}
              markerKey={spotKey}
              onClick={() => handleSelectSpot(spot)}
            >
              <Tooltip direction='top' offset={[0, -10]} opacity={1} permanent={false}>
                {spot.name}
              </Tooltip>
            </LucideMarker>
          )
        })}
        <ClickHandler onLocationChange={onLocationChange} />
      </MapContainer>

      <div className='pointer-events-none absolute top-3 left-14 z-[500]'>
        <button
          type='button'
          onClick={handleUseMapCenter}
          className='pointer-events-auto rounded-md bg-gray-900/90 px-3 py-1.5 text-xs font-medium text-white shadow-md border border-white/20 hover:bg-gray-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-2 focus-visible:ring-offset-gray-900 transition'
        >
          Set location to map center
        </button>
      </div>

      {!isControlled && activeSelectedSpot && (
        <SpotInformation spot={activeSelectedSpot} onClose={handleCloseSpot} />
      )}
    </div>
  )
}
