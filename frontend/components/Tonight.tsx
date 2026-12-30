"use client";

import * as React from "react";
import { useSharedUserLocation } from "./UserLocationProvider";

type AstroEvent = {
  id: string;
  title: string;
  start: string;
  end?: string;
  kind: "sun" | "moon" | "planet" | "constellation" | "twilight" | "phase";
};

const DEFAULT_LOCATION = { lat: 38.95, lng: -92.33 };

export default function Tonight() {
  const { location, isResolved } = useSharedUserLocation();
  const lat = location?.lat ?? DEFAULT_LOCATION.lat;
  const lon = location?.lng ?? DEFAULT_LOCATION.lng;
  const [events, setEvents] = React.useState<AstroEvent[]>([]);
  const [loading, setLoading] = React.useState(true);

  React.useEffect(() => {
    if (!isResolved) return;

    const controller = new AbortController();
    let active = true;

    (async () => {
      setLoading(true);
      try {
        const url = new URL("/api/astro", window.location.origin);
        url.searchParams.set("lat", String(lat));
        url.searchParams.set("lon", String(lon));
        url.searchParams.set("mode", "tonight");
        const res = await fetch(url.toString(), { signal: controller.signal });
        if (!res.ok) {
          if (active) setEvents([]);
          return;
        }
        const json = await res.json();
        if (active) {
          setEvents(json.events ?? []);
        }
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") {
          return;
        }
        if (active) {
          setEvents([]);
        }
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    })();

    return () => {
      active = false;
      controller.abort();
    };
  }, [isResolved, lat, lon]);

  const tt = (iso: string) =>
    new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  const sunset = events.find(e => e.kind === "sun" && /sunset/i.test(e.title));
  const planetWins = events.filter(e => e.kind === "planet");

  return (
    <div className="mt-auto border-t border-white/10 pt-3">
      <div className="text-xs uppercase tracking-wide opacity-70 mb-2">Tonight</div>

      {loading ? (
        <div className="text-sm opacity-80">Loading…</div>
      ) : events.length === 0 ? (
        <div className="text-sm opacity-80">No items for tonight.</div>
      ) : (
        <ul className="space-y-1 text-sm">
          {sunset && (
            <li className="flex items-center gap-2 whitespace-nowrap">
              <span className="flex-1 truncate">Sunset</span>
              <span className="opacity-80 w-32 text-left shrink-0">{tt(sunset.start)}</span>
            </li>
          )}

          {planetWins.map(p => (
            <li key={p.id} className="flex items-center gap-2 whitespace-nowrap">
              <span className="flex-1 truncate">{p.title}</span>
              <span className="opacity-80 w-32 text-left shrink-0">
                {tt(p.start)}
                {p.end ? ` – ${tt(p.end)}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
