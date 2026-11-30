"""
Weather, air quality and daylight for a runner's location, from Open-Meteo
(free for non-commercial use, no API key).

    forecast:    https://api.open-meteo.com/v1/forecast
    air quality: https://air-quality-api.open-meteo.com/v1/air-quality

Everything here is best-effort: if a request fails or times out, the
functions return None and recommendations carry on without conditions.
"""

import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Optional

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
TIMEOUT_S = 4
CACHE_TTL_S = 30 * 60
STALE_OK_S = 6 * 3600

# when the runner says they're heading out
RUN_TIME_HOURS = {"morning": 7, "midday": 12, "afternoon": 15, "evening": 18}
RUN_TIME_ENDS = {"morning": 11, "midday": 14, "afternoon": 17, "evening": 22}   # same cutoffs the check-in uses

_cache: dict = {}


@dataclass
class Conditions:
    target_time: str                         # local ISO time we looked up, e.g. "2026-10-07T18:00"
    run_time: str                            # "now" | "morning" | "midday" | "afternoon" | "evening"
    run_at: Optional[str] = None             # the exact time they picked, "HH:MM" local
    temp_f: Optional[float] = None
    feels_like_f: Optional[float] = None
    uv_index: Optional[float] = None
    wind_mph: Optional[float] = None
    us_aqi: Optional[float] = None
    rain_last_48h_mm: float = 0.0
    rain_chance_pct: Optional[int] = None    # highest chance of rain while they're out (forecast)
    rain_expected_mm: float = 0.0            # rain forecast to fall while they're out
    run_ends: Optional[str] = None           # local ISO time the run should finish (the forecast covers start..end)
    sunset: Optional[str] = None             # local ISO time
    minutes_until_sunset: Optional[float] = None   # from the start of the run; negative = already dark
    is_tomorrow: bool = False                # the run time has passed today, so this is tomorrow's forecast
    now_temp_f: Optional[float] = None       # right now, for reference
    now_feels_like_f: Optional[float] = None
    heat_cut_pct: Optional[int] = None       # how much shorter Pathos is aiming because of heat
    cooler_option: Optional[dict] = None     # a noticeably cooler time slot, if there is one

    def to_dict(self) -> dict:
        return asdict(self)


