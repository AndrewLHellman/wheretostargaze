'use client'

import React, { useId } from 'react'
import { RecommendedSpot } from '@/lib/types'
import { getSpotKey } from '@/lib/spotKey'

interface RecommendedSpotsListProps {
  spots: RecommendedSpot[]
  selectedSpot: RecommendedSpot | null
  onSelectSpot: (spot: RecommendedSpot, triggerElement: HTMLElement | null) => void
}

export default function RecommendedSpotsList({
  spots,
  selectedSpot,
  onSelectSpot,
}: RecommendedSpotsListProps) {
  const headingId = useId()
  const selectedKey = selectedSpot ? getSpotKey(selectedSpot) : null

  return (
    <section
      aria-labelledby={headingId}
      className='mt-3 border-t border-white/10 pt-3'
    >
      <div className='flex items-center justify-between mb-2'>
        <h3 id={headingId} className='text-sm font-semibold text-white'>
          Recommended Spots ({spots.length})
        </h3>
      </div>

      {spots.length === 0 ? (
        <p className='text-xs text-gray-400'>No recommended spots found in this area.</p>
      ) : (
        <ul className='space-y-1.5 max-h-56 overflow-y-auto pr-1' role='list'>
          {spots.map(spot => {
            const key = getSpotKey(spot)
            const isSelected = key === selectedKey
            return (
              <li key={key}>
                <button
                  type='button'
                  data-spot-list-key={key}
                  aria-pressed={isSelected}
                  onClick={e => onSelectSpot(spot, e.currentTarget)}
                  className={
                    'w-full text-left px-2.5 py-2 rounded-md border transition-colors ' +
                    'focus:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-1 focus-visible:ring-offset-gray-900 ' +
                    (isSelected
                      ? 'bg-purple-900/50 border-purple-400 text-white'
                      : 'bg-gray-800/70 border-gray-700 text-gray-100 hover:bg-gray-800 hover:border-gray-600')
                  }
                >
                  <div className='flex items-center justify-between gap-2'>
                    <span className='text-sm font-medium truncate'>{spot.name}</span>
                    <span className='text-xs font-semibold text-purple-300 shrink-0'>
                      {spot.stargazing_score.toFixed(2)}
                    </span>
                  </div>
                  <div className='text-xs text-gray-400 capitalize mt-0.5'>
                    {spot.place_type.replaceAll('_', ' ')}
                  </div>
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
