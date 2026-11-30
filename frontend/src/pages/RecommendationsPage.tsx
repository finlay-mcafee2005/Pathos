import type React from "react";
import { useState, useEffect } from "react";
import { Link, useNavigate } from "react-router-dom";
import { MapContainer, TileLayer, Polyline, CircleMarker, useMap } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import L from "leaflet";
import { useRouteActions } from "../components/RouteExportButtons";
import { type PlanInput } from "../utils/routeExport";
import AdjustBar, { type Adjust, type TodayPrefs } from "../components/AdjustBar";
import ElevationProfile, { type Profile, climbFt, wayHeights, withWay } from "../components/ElevationProfile";
import RouteArrows from "../components/RouteArrows";
import { type GroupMatch, formatMeetTime, sessionTitle } from "./GroupsPage";
import { footRoute, isStraight } from "../utils/footRoute";
import { API_URL } from "../utils/format";

// The phone/browser location, or null if it's not allowed or takes too long (then home is used).
function currentPosition(precise = false): Promise<[number, number] | null> {
  // precise: they tapped "Use my location", so wait longer and ask for a GPS-quality fix
  const wait = precise ? 15000 : 6000;
  return new Promise((resolve) => {
    if (!navigator.geolocation) return resolve(null);
    const timer = setTimeout(() => resolve(null), wait);
    navigator.geolocation.getCurrentPosition(
      (p) => { clearTimeout(timer); resolve([p.coords.latitude, p.coords.longitude]); },
      () => { clearTimeout(timer); resolve(null); },
      { enableHighAccuracy: precise, maximumAge: precise ? 0 : 5 * 60 * 1000, timeout: wait }
    );
  });
}

// Same rule as the backend (backend/app/scoring/difficulty.py): effort = km + climb / 100 m;
// under 5 easy, under 10 moderate, else hard; one level up when it averages 50 m+ a km.
function classifyDifficulty(km: number, climbM: number): "easy" | "moderate" | "hard" {
  const effort = km + climbM / 100;
  let level = effort < 5 ? 0 : effort < 10 ? 1 : 2;
  if (km > 0 && climbM / km >= 50) level = Math.min(level + 1, 2);
  return (["easy", "moderate", "hard"] as const)[level];
}

// The whole thing as one line: origin -> (streets) -> route start -> route. The
// street path is pinned to the exact origin and start so there's never a gap or jump.
function fullLine(rec: Recommendation): [number, number][] {
  const way = rec.approach_path ?? [];
  // only when the route starts close by and is run from where they are; otherwise just the route
  if ((rec.approach_km ?? 0) <= 0 || way.length < 2 || !rec.home) return rec.path;
  return [rec.home, ...way, rec.path[0], ...rec.path];
}