def _get_json(url: str, params: dict) -> Optional[dict]:
    full = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    cached = _cache.get(full)
    if cached and time.time() - cached[0] < CACHE_TTL_S:
        return cached[1]
    # the weather service is sometimes slow: try twice, then fall back to the last answer
    # (up to 6 hours old) rather than showing no weather at all
    for timeout in (TIMEOUT_S, TIMEOUT_S * 2):
        try:
            req = urllib.request.Request(full, headers={"User-Agent": "Pathos/1.0 (student running-route project)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
            _cache[full] = (time.time(), data)
            return data
        except Exception as ex:
            # shows in the server logs (e.g. HTTP 429 = Open-Meteo's limit for a shared server address)
            print(f"weather fetch failed ({type(ex).__name__}: {ex})", flush=True)
            continue
    if cached and time.time() - cached[0] < STALE_OK_S:
        return cached[1]
    return None


def _local_now(utc_offset_seconds: int) -> datetime:
    return (datetime.now(timezone.utc) + timedelta(seconds=utc_offset_seconds)).replace(tzinfo=None)


def parse_run_at(run_at: Optional[str]) -> Optional[tuple]:
    """'15:30' -> (15, 30); anything else -> None."""
    try:
        h, m = (int(x) for x in (run_at or "").split(":"))
        return (h, m) if 0 <= h < 24 and 0 <= m < 60 else None
    except ValueError:
        return None


def target_hour(run_time: str, local_now: datetime, run_at: Optional[str] = None) -> datetime:
    """The local time the run will start. 'now' = this hour; 'morning' etc.
    = later today (or tomorrow if that time has already passed);
    'tomorrow_morning' etc. = tomorrow. run_at ("15:30") is the exact time they
    picked within the slot; without it, the slot's usual hour."""
    run_time = run_time or "now"
    tomorrow = run_time.startswith("tomorrow_")
    base = run_time.removeprefix("tomorrow_")
    if base not in RUN_TIME_HOURS:
        return local_now.replace(minute=0, second=0, microsecond=0)
    this_hour = local_now.replace(minute=0, second=0, microsecond=0)
    exact = parse_run_at(run_at)
    if exact:
        t = this_hour.replace(hour=exact[0], minute=exact[1])
        if tomorrow:
            return t + timedelta(days=1)
        if t >= local_now:
            return t
        # that time has passed today: run now if the slot is still open, else tomorrow
        return this_hour if local_now.hour < RUN_TIME_ENDS[base] else t + timedelta(days=1)
    t = this_hour.replace(hour=RUN_TIME_HOURS[base])
    if tomorrow or local_now.hour >= RUN_TIME_ENDS[base]:
        return t + timedelta(days=1)          # tomorrow, or today's window is over
    return max(t, this_hour)                  # still in (or before) today's window


def _value_at(hourly: dict, key: str, iso: str):
    try:
        return hourly[key][hourly["time"].index(iso)]
    except (KeyError, ValueError, IndexError, TypeError):
        return None


DEFAULT_RUN_MIN = 60          # how long we assume they're out when we can't tell


def parse_conditions(forecast: dict, air: Optional[dict], run_time: str,
                     local_now: Optional[datetime] = None, run_at: Optional[str] = None,
                     duration_min: Optional[float] = None) -> Optional[Conditions]:
    """Pure function (no network) so it can be tested with saved responses.
    duration_min: how long the run should take, so the rain forecast covers the whole
    run (start to finish), not just the hour they start."""
    if not forecast or "hourly" not in forecast:
        return None
    now = local_now or _local_now(forecast.get("utc_offset_seconds", 0))
    if (run_time or "now") == "now":
        run_at = None
    t = target_hour(run_time, now, run_at)
    # the forecast is hourly: use the hour the run is mostly in (3:40 pm -> 4 pm)
    t_hour = t.replace(minute=0, second=0, microsecond=0) + (timedelta(hours=1) if t.minute >= 30 else timedelta())
    iso = t_hour.strftime("%Y-%m-%dT%H:00")
    hourly = forecast["hourly"]

    cond = Conditions(target_time=iso, run_time=run_time or "now", run_at=run_at)
    cond.is_tomorrow = t.date() > now.date()
    now_iso = now.strftime("%Y-%m-%dT%H:00")
    cond.now_temp_f = _value_at(hourly, "temperature_2m", now_iso)
    cond.now_feels_like_f = _value_at(hourly, "apparent_temperature", now_iso)
    cond.temp_f = _value_at(hourly, "temperature_2m", iso)
    cond.feels_like_f = _value_at(hourly, "apparent_temperature", iso)
    cond.uv_index = _value_at(hourly, "uv_index", iso)
    cond.wind_mph = _value_at(hourly, "wind_speed_10m", iso)

    # rain that has actually fallen in the 48 hours before the run
    start = t - timedelta(hours=48)
    total = 0.0
    for ts, mm in zip(hourly.get("time", []), hourly.get("precipitation", [])):
        moment = datetime.fromisoformat(ts)
        if start <= moment <= min(t, now) and mm:
            total += mm
    cond.rain_last_48h_mm = round(total, 1)

    # rain forecast for the run itself: every hour from the start to the finish
    run_start = now if (run_time or "now") == "now" else t
    run_end = run_start + timedelta(minutes=max(15, duration_min or DEFAULT_RUN_MIN))
    cond.run_ends = run_end.strftime("%Y-%m-%dT%H:%M")
    first_hour = run_start.replace(minute=0, second=0, microsecond=0)
    chances, expected = [], 0.0
    for ts, pct, mm in zip(hourly.get("time", []),
                           hourly.get("precipitation_probability", []) or [None] * len(hourly.get("time", [])),
                           hourly.get("precipitation", []) or [None] * len(hourly.get("time", []))):
        moment = datetime.fromisoformat(ts)
        if first_hour <= moment < run_end:
            if pct is not None:
                chances.append(pct)
            if mm:
                expected += mm
    cond.rain_chance_pct = round(max(chances)) if chances else None
    cond.rain_expected_mm = round(expected, 1)

    # sunset on the day of the run
    daily = forecast.get("daily", {})
    for day, sunset in zip(daily.get("time", []), daily.get("sunset", [])):
        if day == t.strftime("%Y-%m-%d"):
            cond.sunset = sunset
            run_start = now if run_time in (None, "", "now") else t
            cond.minutes_until_sunset = round((datetime.fromisoformat(sunset) - run_start).total_seconds() / 60)
            break

    if air and "hourly" in air:
        cond.us_aqi = _value_at(air["hourly"], "us_aqi", iso)
    cond.cooler_option = cooler_time(hourly, run_time or "now", now, cond.feels_like_f, run_at)
    return cond


SLOT_LABELS = {
    "now": "now", "morning": "this morning", "midday": "at midday", "afternoon": "this afternoon",
    "evening": "this evening",
    "tomorrow_morning": "tomorrow morning", "tomorrow_midday": "tomorrow at midday",
    "tomorrow_afternoon": "tomorrow afternoon", "tomorrow_evening": "tomorrow evening",
}
SLOT_CLOCK = {"morning": "7am", "midday": "noon", "afternoon": "3pm", "evening": "6pm"}
HOT_FOR_TIP_F = 82            # only suggest another time when it's actually hot
COOLER_BY_F = 8               # ...and only if the other time is this much cooler


def cooler_time(hourly: dict, run_time: str, now: datetime, feels_f: Optional[float],
                run_at: Optional[str] = None) -> Optional[dict]:
    """The coolest other run slot (today's later slots, or tomorrow's) if it's
    meaningfully cooler than the planned time. None when it isn't hot."""
    if feels_f is None or feels_f < HOT_FOR_TIP_F:
        return None
    planned = target_hour(run_time, now, run_at)
    options = []
    for slot in ("morning", "midday", "afternoon", "evening",
                 "tomorrow_morning", "tomorrow_midday", "tomorrow_afternoon", "tomorrow_evening"):
        t = target_hour(slot, now)
        if abs((t - planned).total_seconds()) < 3600 or (t - now).total_seconds() > 36 * 3600:
            continue
        feels = _value_at(hourly, "apparent_temperature", t.strftime("%Y-%m-%dT%H:00"))
        if feels is None:
            continue
        # a later slot on the same day is "today"; target_hour may roll a passed slot to tomorrow
        key = slot if slot.startswith("tomorrow_") or t.date() == now.date() else "tomorrow_" + slot
        options.append((key, feels, t))
    if not options:
        return None
    coolest = min(f for _, f, _ in options)
    # the soonest slot that's about as cool as the coolest one
    best = min((o for o in options if o[1] <= coolest + 3), key=lambda o: o[2])
    if feels_f - best[1] < COOLER_BY_F:
        return None
    key, feels, t = best
    base = key.removeprefix("tomorrow_")
    return {
        "run_time": key,
        "label": SLOT_LABELS.get(key, key),
        # the actual hour (a window that's already started means "from now", e.g. 10am, not 7am)
        "clock": (t.strftime("%I%p").lstrip("0").lower() if t.minute == 0 else SLOT_CLOCK.get(base, "")),
        "feels_like_f": round(feels),
        "cooler_by_f": round(feels_f - feels),
    }


def weather_urls(lat: float, lon: float) -> tuple:
    """The two Open-Meteo requests for a spot (rounded, so nearby users share the cache)."""
    lat, lon = round(lat, 2), round(lon, 2)
    forecast = f"{FORECAST_URL}?" + urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,apparent_temperature,uv_index,wind_speed_10m,precipitation,"
                  "precipitation_probability",
        "daily": "sunset",
        "past_days": 2,
        "forecast_days": 2,
        "timezone": "auto",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "mm",
    })
    air = f"{AIR_URL}?" + urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "hourly": "us_aqi",
        "past_days": 1,
        "forecast_days": 2,
        "timezone": "auto",
    })
    return forecast, air


