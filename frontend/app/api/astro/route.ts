import { NextRequest, NextResponse } from "next/server";
import {
  Body,
  Constellation,
  Equator,
  Horizon,
  MoonPhase,
  Observer,
  MakeTime,
  SiderealTime,
} from "astronomy-engine";

/* ---------- Types ---------- */
type Event = {
  id: string;
  title: string;
  start: string;  // ISO
  end?: string;   // ISO
  kind: "sun" | "moon" | "planet" | "constellation" | "twilight" | "phase";
  meta?: Record<string, any>;
};
type AnyJson = Record<string, any>;

/* ---------- Helpers ---------- */
const iso = (d: Date) => d.toISOString();

function floorTo5Min(d: Date) {
  const n = new Date(d);
  n.setSeconds(0, 0);
  n.setMinutes(n.getMinutes() - (n.getMinutes() % 5));
  return n;
}

async function usnoOneDay(lat: number, lon: number, dateISO: string) {
  const url = `https://aa.usno.navy.mil/api/rstt/oneday?date=${dateISO}&coords=${lat},${lon}`;
  const res = await fetch(url, { next: { revalidate: 1800 } });
  if (!res.ok) throw new Error(`USNO ${res.status}`);
  return (await res.json()) as AnyJson;
}

// USNO returns UTC times "HH:MM[:SS]" (tz:0). Convert to ISO (UTC).
function toISO_utc(dateISO: string, hhmm?: string) {
  if (!hhmm || hhmm.includes("--")) return undefined;
  const m = hhmm.match(/^(\d{2}):(\d{2})(?::(\d{2}))?$/);
  if (!m) return undefined;
  const [_, H, M, S] = m;
  const d = new Date(`${dateISO}T00:00:00.000Z`);
  d.setUTCHours(Number(H), Number(M), S ? Number(S) : 0, 0);
  return d.toISOString();
}

/** Night window = [end of civil twilight today → begin of civil twilight tomorrow] (UTC ISO). */
async function civilNightWindow(lat: number, lon: number, localDate: Date) {
  const dayISO = localDate.toISOString().slice(0, 10);
  const next = new Date(localDate);
  next.setDate(next.getDate() + 1);
  const nextISO = next.toISOString().slice(0, 10);

  const [today, tomorrow] = await Promise.all([
    usnoOneDay(lat, lon, dayISO),
    usnoOneDay(lat, lon, nextISO),
  ]);

  const sundataToday = today?.properties?.data?.sundata ?? [];
  const sundataTomorrow = tomorrow?.properties?.data?.sundata ?? [];

  const endCivilToday = toISO_utc(
    dayISO,
    sundataToday.find((x: any) => x.phen === "End Civil Twilight")?.time
  );
  const beginCivilTomorrow = toISO_utc(
    nextISO,
    sundataTomorrow.find((x: any) => x.phen === "Begin Civil Twilight")?.time
  );

  // Fallback: sunset/sunrise if civil twilight absent
  const sunset = toISO_utc(dayISO, sundataToday.find((x: any) => x.phen === "Set")?.time);
  const sunrise = toISO_utc(nextISO, sundataTomorrow.find((x: any) => x.phen === "Rise")?.time);

  return {
    startISO: endCivilToday ?? sunset,
    endISO: beginCivilTomorrow ?? sunrise,
    todayJSON: today,
  };
}

/** Planet visibility during [startISO, endISO] when Sun alt ≤ -12° and planet alt ≥ minAltDeg. */
function planetWindows(
  lat: number,
  lon: number,
  startISO: string,
  endISO: string,
  minAltDeg = 20,
  stepMinutes = 5
): Event[] {
  const obs = new Observer(lat, lon, 0);
  const bodies: Body[] = [Body.Mercury, Body.Venus, Body.Mars, Body.Jupiter, Body.Saturn];

  const start = new Date(startISO);
  const end = new Date(endISO);
  const events: Event[] = [];

  for (const body of bodies) {
    let open: Date | null = null;

    for (let t = floorTo5Min(new Date(start)); t <= end; t = new Date(t.getTime() + stepMinutes * 60000)) {
      const time = MakeTime(t);

      // Sun altitude
      const sunEq = Equator(Body.Sun, time, obs, true, true); // ra (hours), dec (deg)
      const sunH = Horizon(time, obs, sunEq.ra, sunEq.dec, "normal").altitude;

      // Planet altitude
      const beq = Equator(body, time, obs, true, true);
      const bH = Horizon(time, obs, beq.ra, beq.dec, "normal").altitude;

      const visible = sunH <= -12 && bH >= minAltDeg;

      if (visible && !open) open = new Date(t);
      if (!visible && open) {
        events.push({
          id: `${Body[body]}-${open.toISOString()}`,
          title: `${Body[body]} visible`,
          start: iso(open),
          end: iso(t),
          kind: "planet",
          meta: { minAltDeg },
        });
        open = null;
      }
    }
    if (open) {
      events.push({
        id: `${Body[body]}-${open.toISOString()}-tail`,
        title: `${Body[body]} visible`,
        start: iso(open),
        end: endISO,
        kind: "planet",
        meta: { minAltDeg },
      });
    }
  }
  return events;
}