function MapResizer({ path, extra = [] }: { path: [number, number][]; extra?: [number, number][] }) {
  const map = useMap();
  useEffect(() => {
    if (path.length < 2) return;
    const fit = () => {
      map.invalidateSize();
      const bounds = [...path, ...extra].reduce(
        (b, [lat, lon]) => b.extend([lat, lon]),
        L.latLngBounds([path[0]])
      );
      // room on the left for the rank badge, and at the bottom for the fade into the card;
      // otherwise fill the map (fractional zoom, so a tall route isn't zoomed a whole level too far out)
      map.fitBounds(bounds, { paddingTopLeft: [56, 16], paddingBottomRight: [18, 26], animate: false });
    };
    const t = setTimeout(fit, 60);
    // refit whenever the card changes size (images/fonts loading, rotating the phone)
    const ro = new ResizeObserver(() => fit());
    ro.observe(map.getContainer());
    return () => { clearTimeout(t); ro.disconnect(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map, JSON.stringify(path[0]), JSON.stringify(path[path.length - 1]), path.length, extra.length]);
  return null;
}

// The map's shape follows the route's: a wide route gets a wide, shorter map, a tall one a
// taller map (height / width of the route's box, kept between 0.42 and 0.8).
function mapAspect(path: [number, number][]): number {
  if (path.length < 2) return 0.5;
  const lats = path.map((p) => p[0]), lons = path.map((p) => p[1]);
  const kx = Math.cos((lats[0] * Math.PI) / 180);
  const h = Math.max(...lats) - Math.min(...lats);
  const w = (Math.max(...lons) - Math.min(...lons)) * kx;
  if (w <= 0) return 0.8;
  return Math.min(0.8, Math.max(0.42, (h / w) * 1.15 + 0.06));   // a little extra for the badge and fade
}

type Recommendation = {
  recommendation_id?: string;
  rank?: number;
  route_id: string | null;
  route_name: string;
  score: number;
  reasons: string[];
  notice?: string | null;
  needs_drive?: boolean;                // starts beyond their travel limit (shown anyway, and said so)
  difficulty_label?: string;
  approach_km?: number;                 // each way, home -> start (0 = travel there instead)
  approach_path?: [number, number][];   // the streets from home to the start
  home?: [number, number];
  travel_km?: number | null;
  drive_minutes?: number | null;          // by car to the start / parking, for drive-to picks
  origin_source?: "current" | "home" | "chosen";
  origin_vague?: boolean;     // planned from home, and home is only a neighborhood (its middle)
  origin_label?: string | null;   // planned from the phone's location, or the signup address            // home -> start, when it's farther than a run-there   // e.g. "Long, gentle" for a flat run that's Hard only by length   // e.g. a gentler route a little beyond the travel limit
  distance_km: number;
  elevation_gain_m: number;
  difficulty: string;
  surface_type?: string;
  estimated_minutes?: number;
  run_type?: { labels: string[]; note: string; fits?: boolean | null };
  distance_fit?: "match" | "near" | "off" | null;   // how close to the distance they wanted (backend)
  distance_note?: string | null;                   // "1.4 mi shorter than you planned"   // "Run type & mood" in plain words (backend)
  score_breakdown?: Record<string, number>;
  effective_distance_km?: number;
  run_format?: string;
  repeat_count?: number;
  path: [number, number][];
  elevation_profile?: Profile | null;    // the run's elevation along the way (feet over miles)
  perfect_points?: number;            // match % = (score - 100) / this
  // facts shown in "Why this route"
  target_km?: number | null;
  shade_pct?: number | null;
  scenic_pct?: number | null;
  busy_pct?: number | null;
  freeway_crossings?: number | null;
  stops_per_km?: number | null;           // traffic lights per km
  unsafe_crossings?: number | null;       // busy-road crossings with no crosswalk or light
  downtown_pct?: number | null;
  turns_per_km?: number | null;
  stem_km?: number | null;
  start_label?: string | null;          // driving there: where to park
  join_at?: string | null;              // running there: the intersection where you join the route
  park?: [number, number] | null;
  turnaround_km?: number | null;
  days_since_run?: number | null;
  your_rating?: number | null;
  feels_like_f?: number | null;
};

// Plain-language explanation for each scoring factor.
// [when it raised the score, when it lowered the score]
// Raw scores start at 100 and add or lose points per factor; in practice a
// weak route lands around 80 and an excellent one around 170. Show that span
// as a 0-100% match so it reads like every other rating.
const BASE_SCORE = 100;          // every route's starting score in the engine
const PERFECT_POINTS = 85;       // points a route that fits everything earns
// Match % is simply points earned out of a perfect +85, so the number on the
// card is exactly the total in "Why this route" divided by 85. (85 leaves room
// at the top: in a 192-pick audit the best routes scored +75 to +78, so strong
// picks read in the 80s-90s instead of piling up at 100%.)
// perfect = what a route that fits everything could earn for THIS check-in (sent by the
// server; it grows with each extra thing asked for). Capped at 99%: nothing is perfect.
function matchPct(score: number, perfect: number = PERFECT_POINTS): number {
  return Math.round(Math.max(0, Math.min(0.99, (score - BASE_SCORE) / perfect)) * 100);
}

// The card shows a plain label instead of the raw %: the % is points out of a
// "fits everything" route, so 45% reads like a failing grade when it's really
// "decent, with one thing off". The exact % is in the label's tooltip.
function matchLabel(score: number, perfect?: number): { text: string; tone: "great" | "good" | "look" } {
  const pct = matchPct(score, perfect);
  if (pct >= 70) return { text: "Great match", tone: "great" };
  if (pct >= 50) return { text: "Good match", tone: "good" };
  return { text: "Worth a look", tone: "look" };
}


type Conditions = {
  run_time: string;
  run_at?: string | null;     // exact start they picked, "HH:MM"
  temp_f: number | null;
  feels_like_f: number | null;
  uv_index: number | null;
  wind_mph: number | null;
  us_aqi: number | null;
  rain_last_48h_mm: number;
  rain_chance_pct?: number | null;   // highest chance of rain from the start of the run to the finish
  rain_expected_mm?: number;         // rain forecast to fall during the run
  run_ends?: string | null;          // local ISO time the run should finish
  sunset: string | null;
  minutes_until_sunset: number | null;
  is_tomorrow?: boolean;
  now_temp_f?: number | null;
  now_feels_like_f?: number | null;
  heat_cut_pct?: number | null;
  cooler_option?: { run_time: string; label: string; clock: string; feels_like_f: number; cooler_by_f: number } | null;
};

function aqiLabel(aqi: number): string {
  if (aqi <= 50) return "Good";
  if (aqi <= 100) return "Moderate";
  if (aqi <= 150) return "Unhealthy for some";
  if (aqi <= 200) return "Unhealthy";
  return "Very unhealthy";
}

function formatClockTime(iso: string): string {
  const [, time] = iso.split("T");
  const [h, m] = time.split(":").map(Number);
  const hour12 = ((h + 11) % 12) + 1;
  return `${hour12}:${String(m).padStart(2, "0")} ${h < 12 ? "am" : "pm"}`;
}

// Conditions card: stat tiles in the app's blue, turning orange / red when a value
// is worth watching (heat, bad air, strong wind, lots of rain, little daylight left).
const COND_ICONS: Record<string, string[]> = {
  temp: ["M14 14.8V4a2 2 0 0 0-4 0v10.8a4 4 0 1 0 4 0z"],
  air: ["M3 8h11a3 3 0 1 0-3-3", "M3 12h15a3 3 0 1 1-3 3", "M3 16h7"],
  uv: ["M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"],
  wind: ["M3 8h11a3 3 0 1 0-3-3", "M3 12h15a3 3 0 1 1-3 3"],
  rain: ["M7 15a4 4 0 0 1 .5-8 5.5 5.5 0 0 1 10.5 2 3.5 3.5 0 0 1 0 6", "M9 18l-1 2M13 18l-1 2M17 18l-1 2"],
  sunset: ["M17 18a5 5 0 0 0-10 0", "M12 9V3M4.2 10.2l1.4 1.4M1 18h2M21 18h2M18.4 11.6l1.4-1.4M23 22H1", "M16 6l-4 3-4-3"],
};

// The app's blue by default; orange / red only when a value is worth watching.
const TONE = "var(--accent)";
const WARM = "#EA580C";
const BAD = "#DC2626";
function tempTone(f: number) { return f < 85 ? TONE : f < 95 ? WARM : BAD; }
function aqiTone(a: number) { return a <= 100 ? TONE : a <= 150 ? WARM : BAD; }

function condStats(c: Conditions) {
  const out: { label: string; value: string; unit?: string; tone: string; icon: string }[] = [];
  const feels = c.feels_like_f ?? c.temp_f;
  if (feels != null) out.push({ label: "Feels like", value: String(Math.round(feels)), unit: "°F", tone: tempTone(feels), icon: "temp" });
  if (c.us_aqi != null) out.push({ label: `Air ${aqiLabel(c.us_aqi).toLowerCase()}`, value: String(Math.round(c.us_aqi)), tone: aqiTone(c.us_aqi), icon: "air" });
  // UV only while the sun is up (a 0 after dark tells them nothing)
  if (c.uv_index != null && Math.round(c.uv_index) >= 1)
    out.push({ label: `UV ${uvLevel(c.uv_index).toLowerCase()}`, value: String(Math.round(c.uv_index)), tone: c.uv_index >= 6 ? WARM : TONE, icon: "uv" });
  if (c.wind_mph != null && c.wind_mph >= 12)
    out.push({ label: "Wind", value: String(Math.round(c.wind_mph)), unit: "mph", tone: c.wind_mph >= 20 ? WARM : TONE, icon: "wind" });
  // chance of rain while they're out (start to finish), always shown so "0%" reads as good news
  if (c.rain_chance_pct != null)
    out.push({ label: c.rain_expected_mm && c.rain_expected_mm >= 0.5 ? `Rain · ${c.rain_expected_mm} mm` : "Rain chance",
               value: String(c.rain_chance_pct), unit: "%", tone: c.rain_chance_pct >= 60 ? BAD : c.rain_chance_pct >= 30 ? WARM : TONE, icon: "rain" });
  if (c.rain_last_48h_mm >= 1)
    out.push({ label: "Rain, past 2 days", value: String(c.rain_last_48h_mm), unit: "mm", tone: c.rain_last_48h_mm >= 5 ? WARM : TONE, icon: "rain" });
  if (c.sunset) {
    const t = formatClockTime(c.sunset);
    out.push({ label: "Sunset", value: t.slice(0, -3), unit: t.slice(-2), tone: c.minutes_until_sunset != null && c.minutes_until_sunset < 75 ? WARM : TONE, icon: "sunset" });
  }
  return out;
}

// US EPA UV index categories
function uvLevel(uv: number): string {
  const u = Math.round(uv);
  return u <= 2 ? "Low" : u <= 5 ? "Moderate" : u <= 7 ? "High" : u <= 10 ? "Very high" : "Extreme";
}

// sunscreen advice for the hour they'll run (EPA: protect your skin from UV 3 up)
function sunscreenNote(c: Conditions): { title: string; detail: string; tone: "good" | "info" | "warm" } | null {
  if (c.uv_index == null) return null;
  const u = Math.round(c.uv_index);
  if (u <= 2) return c.minutes_until_sunset != null && c.minutes_until_sunset > 0 && u > 0
    ? { title: "No sunscreen needed", detail: "UV is low for this run.", tone: "good" } : null;
  if (u <= 5) return { title: "Wear sunscreen", detail: `UV ${u} is moderate. SPF 30 or higher.`, tone: "info" };
  if (u <= 7) return { title: "Sunscreen and a hat", detail: `UV ${u} is high. Shady routes help.`, tone: "warm" };
  return { title: "Sunscreen, hat and sunglasses",
           detail: `UV ${u} is ${uvLevel(u).toLowerCase()}: you can burn in under 15 minutes. Shade or an earlier run is better.`,
           tone: "warm" };
}

// one short sentence about how conditions are shaping today's picks
function conditionsVerdict(c: Conditions): string {
  const feels = c.feels_like_f ?? c.temp_f;
  const notes: string[] = [];
  if (feels != null && feels >= 95) notes.push("it's dangerously hot");
  else if (feels != null && feels >= 85) notes.push("it's hot");
  else if (c.heat_cut_pct) notes.push("it's warm");
  if (c.us_aqi != null && c.us_aqi > 100) notes.push("the air is hazy");
  if (c.rain_chance_pct != null && c.rain_chance_pct >= 60) notes.push("rain is likely during your run");
  else if (c.rain_chance_pct != null && c.rain_chance_pct >= 30) notes.push("there's a chance of rain during your run");
  if (c.rain_last_48h_mm >= 5) notes.push("trails may be muddy");
  if (c.minutes_until_sunset != null && c.minutes_until_sunset < 75) notes.push("daylight is running short");
  if (c.wind_mph != null && c.wind_mph >= 20) notes.push("it's windy");
  if (notes.length === 0) return "Good running conditions. Nothing to work around today.";
  const list = notes.length > 1 ? `${notes.slice(0, -1).join(", ")} and ${notes[notes.length - 1]}` : notes[0];
  return `${list.charAt(0).toUpperCase() + list.slice(1)}, so your picks are adjusted for it.`;
}

// Clause for each factor, used to build a one-line headline from a route's top strengths
const HEADLINE_CLAUSES: Record<string, string> = {
  appeal: "it runs through parks, trees or along water",
  novelty: "you haven't run it in a while",
  proximity: "it starts right near home",
  terrain: "the climbing suits your energy today",
  distance: "it lands right on the distance you want",
  scenic: "it has the views you asked for",
  surface_pref: "it's on the surface you wanted",
  surface_relief: "the softer surface spares your sore muscles",
  adventure: "it's somewhere new, like you wanted",
  rating: "you've loved it before",
  taste_surface: "it's on your favorite kind of surface",
  taste_scenic: "it's scenic, and you love scenic runs",
  taste_loop: "it's a loop, your favorite format",
  goal: "it fits your training goal",
  rhythm: "it's gentle enough for a recovery day",
  soreness_history: "you usually bounce back well from runs like this",
  overload: "it keeps your weekly mileage in check",
  mood: "it suits how you're feeling today",
  intent: "it fits the kind of run you wanted",
  shape: "it's the route shape you asked for",
  feel: "it's the right kind of run for how you feel",
  quiet: "it stays on quiet streets and paths",
  turns: "it has few turns, so it's easy to follow",
};

function buildHeadline(breakdown: Record<string, number> | undefined, fallback?: string): string | null {
  const top = Object.entries(breakdown ?? {})
    .filter(([key, pts]) => pts >= 2 && HEADLINE_CLAUSES[key])
    .sort((a, b) => b[1] - a[1])
    .slice(0, 2)
    .map(([key]) => HEADLINE_CLAUSES[key]);
  if (top.length === 0) return fallback ?? null;
  const sentence = top.length === 2 ? `${top[0]}, and ${top[1]}` : top[0];
  return sentence.charAt(0).toUpperCase() + sentence.slice(1) + ".";
}


// "Why this route": the score factors grouped into plain categories, each
// rated out of 5 with the one or two things that mattered most. No points or
// math - the card's label (Great / Good / Worth a look) is the overall answer.
const WHY_GROUPS: { title: string; keys: string[]; full: number }[] = [
  { title: "Distance", full: 25, keys: ["distance", "format"] },
  { title: "Climbing", full: 20, keys: ["terrain", "hills", "feel"] },
  { title: "Soreness", full: 4, keys: ["soreness", "injury", "surface_relief", "soreness_history"] },
  { title: "Energy & sleep", full: 4, keys: ["energy", "footing", "rhythm", "overload"] },
  { title: "Surface", full: 15, keys: ["surface_pref", "taste_surface"] },
  { title: "Scenery", full: 8, keys: ["appeal", "scenic", "taste_scenic"] },
  { title: "Roads & turns", full: 6, keys: ["traffic", "quiet", "freeway", "downtown", "turns", "stops", "crossing", "layout"] },
  { title: "Location", full: 12, keys: ["proximity", "approach"] },
  { title: "Something new", full: 8, keys: ["novelty", "adventure", "variety", "seen"] },
  { title: "Your ratings", full: 8, keys: ["rating", "taste_loop"] },
  { title: "Run type & mood", full: 6, keys: ["intent", "goal", "mood", "shape"] },
  { title: "Weather", full: 6, keys: ["heat", "shade", "air", "wind", "mud", "wet", "daylight"] },
];

// [when it helped, when it hurt]
const WHY_PHRASES: Record<string, [string, string]> = {
  distance: ["Right around the distance you wanted", "Off from the distance you wanted"],
  format: ["Simple to follow", "Takes laps or doubling back to reach your distance"],
  intent: ["Fits the kind of run you wanted", "Not quite the kind of run you wanted"],
  goal: ["Fits your training goal", "Doesn't help your training goal much"],
  surface_pref: ["On the surface you picked", "Not the surface you picked"],
  scenic: ["Has the views you asked for", "Not very scenic"],
  adventure: ["Somewhere new, like you asked", "You've run it recently"],
  hills: ["The amount of climbing you asked for", "Not the amount of climbing you asked for"],
  terrain: ["The climbing suits your energy today", "The climbing doesn't suit how you feel today"],
  feel: ["The right kind of run for how you feel", "Not the kind of run you need today"],
  soreness: ["Easy on your sore legs", "Harder on your sore legs"],
  injury: ["Easy on your injury", "Puts strain on your injury"],
  surface_relief: ["Softer ground for your sore legs", "Firmer ground for your sore legs"],
  soreness_history: ["You usually recover well from runs like this", "You've been sorer after runs like this"],
  energy: ["Manageable for your energy", "Tough for a low-energy day"],
  footing: ["Even footing", "Uneven ground after a short night"],
  rhythm: ["Easy enough for a recovery day", "Hilly or long for a recovery day"],
  overload: ["Keeps your week in check", "Long for a week you've already run a lot"],
  mood: ["Suits your mood", "Doesn't suit your mood"],
  shape: ["The route shape you picked", "Not the route shape you picked"],
  proximity: ["Starts close to you", "Starts a way from you"],
  approach: ["Short run to the start", "Most of the run is getting to the route"],
  appeal: ["Parks, trees or water along the way", "Mostly plain streets"],
  traffic: ["Away from busy roads", "Runs along busy roads"],
  quiet: ["Quiet streets and paths", "Some busy roads"],
  freeway: ["No freeway crossings", "Crosses a freeway"],
  downtown: ["Stays out of downtown", "Goes through downtown"],
  turns: ["Few turns, easy to follow", "Lots of turns to keep track of"],
  layout: ["A clean, open shape", "An awkward shape: doubles back or has side dashes"],
  stops: ["Hardly any lights or street crossings", "Lots of traffic lights or street crossings"],
  crossing: ["Busy roads are crossed at a crosswalk or light", "Crosses a busy road with no crosswalk or light"],
  novelty: ["Somewhere you haven't run lately", "You ran it recently"],
  rating: ["You've rated it well before", "You've rated it low before"],
  taste_surface: ["The kind of surface you like", "A surface you tend to rate low"],
  taste_scenic: ["The kind of scenery you like", "Not your kind of scenery"],
  taste_loop: ["A loop, which you like", "Not a loop"],
  variety: ["Different from the other picks", "Similar to another pick"],
  seen: ["New to your picks this week", "Already suggested to you this week"],
  heat: ["Comfortable temperature", "It'll be hot"],
  shade: ["Shady: out of the heat and sun", "Little shade"],
  air: ["Clean air", "Poor air quality"],
  wind: ["Calm", "Windy on exposed stretches"],
  mud: ["Dry trails", "Trails may be muddy"],
  wet: ["Dry roads", "The steep downhill may be slick"],
  daylight: ["Plenty of daylight", "You might finish after dark"],
};

// small line icons for each "Why this route" category (24x24, drawn with currentColor)
const WHY_ICONS: Record<string, string[]> = {
  "Distance": ["M8 19h7a3.5 3.5 0 0 0 0-7H9a3.5 3.5 0 0 1 0-7h7", "M6 21a2 2 0 1 0 0-4 2 2 0 0 0 0 4z", "M18 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4z"],
  "Climbing": ["M3 20l6-10 4 6 3-4 5 8z"],
  "Soreness": ["M3 12h4l2.5-5 4 10 2.5-5H21"],
  "Energy & sleep": ["M13 2L4 14h7l-1 8 9-12h-7z"],
  "Surface": ["M12 3l9 5-9 5-9-5 9-5z", "M3 13l9 5 9-5"],
  "Scenery": ["M12 3l6 8h-3.5l4.5 6H5l4.5-6H6z", "M12 17v4"],
  "Roads & turns": ["M6 21V9a4 4 0 0 1 4-4h8", "M15 2l3 3-3 3", "M14 21v-6"],
  "Location": ["M12 21s-7-6.5-7-12a7 7 0 0 1 14 0c0 5.5-7 12-7 12z", "M12 11.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z"],
  "Something new": ["M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5L18 18M6 18l2.5-2.5M15.5 8.5L18 6"],
  "Your ratings": ["M12 3l2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3l-5.5 2.9 1-6.2L3 9.6l6.2-.9z"],
  "Run type & mood": ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z", "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M12 12.5a.5.5 0 1 0 0-1 .5.5 0 0 0 0 1z"],
  "Weather": ["M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"],
};

function WhyIcon({ title }: { title: string }) {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
         strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {(WHY_ICONS[title] ?? []).map((d, n) => <path key={n} d={d} />)}
    </svg>
  );
}

const WHY_WORDS = ["", "Works against it", "A bit against it", "Okay", "Good", "Great"];

// One measurable fact per category, so two routes' breakdowns read differently
// even when their ratings match ("3.2 mi of 3", "410 ft up", "0.4 mi away").
function whyFact(title: string, rec: Recommendation): string | null {
  const mi = kmToMiles(rec.effective_distance_km ?? rec.distance_km);
  const ft = metersToFeet(rec.elevation_gain_m ?? 0);
  const pct = (x?: number | null) => (x == null ? null : Math.round(x * 100));
  const surface = rec.surface_type && rec.surface_type !== "unknown" ? SURFACE_LABELS[rec.surface_type] ?? rec.surface_type : null;
  switch (title) {
    case "Distance":
      return rec.target_km ? `${mi.toFixed(1)} of ${kmToMiles(rec.target_km).toFixed(1)} mi` : `${mi.toFixed(1)} mi`;
    case "Climbing":
      return `${Math.round(ft)} ft up · ${mi > 0 ? Math.round(ft / mi) : 0} ft/mi`;
    case "Soreness":
      return surface ? `${surface} surface` : null;
    case "Energy & sleep":
      return `${(rec.difficulty_label ?? rec.difficulty).replace(/^./, (c) => c.toUpperCase())} effort`;
    case "Surface":
      return surface;
    case "Scenery":
      return pct(rec.scenic_pct) != null ? `${pct(rec.scenic_pct)}% parks, trees or water` : null;
    case "Roads & turns": {
      const bits = [pct(rec.busy_pct) != null ? `${pct(rec.busy_pct)}% busy roads` : null,
                    rec.turns_per_km != null ? `${(rec.turns_per_km * 1.609).toFixed(1)} turns/mi` : null,
                    rec.stops_per_km != null ? `${(rec.stops_per_km * 1.609).toFixed(1)} lights/mi` : null,
                    rec.freeway_crossings ? `${rec.freeway_crossings} freeway crossing${rec.freeway_crossings === 1 ? "" : "s"}` : null,
                    rec.unsafe_crossings ? `${rec.unsafe_crossings} crossing${rec.unsafe_crossings === 1 ? "" : "s"} with no crosswalk` : null]
        .filter(Boolean);
      return bits.length ? bits.join(" · ") : null;
    }
    case "Location":
      if (rec.approach_km && rec.approach_km > 0) return `${kmToMiles(rec.approach_km).toFixed(1)} mi run to the start`;
      if (rec.drive_minutes != null) {
        return `About ${rec.drive_minutes} min drive` + (rec.travel_km != null ? ` · ${kmToMiles(rec.travel_km).toFixed(1)} mi away` : "");
      }
      return rec.travel_km != null ? `${kmToMiles(rec.travel_km).toFixed(1)} mi away` : null;
    case "Something new":
      return rec.days_since_run == null ? "Never run" : rec.days_since_run === 0 ? "Ran it today"
        : `Last run ${rec.days_since_run} day${rec.days_since_run === 1 ? "" : "s"} ago`;
    case "Your ratings":
      return rec.your_rating != null ? `You rated it ${rec.your_rating.toFixed(1)}★` : null;
    case "Run type & mood":
      // what they picked ("Workout · Feeling pumped"), then how long it'll take
      return [...(rec.run_type?.labels ?? []), rec.estimated_minutes ? `About ${rec.estimated_minutes} min` : null]
        .filter(Boolean).join(" · ") || null;
    case "Weather": {
      const bits = [rec.feels_like_f != null ? `Feels ${Math.round(rec.feels_like_f)}°F` : null,
                    pct(rec.shade_pct) != null ? `${pct(rec.shade_pct)}% shade` : null].filter(Boolean);
      return bits.length ? bits.join(" · ") : null;
    }
  }
  return null;
}

function whyGroups(breakdown: Record<string, number> | undefined) {
  const b = breakdown ?? {};
  return WHY_GROUPS.map((g) => {
    const items = g.keys.filter((k) => b[k] !== undefined && Math.abs(b[k]) >= 1).map((k) => [k, b[k]] as [string, number]);
    if (items.length === 0) return null;
    const sum = items.reduce((t, [, v]) => t + v, 0);
    const ratio = sum / g.full;
    const dots = sum <= -8 ? 1 : sum < 0 ? 2 : ratio < 0.25 ? 3 : ratio < 0.6 ? 4 : 5;
    // what mattered most, bad news first when the group came out negative
    const ordered = [...items].sort((x, y) => Math.abs(y[1]) - Math.abs(x[1]));
    const shown = ordered.slice(0, 2)
      .filter(([, v], n) => n === 0 || Math.abs(v) >= 3);     // a second reason only if it mattered
    const phrase = ([k, v]: [string, number]) => (WHY_PHRASES[k] ?? [k, k])[v >= 0 ? 0 : 1];
    let line = shown.map(phrase).join(". ");
    // one helps and one hurts: one sentence with "though", not two that read as a contradiction
    if (shown.length === 2 && (shown[0][1] >= 0) !== (shown[1][1] >= 0)) {
      const keys = new Set(shown.map(([k]) => k));
      const hillsUp = (b.hills ?? 0) >= 0;
      if (g.title === "Climbing" && keys.has("hills")) {
        line = hillsUp
          ? "The amount of climbing you asked for, though it's a lot for how you feel today"
          : "Suits how you feel today, though it's not the amount of climbing you asked for";
      } else {
        const second = phrase(shown[1]);
        line = `${phrase(shown[0])}, though ${second.charAt(0).toLowerCase()}${second.slice(1)}`;
      }
    }
    // never run, but already shown this week: one sentence, not two that read as a contradiction
    if (g.title === "Something new" && (b.seen ?? 0) < 0 && ((b.novelty ?? 0) > 0 || (b.adventure ?? 0) > 0))
      line = "You haven't run it, but it was already suggested to you this week";
    return { title: g.title, dots, line: line + "." };
  }).filter((g): g is { title: string; dots: number; line: string } => g !== null);
}

const SURFACE_LABELS: Record<string, string> = {
  pavement: "Road",
  trail: "Trail",
  track: "Track",
  mixed: "Mixed",
};

function kmToMiles(km: number): number {
  return km * 0.621371;
}

function metersToFeet(m: number): number {
  return m * 3.28084;
}

function planInput(rec: Recommendation): PlanInput {
  return {
    format: rec.run_format, repeatCount: rec.repeat_count, routeKm: rec.distance_km,
    stemKm: rec.stem_km, approachKm: rec.approach_km, turnaroundKm: rec.turnaround_km,
  };
}

// Card actions, grouped by purpose: run it / log it / save it, then take it with you
function RecActions({ rec, saved, onSave, onLog }: {
  rec: Recommendation;
  saved: boolean;
  onSave: () => void;
  onLog: () => void;
}) {
  const [more, setMore] = useState(false);
  const { busy, handleFollow, handleGpx } = useRouteActions({
    routeId: rec.route_id,
    recommendationId: rec.recommendation_id,
    name: rec.route_name,
    loadPath: () => rec.path,
    format: rec.run_format,
    repeatCount: rec.repeat_count,
    surface: rec.surface_type,
    approachPath: rec.approach_path,
    // "close to home" = run there from where you are; 15/30/45 min = drive to the trailhead
    runFromHere: (rec.approach_km ?? 0) > 0,
    plan: planInput(rec),
    totalKm: rec.effective_distance_km ?? rec.distance_km,
    park: rec.park ?? null,
    startLabel: rec.start_label ?? null,
  });
  const hasPath = rec.path.length > 1;
  return (
    <div className="rec-actions-v3">
      {hasPath && (
        <button className="rec-btn primary" onClick={handleFollow} disabled={busy !== null}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
            <path d="M8 5.5v13a1 1 0 001.5.86l10.5-6.5a1 1 0 000-1.72L9.5 4.64A1 1 0 008 5.5z" />
          </svg>
          {busy === "follow" ? "Loading..." : "Start route"}
        </button>
      )}
      {rec.route_id && (
        <button className={`rec-icon-btn ${saved ? "saved" : ""}`} aria-pressed={saved} onClick={onSave}
                title={saved ? "Saved" : "Save route"} aria-label={saved ? "Saved" : "Save route"}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill={saved ? "currentColor" : "none"} stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 20s-7-4.4-7-10a4 4 0 017-2.6A4 4 0 0119 10c0 5.6-7 10-7 10z" />
          </svg>
        </button>
      )}
      <div className="rec-more">
        <button className="rec-icon-btn" aria-expanded={more} aria-label="More options" title="More"
                onClick={() => setMore(!more)}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
            <circle cx="5" cy="12" r="1.9" /><circle cx="12" cy="12" r="1.9" /><circle cx="19" cy="12" r="1.9" />
          </svg>
        </button>
        {more && (
          <div className="rec-more-menu" role="menu" onMouseLeave={() => setMore(false)}>
            <button role="menuitem" onClick={() => { setMore(false); onLog(); }}>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              Log this run
            </button>
            {hasPath && (
              <button role="menuitem" onClick={() => { setMore(false); handleGpx(); }} disabled={busy !== null}>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 20h14" /></svg>
                {busy === "gpx" ? "Preparing GPX…" : "Download GPX (watch / app)"}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}


function RecommendationsPage() {
  const navigate = useNavigate();
  const userId = localStorage.getItem("user_id");
  const [recommendations, setRecommendations] = useState<Recommendation[]>([]);

  // One climb number for the whole run. When they run from home, the streets to the start
  // and back are part of it: if the server couldn't add their heights (it's rate-limited by
  // the elevation service), fetch them here, then the card's Climb, "Why this route" and the
  // chart all use the same whole-run profile.
  async function addStreetsToProfiles(recs: Recommendation[]) {
    const done = await Promise.all(recs.map(async (rec0) => {
      let rec = rec0;
      const runsThere = (rec.approach_km ?? 0) > 0 && !!rec.home && rec.path.length > 1;
      // the server couldn't route the way there (straight line): get the real streets
      let streetsFixed = false;
      if (runsThere && isStraight(rec.approach_path)) {
        const streets = await footRoute(rec.home!, rec.path[0]);
        if (streets) {
          rec = { ...rec, approach_path: streets };
          streetsFixed = true;
        }
      }
      let p = rec.elevation_profile;
      if (!p) return rec;
      if (streetsFixed && p.route && p.route[0] > 0.05) {
        // the chart already had the straight line in it: keep just the route part
        const [r0, r1] = p.route;
        const keep = p.mi.map((m, i) => [m, p!.ft[i]] as const).filter(([m]) => m >= r0 - 1e-6 && m <= r1 + 1e-6);
        p = { mi: keep.map(([m]) => m - r0), ft: keep.map(([, f]) => f), route: [0, r1 - r0] };
      }
      const hasStreets = !!p.route && p.route[0] > 0.05;
      let full = p;
      if (runsThere && (rec.approach_path?.length ?? 0) > 1 && !hasStreets) {
        const w = await wayHeights([rec.home!, ...(rec.approach_path ?? []), rec.path[0]]);
        if (!w) return rec;                       // couldn't get them: keep the route-only numbers
        full = withWay(p, w);
      } else if (!runsThere || !hasStreets) {
        return rec;                               // drive-to run: the route is the whole run
      }
      // distance, time, climb and difficulty all for the same whole run
      const km = full.mi[full.mi.length - 1] / 0.621371;
      const climbM = climbFt(full) / 3.28084;
      const level = classifyDifficulty(km, climbM);
      const prevKm = rec.effective_distance_km ?? rec.distance_km;
      return {
        ...rec, elevation_profile: full, elevation_gain_m: climbM, effective_distance_km: km,
        estimated_minutes: rec.estimated_minutes && prevKm ? Math.round(rec.estimated_minutes * km / prevKm) : rec.estimated_minutes,
        difficulty: level,
        difficulty_label: level === "hard" && climbM / km < 20 ? "Long, gentle" : level,
      };
    }));
    setRecommendations((cur) => cur.map((r) => done.find((d) => d.recommendation_id === r.recommendation_id) ?? r));
  }
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [openReasoning, setOpenReasoning] = useState<Record<number, boolean>>({});
  const [favoriteIds, setFavoriteIds] = useState<Set<string>>(new Set());
  const [conditions, setConditions] = useState<Conditions | null>(null);
  const [groupToday, setGroupToday] = useState<GroupMatch | null>(null);
  const [prefs, setPrefs] = useState<TodayPrefs | null>(null);
  const [seen, setSeen] = useState<string[]>([]);        // routes shown so far, for "3 different routes"
  const [adjustMsg, setAdjustMsg] = useState<string | null>(null);

  // load saved routes so the Save buttons show the right state
  useEffect(() => {
    if (!userId) return;
    fetch(`${API_URL}/favorites/${userId}`)
      .then((res) => (res.ok ? res.json() : []))
      .then((favs: { route_id: string }[]) => setFavoriteIds(new Set(favs.map((f) => f.route_id))))
      .catch(() => {});
  }, [userId]);

  // fetch straight away, since you usually land here right after checking in
  useEffect(() => {
    fetchRecommendations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function toggleFavorite(routeId: string) {
    const isSaved = favoriteIds.has(routeId);
    const res = isSaved
      ? await fetch(`${API_URL}/favorites/${userId}/${routeId}`, { method: "DELETE" })
      : await fetch(API_URL + "/favorites", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ user_id: userId, route_id: routeId }),
        });
    if (!res.ok) return;
    setFavoriteIds((prev) => {
      const next = new Set(prev);
      if (isSaved) next.delete(routeId);
      else next.add(routeId);
      return next;
    });
  }

  function toggleReasoning(i: number) {
    setOpenReasoning((prev) => ({ ...prev, [i]: !prev[i] }));
  }

  async function adjust(change: Adjust, label: string) {
    if (!userId) return;
    setLoading(true);
    try {
      const res = await fetch(`${API_URL}/checkins/${userId}/adjust`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(change),
      });
      if (!res.ok) throw new Error("Couldn't update your check-in. Try again.");
      setPrefs(await res.json());
      setSeen([]);                       // new preferences: start over from the best matches
      setAdjustMsg(`Updated: ${label.toLowerCase()}. Here are new picks.`);
      await fetchRecommendations([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong");
      setLoading(false);
    }
  }

  async function showDifferent() {
    const ids = [...seen, ...recommendations.map((r) => r.route_id).filter((x): x is string => !!x)];
    const unique = [...new Set(ids)];
    setSeen(unique);
    setAdjustMsg("Here are 3 routes you haven't seen today.");
    await fetchRecommendations(unique);
  }

  // Today's weather where the run starts. If the server couldn't reach the weather service it
  // sends back the two Open-Meteo requests; the browser makes them (its own connection isn't
  // rate-limited like the shared server's) and posts the answers back, which the server keeps.
  async function loadWeather(where: string): Promise<Conditions | null> {
    const res = await fetch(`${API_URL}/conditions/${userId}${where}`);
    let c = res.ok ? await res.json() : null;
    if (c?.unavailable) {
      const [forecast, air] = await Promise.all([
        fetch(c.forecast_url).then((r) => (r.ok ? r.json() : null)),
        fetch(c.air_url).then((r) => (r.ok ? r.json() : null)).catch(() => null),
      ]);
      if (!forecast) return null;
      const back = await fetch(`${API_URL}/conditions/${userId}${where}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ forecast, air }),
      });
      c = back.ok ? await back.json() : null;
    }
    return c && !c.unavailable ? c : null;
  }

  async function fetchRecommendations(exclude: string[] = [], precise = false) {
    if (!userId) {
      setError("No user found. Please log in again.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      // plan from where they are right now; if location isn't allowed, the server uses home
      const here = await currentPosition(precise);
      const params = new URLSearchParams();
      if (here) { params.set("lat", here[0].toFixed(5)); params.set("lon", here[1].toFixed(5)); }
      if (exclude.length) params.set("exclude", exclude.join(","));
      const where = params.toString() ? `?${params}` : "";
      // weather first, so the picks can use it (the server can't always reach the weather
      // service; then this page fetches it and hands it over). Never waits more than ~6 s.
      const here2 = here ? `?lat=${here[0].toFixed(5)}&lon=${here[1].toFixed(5)}` : "";
      const weather = await Promise.race([
        loadWeather(here2).catch(() => null),
        new Promise<null>((r) => setTimeout(() => r(null), 6000)),
      ]);
      if (weather) setConditions(weather);
      const response = await fetch(`${API_URL}/recommendations/${userId}${where}`);
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        if (response.status === 404 && body?.detail === "No checkin for today") {
          throw new Error("checkin");
        }
        throw new Error(body?.detail ?? `Server responded with ${response.status}`);
      }
      const data = await response.json();
      setRecommendations(data);
      addStreetsToProfiles(data);
      fetch(`${API_URL}/checkins/${userId}/today`)
        .then((res) => (res.ok ? res.json() : null))
        .then(setPrefs)
        .catch(() => setPrefs(null));
      fetch(`${API_URL}/groups/${userId}`)
        .then((res) => (res.ok ? res.json() : null))
        .then((g) => setGroupToday(g?.today ?? null))
        .catch(() => setGroupToday(null));
      setOpenReasoning({});
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong");
    } finally {
      setLoading(false);
    }
  }

  const today = new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  const count = recommendations.length;

  return (
    <div className="app recs-page">
      <header className="recs-intro">
        <div>
          <span className="ci-eyebrow">Today's routes · {today}</span>
          <h1>{count > 0 ? "Picked for how you feel." : "Your routes for today."}</h1>
          <p>
            {count > 0 && recommendations[0]?.origin_source === "chosen"
              ? <>Planning from <b>{recommendations[0].origin_label ?? "your chosen start"}</b> · <Link to="/checkin">Change</Link></>
              : "Best match first. Tap “Why this route” on any card to see the reasoning."}
          </p>
          {/* say where the picks start from when it isn't where they are */}
          {count > 0 && recommendations[0]?.origin_source === "home" && (
            <p className={`recs-origin ${recommendations[0].origin_vague ? "vague" : ""}`}>
              {recommendations[0].origin_vague
                ? <>Starting from the middle of <b>{recommendations[0].origin_label ?? "your neighborhood"}</b>, since your browser didn't share your location. </>
                : <>Starting from <b>home</b>, since your browser didn't share your location. </>}
              <button type="button" className="recs-origin-btn" disabled={loading}
                      onClick={() => { setSeen([]); fetchRecommendations([], true); }}>Use my location</button>
              <span aria-hidden="true"> · </span>
              <Link to="/checkin">Pick a start point</Link>
            </p>
          )}
        </div>
        <button className="recs-refresh" onClick={() => { setSeen([]); setAdjustMsg(null); fetchRecommendations(); }} disabled={loading}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className={loading ? "spin" : ""}>
            <path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7" />
          </svg>
          <span className="recs-refresh-text">{loading ? "Scoring..." : "Refresh"}</span>
        </button>
      </header>

      {loading && count === 0 && (
        <div className="recs-loading">
          <span className="recs-loading-trail" />
          <p>Reading your check-in and scoring routes...</p>
        </div>
      )}

      {error === "checkin" && (
        <div className="recs-empty">
          <h2>Check in first</h2>
          <p>Pathos picks routes based on how you feel today, so start with a quick check-in.</p>
          <button className="logged-primary" onClick={() => navigate("/checkin")}>Start today's check-in</button>
        </div>
      )}
      {error && error !== "checkin" && <p className="error">Error: {error}</p>}

      {/* today: the weather and the adjust bar, together in one panel */}
      <div className={`recs-today ${conditions && count > 0 ? "with-weather" : ""}`}>
      {conditions && count > 0 && (() => {
        const rt = conditions.run_time.replace("tomorrow_", "");
        const base = ({ now: "Right now", morning: "morning", midday: "midday", afternoon: "afternoon", evening: "evening" } as Record<string, string>)[rt] ?? "today";
        const at = conditions.run_at ? (() => {
          const [h, m] = conditions.run_at.split(":").map(Number);
          return `${h % 12 === 0 ? 12 : h % 12}${m ? `:${String(m).padStart(2, "0")}` : ""} ${h < 12 ? "am" : "pm"}`;
        })() : "";
        const when = conditions.run_time === "now"
          ? "Right now"
          : at
            ? `${conditions.is_tomorrow ? "Tomorrow" : "Today"} at ${at}`
            : conditions.is_tomorrow
              ? `Tomorrow ${base}`
              : `This ${base}`;
        const nowFeels = conditions.now_feels_like_f ?? conditions.now_temp_f;
        const until = conditions.run_ends ? formatClockTime(conditions.run_ends).replace(":00 ", " ") : "";
        return (
          <section className="conditions">
            <div className="conditions-head">
              <span className="conditions-when">
                {when}{until && ` – ${until}`} {recommendations[0]?.origin_source === "chosen" ? "near your start" : "near home"}
                {/* "right now" only when it's noticeably different from the run's time */}
                {conditions.run_time !== "now" && nowFeels != null
                  && Math.abs(nowFeels - (conditions.feels_like_f ?? conditions.temp_f ?? nowFeels)) >= 3 && (
                  <span className="conditions-now"> · {Math.round(nowFeels)}°F right now</span>
                )}
              </span>
              <p>{conditionsVerdict(conditions)}</p>
            </div>
            <div className="cond-stats">
              {condStats(conditions).map((st) => (
                <div className={`cond-stat ${st.tone === TONE ? "" : "alert"}`} key={st.label}
                     style={{ "--tone": st.tone } as React.CSSProperties}>
                  <span className="cond-stat-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2"
                         strokeLinecap="round" strokeLinejoin="round">
                      {COND_ICONS[st.icon].map((d, n) => <path key={n} d={d} />)}
                    </svg>
                  </span>
                  <span className="cond-stat-text">
                    <span className="cond-stat-num">{st.value}{st.unit && <small>{st.unit}</small>}</span>
                    <span className="cond-stat-label">{st.label}</span>
                  </span>
                </div>
              ))}
            </div>
            {(conditions.heat_cut_pct || conditions.cooler_option || sunscreenNote(conditions)) && (
              <ul className="cond-notes">
                {(() => {
                  const sun = sunscreenNote(conditions);
                  return sun && (
                    <li className={sun.tone}>
                      <span className="cond-note-icon" aria-hidden="true">
                        {sun.tone === "good" ? (
                          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
                        ) : (
                          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>
                        )}
                      </span>
                      <span className="cond-note-text">
                        <b>{sun.title}</b>
                        <small>{sun.detail}</small>
                      </span>
                    </li>
                  );
                })()}
                {conditions.heat_cut_pct ? (
                  <li className="warm">
                    <span className="cond-note-icon" aria-hidden="true">
                      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 14.8V4a2 2 0 0 0-4 0v10.8a4 4 0 1 0 4 0z" /></svg>
                    </span>
                    <span>Picks run about <b>{conditions.heat_cut_pct}% shorter</b> than usual, and shady routes get a boost.</span>
                  </li>
                ) : null}
                {conditions.cooler_option && (
                  <li>
                    <span className="cond-note-icon" aria-hidden="true">
                      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></svg>
                    </span>
                    <span>
                      <b>{conditions.cooler_option.cooler_by_f}°F cooler {conditions.cooler_option.label}</b>
                      {conditions.cooler_option.clock && ` around ${conditions.cooler_option.clock}`}, feeling like {conditions.cooler_option.feels_like_f}°F.
                    </span>
                    <Link to="/checkin" className="cond-note-action">Change run time</Link>
                  </li>
                )}
              </ul>
            )}
            <span className="cond-credit">
              <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Weather: Open-Meteo</a>
              {" · "}
              <a href="https://registry.opendata.aws/dataforgood-fb-forestsv2" target="_blank" rel="noreferrer">Tree canopy: Meta &amp; WRI (CC BY 4.0)</a>
            </span>
          </section>
        );
      })()}

      {count > 0 && (
        <AdjustBar
          prefs={prefs}
          busy={loading}
          currentMiles={(() => {
            const t = recommendations.find((r) => r.target_km)?.target_km;
            return t ? Math.round(t * 0.621371 * 2) / 2 : null;
          })()}
          onAdjust={adjust}
          onDifferent={showDifferent}
        />
      )}
      </div>
      {adjustMsg && count > 0 && !loading && <p className="adj-msg">{adjustMsg}</p>}

      <div className="recs-list">
        {recommendations.map((rec, i) => {
          const miles = kmToMiles(rec.effective_distance_km ?? rec.distance_km);
          const surface = rec.surface_type && rec.surface_type !== "unknown" ? SURFACE_LABELS[rec.surface_type] ?? rec.surface_type : null;
          const saved = rec.route_id ? favoriteIds.has(rec.route_id) : false;
          const headline = rec.notice ? `${rec.notice}.` : buildHeadline(rec.score_breakdown, rec.reasons[0]);
          return (
            <article key={i} className={`rec-card ${i === 0 ? "top" : ""}`}>
              <div className="rec-map-wrap" style={{ aspectRatio: `1 / ${mapAspect(fullLine(rec))}` }}>
                {rec.path.length > 1 && (
                  <MapContainer
 center={rec.path[Math.floor(rec.path.length / 2)]}
                    zoom={15}
                    zoomSnap={0.25}
                    scrollWheelZoom={false}
                    zoomControl={false}
                    
                    className="rec-map"
                  >
                    <MapResizer path={fullLine(rec)} />
                    <TileLayer
                      url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
                      attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
                    />
                    {/* one continuous line: from you (or home) along the streets to the start, then the route */}
                    <Polyline positions={fullLine(rec)} pathOptions={{ color: "#FFFFFF", weight: 9, opacity: 0.9 }} />
                    <Polyline positions={fullLine(rec)} pathOptions={{ color: "#2563EB", weight: 4.5, opacity: 1 }} />
                    {/* which way to go, from you (or home) along the streets and round the route */}
                    <RouteArrows path={fullLine(rec)} color="#1D4ED8"
                                 count={Math.min(7, Math.max(3, Math.round(kmToMiles(rec.effective_distance_km ?? rec.distance_km) / 0.8)))} />
                    <CircleMarker
                      center={fullLine(rec)[0]}
                      radius={7}
                      pathOptions={{ color: "#FFFFFF", weight: 3, fillColor: "#1D4ED8", fillOpacity: 1 }}
                    />
                  </MapContainer>
                )}
                <span className="rec-rank">{String(i + 1).padStart(2, "0")}</span>
                {i === 0 && <span className="rec-best">Best match today</span>}
              </div>

              <div className="rec-body">
                <div className="rec-title-row">
                  <h2>{rec.route_name}</h2>
                  {rec.needs_drive && <span className="rec-drive-pill">Needs a drive</span>}
                  <span className={`rec-match-pill ${matchLabel(rec.score, rec.perfect_points).tone}`}
                        title={`${matchPct(rec.score, rec.perfect_points)}% match with your check-in`}>
                    {matchLabel(rec.score, rec.perfect_points).text}
                  </span>
                </div>

                {headline && <p className="rec-why">{headline}</p>}

                <div className="rec-splits">
                  <div>
                    <span className="rec-split-value">{miles.toFixed(1)}<small>mi</small></span>
                    <span className="rec-split-label">
                      {/* say how the distance is made up, so 3 laps of a 3.3 mi loop doesn't read as one 9.8 mi route */}
                      {rec.run_format === "repeat" && (rec.repeat_count ?? 1) > 1
                        ? `${rec.repeat_count} laps`
                        : rec.run_format === "out_and_back"
                          ? "Out & back"
                          : (rec.approach_km ?? 0) > 0
                            ? "From you"
                            : "Distance"}
                    </span>
                  </div>
                  {rec.estimated_minutes != null && (
                    <div>
                      <span className="rec-split-value">{rec.estimated_minutes}<small>min</small></span>
                      <span className="rec-split-label">Est. time</span>
                    </div>
                  )}
                  <div>
                    <span className="rec-split-value">{metersToFeet(rec.elevation_gain_m).toFixed(0)}<small>ft</small></span>
                    <span className="rec-split-label">Climb</span>
                  </div>
                  <div>
                    <span className={`rec-difficulty ${rec.difficulty_label === "Long, gentle" ? "moderate long" : rec.difficulty}`}>
                      <span className="rec-difficulty-bars" aria-hidden="true">
                        <i /><i /><i />
                      </span>
                      {rec.difficulty_label ?? rec.difficulty}
                    </span>
                    <span className="rec-split-label">{surface ?? "Effort"}</span>
                  </div>
                </div>

                {/* the practical bits, one tidy panel of rows: where to start, heads-ups, the climbs */}
                {(rec.start_label || rec.join_at || rec.elevation_profile
                  || (rec.score_breakdown?.mud ?? 0) <= -1 || (rec.score_breakdown?.wet ?? 0) <= -1) && (
                <div className="rec-panel">
                  {rec.start_label && (
                    <div className={`rec-row ${rec.park ? "" : "muted"}`}>
                      <span className="rec-row-icon park" aria-hidden="true">P</span>
                      <span className="rec-row-text">
                        {rec.park
                          ? <><b>Park at {rec.start_label.replace(/^Parking: /, "")}</b><small>The route starts there</small></>
                          : <><b>Street parking</b><small>Near the start of the route</small></>}
                      </span>
                    </div>
                  )}
                  {!rec.start_label && rec.join_at && (
                    <div className="rec-row">
                      <span className="rec-row-icon" aria-hidden="true">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6"
                             strokeLinecap="round" strokeLinejoin="round"><path d="M5 12h14M13 6l6 6-6 6" /></svg>
                      </span>
                      <span className="rec-row-text">
                        <b>Join at {rec.join_at}</b><small>Run there from where you are</small>
                      </span>
                    </div>
                  )}
                  {/* how to run it (out → loop ×2 → back) lives on the Start route page, not the card */}
                  {((rec.score_breakdown?.mud ?? 0) <= -1 || (rec.score_breakdown?.wet ?? 0) <= -1) && (
                    <div className="rec-row warn">
                      <span className="rec-row-icon" aria-hidden="true">
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"
                             strokeLinecap="round" strokeLinejoin="round"><path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z" /></svg>
                      </span>
                      <span className="rec-row-text">
                        {(rec.score_breakdown?.mud ?? 0) <= -1 ? (
                          <><b>Recent rain</b><small>{rec.surface_type === "trail" ? "The trail" : "The dirt sections"} may be wet or muddy. Watch your footing on the downhills.</small></>
                        ) : (
                          <><b>Recent rain</b><small>The steep downhill may be slick. Shorten your stride going down.</small></>
                        )}
                      </span>
                    </div>
                  )}
                  {rec.elevation_profile && <ElevationProfile profile={rec.elevation_profile} />}
                </div>
                )}

                <RecActions
                  rec={rec}
                  saved={saved}
                  onSave={() => rec.route_id && toggleFavorite(rec.route_id)}
                  onLog={() => navigate("/log-run", { state: { routeId: rec.route_id, routeName: rec.route_name, recommendationId: rec.recommendation_id } })}
                />

                <button
                  className={`rec-why-row ${openReasoning[i] ? "open" : ""}`}
                  aria-expanded={!!openReasoning[i]}
                  onClick={() => toggleReasoning(i)}
                >
                  <span>Why this route</span>
                  <span className="rec-why-hint">{openReasoning[i] ? "Hide" : "See what went into the pick"}</span>
                  <span className={`chevron ${openReasoning[i] ? "open" : ""}`}>▾</span>
                </button>

                {openReasoning[i] && (() => {
                  // "Run type & mood" goes on the side its own sentence is on: a route that's
                  // "not ideal for a workout" belongs under Worth knowing, not Working for it
                  const groups = whyGroups(rec.score_breakdown).map((g) =>
                    g.title === "Run type & mood" && rec.run_type?.fits != null
                      ? { ...g, dots: rec.run_type.fits ? Math.max(g.dots, 3) : Math.min(g.dots, 2) }
                      // Distance: a run that misses their distance belongs under Worth knowing,
                      // with the real gap, not "Right around the distance you wanted"
                      : g.title === "Distance" && rec.distance_fit
                        ? { ...g, dots: rec.distance_fit === "match" ? Math.max(g.dots, 3) : Math.min(g.dots, 2),
                            line: [rec.distance_note ?? "",
                                   // keep any other point ("Takes laps or doubling back..."), drop the generic one
                                   ...g.line.replace(/\.$/, "").split(". ").filter((x) => x && !/^(Right around|Off from) the distance/.test(x))]
                              .filter(Boolean).join(". ") + "." }
                        : g)
                    // run from where they are: no "Location" row (getting there is just part of the run)
                    .filter((g) => !(g.title === "Location" && (rec.approach_km ?? 0) > 0));
                  const good = groups.filter((g) => g.dots >= 3).sort((x, y) => y.dots - x.dots);
                  const watch = groups.filter((g) => g.dots <= 2).sort((x, y) => x.dots - y.dots);
                  const item = (g: { title: string; dots: number; line: string }) => (
                    <li className={`why-item ${g.dots <= 2 ? "watch" : "good"}`} key={g.title}>
                      <span className="why-icon"><WhyIcon title={g.title} /></span>
                      <span className="why-text">
                        <span className="why-head">
                          <span className="why-title">
                            {g.title}
                            {/* several facts ("37% busy roads · 4.7 turns/mi") = one small pill each */}
                            {(whyFact(g.title, rec) ?? "").split(" · ").filter(Boolean).map((f) => (
                              <span className="why-fact" key={f}>{f}</span>
                            ))}
                          </span>
                          <span className="why-dots" role="img" aria-label={`${WHY_WORDS[g.dots]} (${g.dots} of 5)`}>
                            {[1, 2, 3, 4, 5].map((n) => <span key={n} className={n <= g.dots ? "on" : ""} />)}
                          </span>
                        </span>
                        <span className="why-line">
                          {g.title === "Run type & mood" && rec.run_type?.note ? rec.run_type.note : g.line}
                        </span>
                      </span>
                    </li>
                  );
                  return (
                    <div className="rec-reasoning why-panel">
                      {good.length > 0 && (
                        <section>
                          <h4 className="why-section">Working for it</h4>
                          <ul className="why-list">{good.map(item)}</ul>
                        </section>
                      )}
                      {watch.length > 0 && (
                        <section>
                          <h4 className="why-section">Worth knowing</h4>
                          <ul className="why-list">{watch.map(item)}</ul>
                        </section>
                      )}
                    </div>
                  );
                })()}
              </div>
            </article>
          );
        })}
      </div>

      {groupToday && count > 0 && (
        <Link to="/groups" className="group-suggest">
          <span className="group-suggest-icon" aria-hidden="true">👟</span>
          <span className="group-suggest-text">
            <span className="group-suggest-label">Rather run with a group?</span>
            <strong>
              {groupToday.club_name} · {formatMeetTime(groupToday.starts_at)} · {sessionTitle(groupToday)}
            </strong>
            <small>{groupToday.reasons[0]}</small>
          </span>
          <span className="group-suggest-fit">
            <b>{Math.round(groupToday.fit)}</b>fit
          </span>
        </Link>
      )}

    </div>
  );
}

export default RecommendationsPage;
