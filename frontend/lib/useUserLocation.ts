import { useCallback, useEffect, useRef, useState } from 'react'

const GEOLOCATION_TIMEOUT_MS = 4000

export function useUserLocation() {
  const [location, setLocation] = useState<{ lat: number; lng: number } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [isResolved, setIsResolved] = useState(false)
  const settledRef = useRef(false)

  useEffect(() => {
    let storedCoords: { lat: number; lng: number } | null = null
    try {
      const stored = localStorage.getItem('userLocation')
      if (stored) {
        const parsed = JSON.parse(stored)
        if (
          parsed &&
          typeof parsed.lat === 'number' &&
          Number.isFinite(parsed.lat) &&
          typeof parsed.lng === 'number' &&
          Number.isFinite(parsed.lng)
        ) {
          storedCoords = { lat: parsed.lat, lng: parsed.lng }
        }
      }
    } catch {
      // ignore storage or parse error
    }

    if (storedCoords) {
      settledRef.current = true
      setLocation(storedCoords)
      setIsResolved(true)
      return
    }

    if ('geolocation' in navigator && navigator.geolocation) {
      let cancelled = false

      const finish = (apply: () => void) => {
        if (cancelled || settledRef.current) return
        settledRef.current = true
        clearTimeout(timeoutId)
        apply()
        setIsResolved(true)
      }

      const timeoutId = setTimeout(() => {
        finish(() => {
          setError('Geolocation timed out')
        })
      }, GEOLOCATION_TIMEOUT_MS)

      navigator.geolocation.getCurrentPosition(
        pos => {
          finish(() => {
            const coords = {
              lat: pos.coords.latitude,
              lng: pos.coords.longitude,
            }
            setLocation(coords)
            try {
              localStorage.setItem('userLocation', JSON.stringify(coords))
            } catch {
              // ignore storage error
            }
          })
        },
        err => {
          finish(() => {
            setError(err.message)
          })
        },
        { enableHighAccuracy: true, timeout: GEOLOCATION_TIMEOUT_MS },
      )

      return () => {
        cancelled = true
        clearTimeout(timeoutId)
      }
    } else {
      settledRef.current = true
      setError('Geolocation not supported')
      setIsResolved(true)
    }
  }, [])

  const onLocationChange = useCallback((loc: { lat: number; lng: number }) => {
    settledRef.current = true
    setLocation(loc)
    setIsResolved(true)
  }, [])

  return { location, error, isResolved, onLocationChange }
}
