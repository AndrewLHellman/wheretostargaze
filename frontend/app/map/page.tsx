'use client';

import dynamic from 'next/dynamic';
import SettingsMenu from '@/components/SettingsMenu';
import Tonight from '@/components/Tonight';
// import CalendarPopup from '@/components/CalendarPopup';
import BottomSheet from '@/components/BottomSheet';
import RecommendedSpotsList from '@/components/RecommendedSpotsList';
import SpotInformation from '@/components/SpotInformation';
import { UserLocationProvider, useSharedUserLocation } from '@/components/UserLocationProvider';
import { useState, useEffect, useRef, useCallback } from 'react';
import { RecommendedSpot, SpotResponse } from '@/lib/types';
import { getSpotKey } from '@/lib/spotKey';

const MapWithWaypoints = dynamic(() => import('./MapWithWaypoints'), { ssr: false });
// ⬇️ your new components (you said you named them like this)
import NewSpotForm from '@/components/NewSpotForm';

const HEADER_H = 56;

function useIsMobile(breakpoint = 768): boolean | null {
  const [isMobile, setIsMobile] = useState<boolean | null>(null);
  // guard against SSR
  useEffect(() => {
    const mq = window.matchMedia(`(max-width: ${breakpoint - 1}px)`);
    const update = () => setIsMobile(mq.matches);
    update();
    mq.addEventListener('change', update);
    return () => mq.removeEventListener('change', update);
  }, [breakpoint]);
  return isMobile;
}

type FocusTrigger = {
  source: 'marker' | 'list';
  key: string;
  element: HTMLElement | null;
};

function restoreTriggerFocus(trigger: FocusTrigger | null) {
  if (!trigger) return;
  const focusTarget = () => {
    if (trigger.element && trigger.element.isConnected) {
      trigger.element.focus();
      return;
    }
    const attr = trigger.source === 'marker' ? 'data-spot-marker-key' : 'data-spot-list-key';
    const selector = `[${attr}="${trigger.key.replaceAll('\\', '\\\\').replaceAll('"', '\\"')}"]`;
    const found = document.querySelector<HTMLElement>(selector);
    found?.focus();
  };
  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(focusTarget);
  } else {
    setTimeout(focusTarget, 0);
  }
}

function MapPageContent() {
  const [data, setData] = useState<SpotResponse | null>(null);
  const [selectedSpot, setSelectedSpot] = useState<RecommendedSpot | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [statusMessage, setStatusMessage] = useState('');
  const isMobile = useIsMobile();

  const { location } = useSharedUserLocation();
  const prevLocationRef = useRef<{ lat: number; lng: number } | null>(null);
  const lastTriggerRef = useRef<FocusTrigger | null>(null);

  useEffect(() => {
    if (!location) {
      prevLocationRef.current = null;
      return;
    }
    const prev = prevLocationRef.current;
    if (!prev || prev.lat !== location.lat || prev.lng !== location.lng) {
      prevLocationRef.current = location;
      setStatusMessage(
        `Location set to ${location.lat.toFixed(4)}, ${location.lng.toFixed(4)}.`,
      );
    }
  }, [location]);

  const handleDataResponse = useCallback((nextData: SpotResponse | null) => {
    setData(nextData);
    setSelectedSpot(null);
    if (!nextData) {
      setStatusMessage('Search results cleared.');
      return;
    }
    const count = nextData.recommended_spots?.length ?? 0;
    if (count === 0) {
      setStatusMessage('No recommended stargazing spots found.');
    } else if (count === 1) {
      setStatusMessage('1 recommended stargazing spot found.');
    } else {
      setStatusMessage(`${count} recommended stargazing spots found.`);
    }
  }, []);

  const handleSelectSpotFromList = useCallback(
    (spot: RecommendedSpot, triggerElement: HTMLElement | null) => {
      lastTriggerRef.current = {
        source: 'list',
        key: getSpotKey(spot),
        element: triggerElement,
      };
      setSelectedSpot(spot);
    },
    [],
  );

  const handleSelectSpotFromMap = useCallback(
    (spot: RecommendedSpot | null, source: 'marker' | 'list' = 'marker') => {
      if (spot) {
        const activeEl =
          document.activeElement instanceof HTMLElement ? document.activeElement : null;
        lastTriggerRef.current = {
          source,
          key: getSpotKey(spot),
          element: activeEl,
        };
        setSelectedSpot(spot);
      } else {
        setSelectedSpot(null);
        const trigger = lastTriggerRef.current;
        lastTriggerRef.current = null;
        restoreTriggerFocus(trigger);
      }
    },
    [],
  );

  return (
    <>
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
        {statusMessage}
      </div>

      {/* Mobile header */}
      {isMobile === true && (
        <header
          className="fixed top-0 left-0 right-0 z-[60] bg-gray-950 text-white border-b border-white/10 px-3 flex items-center justify-between"
          style={{ height: HEADER_H }}
        >
          <div className="font-semibold">WhereToStarGaze</div>
          <button
            type="button"
            onClick={() => setSheetOpen(true)}
            className="px-3 py-1.5 rounded bg-purple-600 text-white text-sm hover:bg-purple-500 active:scale-[0.98] transition focus:outline-none focus-visible:ring-2 focus-visible:ring-purple-400"
          >
            Filters
          </button>
        </header>
      )}

      {/* Layout */}
      <div
        className="flex"
        style={{ height: isMobile ? '100svh' : '100vh', paddingTop: isMobile ? HEADER_H : 0 }}
      >
        {/* Desktop sidebar */}
        {isMobile === false && (
          <aside className="w-80 h-full flex-none bg-gray-900 text-white border-r border-gray-800 p-3 flex flex-col overflow-y-auto z-[30]">
            <SettingsMenu sidebar onResponse={handleDataResponse} />
            {data && (
              <RecommendedSpotsList
                spots={data.recommended_spots ?? []}
                selectedSpot={selectedSpot}
                onSelectSpot={handleSelectSpotFromList}
              />
            )}
            <div className="mt-auto pt-3 space-y-2">
              <NewSpotForm />
              <Tonight />
              {/* <CalendarPopup /> */}
            </div>
          </aside>
        )}

        {/* Map */}
        <main className="relative flex-1">
          <div className="absolute inset-0 z-0">
            <MapWithWaypoints
              data={data}
              selectedSpot={selectedSpot}
              onSelectSpot={handleSelectSpotFromMap}
            />
          </div>
        </main>
      </div>

      {/* Mobile bottom sheet for Filters */}
      {isMobile === true && (
        <BottomSheet
          open={sheetOpen}
          onClose={() => setSheetOpen(false)}
          title="Filters"
          height="78svh"
        >
          <div className="space-y-4">
            <SettingsMenu sidebar onResponse={handleDataResponse} />
            {data && (
              <RecommendedSpotsList
                spots={data.recommended_spots ?? []}
                selectedSpot={selectedSpot}
                onSelectSpot={handleSelectSpotFromList}
              />
            )}
            <div className="pt-3 border-t border-white/10">
              <Tonight />
              {/* <CalendarPopup /> */}
            </div>
          </div>
        </BottomSheet>
      )}

      {selectedSpot && (
        <SpotInformation
          spot={selectedSpot}
          onClose={() => handleSelectSpotFromMap(null)}
        />
      )}
    </>
  );
}

export default function MapPage() {
  return (
    <UserLocationProvider>
      <MapPageContent />
    </UserLocationProvider>
  );
}