/** Constellation near zenith each hour between start and end (rough “what’s overhead”). */
function zenithConstellations(lat: number, _lon: number, startISO: string, endISO: string): Event[] {
  const start = new Date(startISO);
  const end = new Date(endISO);
  const hours = Math.max(1, Math.floor((end.getTime() - start.getTime()) / 3600000));
  const events: Event[] = [];

  for (let i = 0; i <= hours; i++) {
    const t = new Date(start.getTime() + i * 3600000);
    const time = MakeTime(t);

    // Zenith approx: RA ≈ local sidereal time (hours), Dec ≈ latitude (deg)
    const lstHours = SiderealTime(time);  // RA in hours
    const raHours = lstHours;
    const decDeg = lat;                   // declination ~ latitude (deg)
    const info = Constellation(raHours, decDeg);
    events.push({
      id: `zenith-${t.toISOString()}`,
      title: `Overhead: ${info.name}`,
      start: iso(t),
      kind: "constellation",
      meta: { code: info.symbol },
    });
  }
  return events;
}

/* ---------- Cache & Coordinate Helpers ---------- */
const TONIGHT_CACHE_CONTROL = "public, max-age=300, s-maxage=1800, stale-while-revalidate=3600";
const TONIGHT_CACHE_TTL_MS = 30 * 60 * 1000;
const TONIGHT_CACHE_MAX_ENTRIES = 500;

type TonightCacheEntry = {
  events: Event[];
  expiresAt: number;
};

const tonightCache = new Map<string, TonightCacheEntry>();

function roundCoord(value: number): number {
  const rounded = Math.round(value * 100) / 100;
  return Object.is(rounded, -0) ? 0 : rounded;
}

function getCachedTonight(key: string): Event[] | null {
  const entry = tonightCache.get(key);
  if (!entry) return null;
  if (entry.expiresAt <= Date.now()) {
    tonightCache.delete(key);
    return null;
  }
  return entry.events;
}

function setCachedTonight(key: string, events: Event[]) {
  const now = Date.now();
  if (tonightCache.size >= TONIGHT_CACHE_MAX_ENTRIES) {
    for (const [k, v] of tonightCache) {
      if (v.expiresAt <= now) {
        tonightCache.delete(k);
      }
    }
    if (tonightCache.size >= TONIGHT_CACHE_MAX_ENTRIES) {
      const oldestKey = tonightCache.keys().next().value;
      if (oldestKey !== undefined) {
        tonightCache.delete(oldestKey);
      }
    }
  }
  tonightCache.set(key, { events, expiresAt: now + TONIGHT_CACHE_TTL_MS });
}

/* ---------- Route ---------- */
export async function GET(req: NextRequest) {
  try {
    const { searchParams } = new URL(req.url);
    const latParam = searchParams.get("lat");
    const lonParam = searchParams.get("lon");
    const parsedLat = latParam !== null && latParam !== "" ? Number(latParam) : 38.95;
    const parsedLon = lonParam !== null && lonParam !== "" ? Number(lonParam) : -92.33;
    const lat = roundCoord(Number.isFinite(parsedLat) ? parsedLat : 38.95);
    const lon = roundCoord(Number.isFinite(parsedLon) ? parsedLon : -92.33);
    const mode = (searchParams.get("mode") ?? "tonight") as "tonight" | "future";
    const days = Math.min(Number(searchParams.get("days") ?? (mode === "future" ? 60 : 2)), 60);

    if (mode === "tonight") {
      const now = new Date();
      const utcDate = now.toISOString().slice(0, 10);
      const cacheKey = `${lat.toFixed(2)},${lon.toFixed(2)}:${utcDate}`;

      const cachedEvents = getCachedTonight(cacheKey);
      if (cachedEvents) {
        return NextResponse.json(
          { events: cachedEvents },
          { headers: { "Cache-Control": TONIGHT_CACHE_CONTROL } }
        );
      }

      // night window (end civil twilight → begin civil twilight)
      const { startISO, endISO, todayJSON } = await civilNightWindow(lat, lon, now);
      const events: Event[] = [];

      if (!startISO || !endISO) {
        return NextResponse.json({ events }); // graceful empty (uncached)
      }

      // Sunset (single item)
      const sundataToday = todayJSON?.properties?.data?.sundata ?? [];
      const sunsetISO = toISO_utc(
        utcDate,
        sundataToday.find((x: any) => x.phen === "Set")?.time
      );
      if (sunsetISO) events.push({ id: `sunset-${sunsetISO}`, title: "Sunset", start: sunsetISO, kind: "sun" });

      // Planet windows during darkness
      events.push(...planetWindows(lat, lon, startISO, endISO, 20, 5));

      // Overhead constellations hourly
      events.push(...zenithConstellations(lat, lon, startISO, endISO));

      if (events.length === 0) {
        return NextResponse.json({ events }); // do not cache empty fallback responses
      }

      setCachedTonight(cacheKey, events);
      return NextResponse.json(
        { events },
        { headers: { "Cache-Control": TONIGHT_CACHE_CONTROL } }
      );
    }

    // FUTURE: principal moon phases over next N days (local compute)
    const start = new Date();
    const events: Event[] = [];
    for (let i = 0; i < days; i++) {
      const t = new Date(start);
      t.setDate(t.getDate() + i);
      const phaseDeg = MoonPhase(MakeTime(t)); // 0=new, 90=1st qtr, 180=full, 270=last qtr
      const phases = [
        { deg: 0, name: "New Moon" },
        { deg: 90, name: "First Quarter" },
        { deg: 180, name: "Full Moon" },
        { deg: 270, name: "Last Quarter" },
      ];
      for (const p of phases) {
        const diff = Math.min(Math.abs(phaseDeg - p.deg), 360 - Math.abs(phaseDeg - p.deg));
        if (diff <= 1.5) {
          events.push({ id: `phase-${p.name}-${t.toISOString()}`, title: p.name, start: iso(t), kind: "phase" });
        }
      }
    }
    return NextResponse.json({ events });
  } catch (err: unknown) {
    console.error("Error in /api/astro:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}