def run_minutes_estimate(planned_km: Optional[float], available_min: Optional[float],
                         pace_min_km: Optional[float]) -> Optional[float]:
    """How long they'll be out: the time they said they have, else their planned
    distance at their usual pace (6.5 min/km if we don't know it), else None."""
    if available_min:
        return available_min
    if planned_km:
        return planned_km * (pace_min_km or 6.5)
    return None


def remember_weather(lat: float, lon: float, forecast: dict, air: Optional[dict]) -> None:
    """Weather the runner's browser fetched (when the server couldn't reach Open-Meteo):
    keep it so the server's own lookups for this spot use it too."""
    f_url, a_url = weather_urls(lat, lon)
    now = time.time()
    _cache[f_url] = (now, forecast)
    if air:
        _cache[a_url] = (now, air)


def fetch_conditions(lat: Optional[float], lon: Optional[float], run_time: str = "now",
                     run_at: Optional[str] = None, duration_min: Optional[float] = None) -> Optional[Conditions]:
    if lat is None or lon is None:
        return None
    f_url, a_url = weather_urls(lat, lon)
    # forecast and air quality side by side (each can take a few seconds)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_job, a_job = pool.submit(_get_json, f_url, {}), pool.submit(_get_json, a_url, {})
        forecast, air = f_job.result(), a_job.result()
    if not forecast:
        return None
    return parse_conditions(forecast, air, run_time, run_at=run_at, duration_min=duration_min)
