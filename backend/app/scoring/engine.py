"""
Rules-based scoring engine for route recommendations.
"""

import math
import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import List, Optional, Tuple

from app.scoring.difficulty import classify_difficulty
from app.scoring.personalization import (
    RunRecord, TasteProfile, RecoveryProfile, RhythmContext,
    build_taste_profile, build_recovery_profile, build_rhythm,
    haversine_km, GOAL_PROFILES, SEVERITY_MULTIPLIER, DEFAULT_PACE_MIN_KM,
)


@dataclass
class UserProfile:
    fitness_level: str            # "beginner" | "intermediate" | "advanced"
    weekly_km_avg: float          # converted from the miles entered at signup
    active_injury_body_parts: List[str] = field(default_factory=list)
    injury_severity: dict = field(default_factory=dict)   # body_part -> "mild" | "moderate" | "severe"
    goal: str = "general_fitness"  # "race_training" | "general_fitness" | "weight_loss"
    home_lat: Optional[float] = None
    home_lon: Optional[float] = None
    usual_pace_min_km: Optional[float] = None   # what they told us at signup
    priorities: List[str] = field(default_factory=list)   # ranked at signup, most important first
    usual_spots: List[dict] = field(default_factory=list)  # places they usually run (run_spots.parse_spots)

@dataclass
class DailyCheckin:
    energy_score: int              # 0-10
    avoid_places: List[str] = field(default_factory=list)   # from their note: "I hate Glendale" -> ["glendale"]
    sore_body_parts: List[str] = field(default_factory=list)
    wants_scenic: bool = False
    wants_adventure: bool = False
    planned_distance_km: Optional[float] = None
    sleep_hours: Optional[float] = None
    sleep_quality: Optional[int] = None   # 1 (poor) - 5 (great)
    surface_preference: Optional[str] = None  # "trail" | "road" | None (no preference)
    willing_to_drive_km: Optional[float] = None
    today: Optional[date] = None              # defaults to date.today(); set in tests
    run_time: Optional[str] = None            # "now" | "morning" | "midday" | "afternoon" | "evening"
    available_minutes: Optional[float] = None # time they have; used when no planned distance
    conditions: Optional[object] = None       # app.conditions.Conditions, or None if unavailable
    mood: Optional[str] = None                # "stressed" | "flat" | "normal" | "good" | "pumped" (older: "restless" = pumped, "low")
    run_intent: Optional[str] = None          # "easy" | "workout" | "long" | "explore"
    hills_pref: Optional[str] = None          # "avoid" | "want" | None (don't mind)
    quiet_streets: bool = False               # "Quiet side streets only": skip busy roads, freeway, downtown
    no_laps: bool = False                     # "1 lap only": never repeat a loop
    climb_range: Optional[str] = None         # total climb for the run: "LO_HI" ft from the slider, e.g. "200_900" or "500_max"
    shape_pref: Optional[str] = None          # "loop" | "out_and_back" | None (either)


@dataclass
class RecentRuns:
    last_7_days_km: float
    last_14_days_route_ids: List[str] = field(default_factory=list)
    avg_rating_by_route_id: dict = field(default_factory=dict)
    days_since_last_run_by_route_id: dict = field(default_factory=dict)
    history: List[RunRecord] = field(default_factory=list)   # all past runs + route features
    # routes shown as picks for a different check-in in the last week (and not run):
    # route id -> days since it was last shown. Keeps very different days from
    # getting the same three routes.
    shown_days_ago_by_route_id: dict = field(default_factory=dict)


@dataclass
class RouteCandidate:
    id: str
    name: str
    distance_km: float
    elevation_gain_m: float
    difficulty: str                 # "easy" | "moderate" | "hard"
    surface_type: str = "unknown"   # "pavement" | "trail" | "track" | "mixed" | "unknown"
    scenic: bool = False
    is_loop: bool = False
    start_lat: Optional[float] = None
    start_lon: Optional[float] = None
    shade: Optional[float] = None   # 0..1 share of the path under tree cover (None = unknown)
    elevation_loss_m: Optional[float] = None   # descent along the stored path (None = assume = gain)
    scenic_pct: Optional[float] = None         # 0..1 share near parks/nature/water/trees (None = unknown)
    busy_pct: Optional[float] = None           # 0..1 share along primary/secondary roads (scripts/update_traffic.py)
    freeway_crossings: Optional[int] = None    # times it crosses a freeway
    downtown_pct: Optional[float] = None       # 0..1 share inside downtown LA
    turns_per_km: Optional[float] = None       # sharp turns per km (fewer = easier to follow)
    stem_km: Optional[float] = None            # lollipop: shared out-and-back stretch at the start, one way
    reach_km: Optional[float] = None           # loops: how far along it you can go while still heading away from the start (either direction)
    steepest_grade: Optional[float] = None     # steepest 200 m, as a fraction (scripts/update_steepness.py)
    cells: Optional[frozenset] = None          # ~150 m grid squares the path runs through (path_overlap)
    stops_per_km: Optional[float] = None       # traffic lights passed, per km (scripts/update_crossings.py)
    intersections_per_km: Optional[float] = None   # road junctions passed through, per km
    unsafe_crossings: Optional[int] = None     # busy-road crossings with no crosswalk, light or stop sign
    jogs: Optional[int] = None                 # short dead-end dashes / detours mid-route (scripts/update_shape_quality.py)
    near_self: Optional[float] = None          # loops: share running next to another part of itself (stems, parallel streets)


def climb_per_km(distance_km: float, gain_m: float, loss_m: Optional[float] = None) -> float:
    """Average climbing per km of running the route both ways.

    Uses up AND down: a path stored running downhill (start at the summit)
    has almost no "gain" in its stored direction, but anyone running it still
    has to climb back up. Averaging gain and loss makes the number the same
    whichever end the path happens to start from. For a loop gain ~= loss,
    so this is just gain / distance."""
    if not distance_km or distance_km <= 0:
        return 0.0
    gain = gain_m or 0.0
    loss = gain if loss_m is None else loss_m
    return (gain + loss) / 2 / distance_km


@dataclass
class ScoredRoute:
    route: RouteCandidate
    score: float
    reasons: List[str]
    run_format: str = "single"      # "single" | "out_and_back" | "repeat"
    repeat_count: int = 1
    effective_distance_km: float = 0.0
    distance_matched: bool = True   # False only when a target was set and nothing matched
    # tie-breaker inputs (don't affect score, only ordering between equal scores)
    distance_error_km: float = 0.0
    days_since_last_run: Optional[int] = None   # None = never run
    avg_rating: Optional[float] = None
    breakdown: dict = field(default_factory=dict)   # component -> points
    target_km: float = 0.0          # the distance this route was judged against
    target_explicit: bool = False   # True when the runner set miles/minutes
    base_score: float = 0.0                          # score before the variety adjustment
    estimated_minutes: Optional[float] = None
    run_gain_m: Optional[float] = None    # total climbing for the run as recommended (both ways, all laps)
    approach_km: float = 0.0              # each way, home -> start, when the run starts from home
    turnaround_km: Optional[float] = None # run only this far along the route, then back (short time limit)
    perfect_points: float = 70.0          # points that make a 100% match for this check-in (see perfect_points())
    difficulty: str = "moderate"   # of the run as actually run (out-and-back / laps included)
    distance_fit: Optional[str] = None    # "match" | "near" | "off": how close to the distance they wanted
    distance_note: Optional[str] = None   # the card's honest line about it ("1.4 mi shorter than you planned")


DIFFICULTY_RANK = {"easy": 0, "moderate": 1, "hard": 2}

ACCEPTABLE_DIFFICULTY_CEILING = {
    "beginner": "moderate",
    "intermediate": "hard",
    "advanced": "hard",
}


def passes_difficulty_gate(difficulty: str, user: UserProfile) -> bool:
    ceiling = ACCEPTABLE_DIFFICULTY_CEILING.get(user.fitness_level, "easy")
    return DIFFICULTY_RANK[difficulty] <= DIFFICULTY_RANK[ceiling]


# ---------------------------------------------------------------------------
# Surface vs. body
# ---------------------------------------------------------------------------
# Soft, forgiving surfaces (dirt trail) reduce impact load on shins, knees,
# hips and lower back. Firm, even surfaces (pavement) give stable footing for
# ankles, calves, Achilles and feet, which uneven trail terrain stresses more.
# A track is both even and somewhat forgiving, so it strains neither group.
IMPACT_SENSITIVE_PARTS = {"shin", "knee", "itband", "hip", "lower_back"}
STABILITY_SENSITIVE_PARTS = {"ankle", "calf", "achilles", "foot"}

# How strongly each surface strains each group (mixed routes count for half).
SURFACE_STRAIN = {
    "pavement": {"impact": 1.0, "stability": 0.0},
    "trail":    {"impact": 0.0, "stability": 1.0},
    "mixed":    {"impact": 0.5, "stability": 0.5},
}

SORENESS_SURFACE_PENALTY = 30
INJURY_SURFACE_PENALTY = 50
FRIENDLY_SURFACE_BONUS = 2   # was 5: soreness now compares against the gentlest surface on offer,
                             # so this only rewarded being sore (a sore day out-scored a fresh one)
SURFACE_PREFERENCE_BONUS = 20      # same weight as scenic: explicit preference
TIRED_TRAIL_PENALTY = 10           # inferred signal, stays below explicit ones

SURFACE_LABEL = {"pavement": "Road", "trail": "Trail", "track": "Track", "mixed": "Mixed-surface"}
SURFACE_NOUN = {"pavement": "pavement", "trail": "uneven trail", "mixed": "mixed terrain"}


def normalize_body_part(part: str) -> str:
    """'left_shin' -> 'shin', so muscle-map IDs and injury tags compare equally.
    Also takes typed injuries from signup: 'Left knee', 'IT band', 'right IT-band' ..."""
    p = (part or "").strip().lower().replace("-", "_").replace(" ", "_")
    for prefix in ("left_", "right_", "l_", "r_"):
        if p.startswith(prefix):
            p = p[len(prefix):]
            break
    if p in ("it_band", "itband", "itb", "iliotibial_band", "it_band_syndrome"):
        return "itband"
    if p in ("knees", "kneecap", "patella"):
        return "knee"
    return p


def surface_strain(surface: str, parts: List[str]):
    """Return (strain weight 0-1, the body part it strains) for the worst
    affected part, or (0, None) if this surface doesn't stress any of them."""
    weights = SURFACE_STRAIN.get(surface)
    if not weights:
        return 0.0, None
    best_weight, best_part = 0.0, None
    for part in sorted({normalize_body_part(p) for p in parts}):
        if part in IMPACT_SENSITIVE_PARTS:
            w = weights["impact"]
        elif part in STABILITY_SENSITIVE_PARTS:
            w = weights["stability"]
        else:
            continue
        if w > best_weight:
            best_weight, best_part = w, part
    return best_weight, best_part


def surface_relief(surface: str, parts: List[str]) -> Optional[str]:
    """Return a sore part this surface is specifically gentle on, if any."""
    normalized = {normalize_body_part(p) for p in parts}
    if surface == "trail":
        hit = normalized & IMPACT_SENSITIVE_PARTS
    elif surface == "pavement":
        hit = normalized & STABILITY_SENSITIVE_PARTS
    elif surface == "track":
        hit = normalized & (IMPACT_SENSITIVE_PARTS | STABILITY_SENSITIVE_PARTS)
    else:
        hit = set()
    return sorted(hit)[0] if hit else None


def pretty_part(part: str) -> str:
    return part.replace("_", " ")


BASE_SCORE = 100.0

# ---------------------------------------------------------------------------
# Weights. Order of influence (largest first):
#   safety (soreness / injury vs. surface)
#   > explicit check-in choices (scenic, road/trail, adventure, planned distance)
#   > inferred readiness (energy, sleep, training load -> length & hilliness)
#   > history (novelty, past ratings)
# Every component below is a continuous scale rather than an on/off bonus,
# so two routes only tie if they really are equivalent on every signal.
# ---------------------------------------------------------------------------
W_SCENIC = 20
W_USUAL_OFTEN = 8         # a place they said they run "all the time": room for somewhere new
W_USUAL_SOMETIMES = 4
W_USUAL_TASTE = 4         # like their usual places: surface, hills (+/- half), scenery
W_SURFACE_PREF = 20
W_ADVENTURE = 15
W_DISTANCE_MAX = 25          # perfect match to an explicit planned distance
W_DISTANCE_FLOOR = -15       # very far off
INFERRED_DISTANCE_SCALE = 0.6  # no planned distance -> length fit counts less
W_TERRAIN = 15               # hilliness suits today's readiness
W_TERRAIN_FLOOR = -10
W_TERRAIN_EXTRA = 7           # ...plus up to this on a clearly run-down or clearly fresh day
TERRAIN_TIGHTEN = 0.15        # ...and the fit tightens by up to this on those days
W_TERRAIN_UNDER_FLOOR = -4    # ...when the route is flatter than ideal
LOW_ENERGY = 4                # mental energy at or below this (0-10) counts as low
W_LOW_ENERGY_HARD = 15        # max penalty for a Hard run on a low-energy day
LONG_GENTLE_M_PER_KM = 20     # 'Hard' only because it's long: averages under ~2% climb
CLOSE_TO_HOME_KM = 3.5        # check-in travel limit at or under this = "close to home" (the app sends 2 mi)
RUN_FROM_HOME_KM = 4.0        # ...then every route starting within this (straight line) is run from where they are
STREET_DETOUR = 1.3           # streets are ~30% longer than a straight line (the app draws the real way)
# busy roads, freeways, downtown and lots of turns (study: 4 of 5 runners raised traffic)
W_BUSY = 10                   # up to -10 for a route mostly along busy roads
BUSY_OK = 0.10                # this much along a busy road (crossing / a short stretch) costs nothing
BUSY_FULL = 0.50              # full penalty at half the route on busy roads
W_FREEWAY = 3                 # per freeway crossing ...
W_FREEWAY_MAX = 9             # ... up to this much
W_DOWNTOWN = 6                # full penalty at half the route downtown
W_QUIET_BONUS = 2             # all side streets and paths
W_TURNS = 14                  # up to -14 for a route full of turns (testers: "shape and turns over exact mileage")
TURNS_OK_PER_KM = 1.5         # about 2-3 turns a mile is fine
TURNS_FULL_PER_KM = 4.5
LONG_RUN_KM = 16.0            # 10 mi+: a run you remember, so turns and shape count for more ...
LONG_RUN_SHAPE_SCALE = 1.4    # ... by this much
W_BIG_LOOP = 4                # 10 mi+: a big open loop on a few long roads
# route shape (scripts/update_shape_quality.py)
W_JOG = 4                     # per dead-end dash / little detour mid-route ...
W_JOG_MAX = 12                # ... up to this much
W_DOUBLE_BACK = 10            # loop that runs back alongside itself (long stem, parallel streets) ...
NEAR_SELF_OK = 0.30           # ... nothing at this share or less ...
NEAR_SELF_FULL = 0.80         # ... full penalty here
W_OPEN_LOOP = 3               # bonus: a big, open loop with no side trips
SHORT_LAP_KM = 3.0            # laps of a loop shorter than this feel like circling the block ...
W_SHORT_LAP = -4              # ... extra per extra lap
FEW_TURNS_PER_KM = 1.5        # simple to follow: small bonus
W_FEW_TURNS = 2
QUIET_MAX_BUSY = 0.15         # "Quiet side streets only" limit
QUIET_MAX_DOWNTOWN = 0.20
# stopping: lights, stop signs and street crossings break up a run (testers: "fewer stops at lights")
W_STOPS = 6                   # up to -6 for a route full of traffic lights
STOPS_OK_PER_KM = 0.6         # about 1 a mile costs nothing
STOPS_FULL_PER_KM = 3.0       # about 5 a mile: full penalty
W_INTERSECTIONS = 3           # up to -3 for crossing a side street every block
INTERSECTIONS_OK_PER_KM = 3.0
INTERSECTIONS_FULL_PER_KM = 10.0
W_FEW_STOPS = 2               # bonus: hardly any lights or crossings, you can keep moving
# crossing a busy road (e.g. York) with no crosswalk, light or stop sign: jaywalking across traffic
W_UNSAFE_CROSSING = 6         # per crossing ...
W_UNSAFE_CROSSING_MAX = 12    # ... up to this much
W_APPEAL = 8                  # always-on: parks, water and trees beat plain street grids
MIN_ROUTE_SHARE = 0.5         # run from home: under half the run on the route itself starts to cost
W_MOSTLY_APPROACH = 12        # ...up to this much when the route is a tiny bit at the end of the streets
IDEAL_CLIMB_SPAN = 30         # ideal climb (m/km) = 5 + span * readiness^curve
IDEAL_CURVE = 2.0             # >1 keeps an ordinary day well below a fresh one
FEEL_CENTER = 0.72            # readiness of an ordinary day (energy ~6, ~7 h sleep)
FEEL_WIDTH = 0.25             # this far above / below it = clearly fresh / clearly run-down
FEEL_DEADZONE = 0.3
W_FEEL = 12                   # fresh day -> hills/trails, run-down day -> flat/pavement
TERRAIN_TIGHTNESS = 0.7       # <1 = hill fit falls off faster away from today's ideal
W_NOVELTY = 8                # never run / not run in 30+ days
W_RATING_PER_STAR = 5        # around a neutral 3-star rating
SHORT_RUN_KM = 3.0            # targets this short (or a time limit) may use part of a longer route
PARTIAL_OVER = 1.2            # short time limit: a route this much longer than the target is run partway out and back
W_PARTIAL = -3                # ...a small nudge toward runs that use the whole route
TIME_SLACK = 1.15             # a run may take up to 15% (+3 min) over the time they have
W_OUT_AND_BACK = -4          # nudge toward true loops (half that on an easy day: some like a simple out-and-back then)
W_REPEAT_PER_LAP = -10       # each extra lap of a repeated loop (testers disliked laps: use them only when nothing else fits)
W_OVERLOAD = 15              # long route while mileage is well above average

W_PROXIMITY = 14              # starts at home -> fades to 0 at the search radius (travel is a priority)
DEFAULT_RADIUS_KM = 15
W_TASTE_SURFACE = 8           # x surface affinity (~ -2..+2), capped at +/-10
W_TASTE_SCENIC = 2
W_TASTE_LOOP = 1.5
W_VARIETY = 10                # max penalty for a pick nearly identical to one above it
W_SEEN = 6                    # shown for another check-in in the last 3 days (half that up to a week)
LOOKALIKE_OVERLAP = 0.6       # share of the shorter path on the same streets: counts as the same run

# mood and run intent: explicit, so they sit near the other check-in choices
W_MOOD = 8
W_INTENT = 10

# conditions (weather, air, daylight). Safety-type signals, so they can
# outweigh preferences when things get bad, but stay small on normal days.
HEAT_START_F = 78             # "feels like" temperature where heat starts to count
HEAT_SEVERE_F = 95
W_HEAT_MAX = 20               # long, hilly run in severe heat
W_UV = 4                      # long exposed run at very high UV (less under trees)
UV_HIGH = 8
W_UV_SHADE = 5                # very high UV: up to this for a shady route
WIND_STRONG_MPH = 20
W_WIND = 6                    # hilly / exposed route in strong wind
AQI_START = 100               # "unhealthy for sensitive groups"
AQI_SEVERE = 200
W_AIR_MAX = 25
RAIN_MUDDY_MM = 5             # rain in the last 48h that leaves trails muddy
W_MUD = 15
W_DARK_TRAIL = 20             # finishing an unlit trail after sunset
W_DARK_ROAD = 6
# heat shortens the target distance: nothing below 82F feels-like,
# 15% shorter around 90F, 30% shorter at 98F+
HEAT_CUT_START_F = 82
HEAT_CUT_FULL_F = 98
HEAT_CUT_MAX = 0.30
SHADE_HEAT_RELIEF = 0.6       # a fully shaded route takes 60% less heat penalty
W_SHADE = 8                   # bonus for a shady route on a hot day

FITNESS_HILL_FACTOR = {"beginner": 0.6, "intermediate": 1.0, "advanced": 1.4}
DEFAULT_TYPICAL_RUN_KM = {"beginner": 4.0, "intermediate": 7.0, "advanced": 10.0}
RUNS_PER_WEEK = 4
MAX_REPEATS = 2                # never more than 2 laps
FLAT_HILL_M_PER_KM = 15
AVOID_HILLS_MAX_M_PER_KM = 15  # "avoid hills" is a limit: runs climbing more than this (~80 ft/mi) are dropped
LONG_RUN_KM = 16.0            # a planned run at least this long (~10 mi)...
LONG_RUN_VS_USUAL = 1.6       # ...and 1.6x their usual run, or run type "long", counts as a long run
LONG_RUN_HILL_IDEAL = 12.0    # long run: ideal climb (m/km) unless they asked for hills (~65 ft/mi)
LONG_RUN_HILL_WANT = 20.0     # long run with "want hills": still capped (~105 ft/mi, ~1,500 ft over 14 mi)
WANT_HILLS_MAX = 50.0         # "want hills": steeper than this stops helping and starts to cost
W_STEEP = 10                  # up to -10 for a route with a near-unrunnable stretch
STEEP_OK = 0.12               # steepest 200 m under 12%: no penalty
STEEP_FULL = 0.20             # full penalty at 20%
# rough vs great days (round 2: rough-day fit fell to 4.2, "even easy picks were moderately
# hilly"; DJ: "harder routes when feeling great, easier ones when not, but they overlapped")
ROUGH_READINESS = 0.45        # readiness under this = a rough day
ROUGH_MAX_M_PER_KM = 18       # rough day: picks climb at most this (~95 ft/mi) when enough routes do
GREAT_READINESS = 0.80        # readiness at or over this = a great day
GREAT_NOVELTY_BOOST = 0.75    # great day: somewhere new counts up to this much more
W_SHAPE_PREF = 12             # the runner picked loop or out-and-back
W_HILLS_PREF = 18             # the runner said outright: avoid hills / want hills

LOWER_BODY_PARTS = {
    "quad", "hamstring", "glutes", "calf", "shin", "knee", "ankle",
    "hip", "achilles", "foot", "lower_back", "adductor", "itband",
}


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def load_ratio(user: UserProfile, recent: RecentRuns) -> Optional[float]:
    """This week's km relative to the runner's usual week (1.0 = normal)."""
    if user.weekly_km_avg <= 0:
        return None
    return recent.last_7_days_km / user.weekly_km_avg


def readiness(user: UserProfile, checkin: DailyCheckin, recent: RecentRuns) -> float:
    """0 (run-down) .. 1 (fresh). Weighted blend of whatever signals we have."""
    signals = [(checkin.energy_score / 10, 1.5)]      # energy counts as much as sleep
    if checkin.sleep_hours is not None:
        signals.append((clamp((checkin.sleep_hours - 4) / 4), 1.5))   # 4h -> 0, 8h+ -> 1
    if checkin.sleep_quality is not None:
        signals.append(((checkin.sleep_quality - 1) / 4, 0.5))        # 1 -> 0, 5 -> 1
    ratio = load_ratio(user, recent)
    if ratio is not None:
        signals.append((clamp(1 - (ratio - 1) / 0.5), 0.75))          # <=1x -> 1, 1.5x -> 0
    r = sum(v * w for v, w in signals) / sum(w for _, w in signals)

    sore_legs = {normalize_body_part(p) for p in checkin.sore_body_parts} & LOWER_BODY_PARTS
    r -= 0.05 * min(len(sore_legs), 4)
    # very low mental energy caps readiness, however well they slept:
    # a 2/10 day is not an average day just because sleep was fine
    if checkin.energy_score <= LOW_ENERGY:
        r = min(r, 0.25 + 0.05 * checkin.energy_score)
    return clamp(r)


def typical_run_km(user: UserProfile) -> float:
    if user.weekly_km_avg > 0:
        return user.weekly_km_avg / RUNS_PER_WEEK
    return DEFAULT_TYPICAL_RUN_KM.get(user.fitness_level, 5.0)


@dataclass
class PersonalContext:
    """Everything about this runner today that doesn't depend on the route.
    Built once per recommendation request, shared by every route's scoring."""
    today: date
    readiness: float
    typical_km: float
    taste: TasteProfile
    recovery: RecoveryProfile
    rhythm: RhythmContext
    pace_min_km: float
    long_run_factor: float = 1.0
    long_run_reason: Optional[str] = None
    heat_cut: float = 1.0               # <1 when heat shortened today's target distance
    heat_feels_f: Optional[float] = None
    sore_baseline: Optional[float] = None   # strain of the gentlest surface among today's options


def build_personal_context(user: UserProfile, checkin: DailyCheckin,
                           recent: RecentRuns) -> PersonalContext:
    today = checkin.today or date.today()
    goal = GOAL_PROFILES.get(user.goal, GOAL_PROFILES["general_fitness"])
    taste = build_taste_profile(recent.history, today)
    recovery = build_recovery_profile(recent.history, today)

    # "normal run" = signup mileage, blended toward what they actually run lately
    typical = typical_run_km(user)
    rhythm = build_rhythm(recent.history, today, typical)
    if rhythm.recent_median_km:
        typical = 0.5 * typical + 0.5 * rhythm.recent_median_km
    if taste.preferred_distance_km and taste.confidence:
        typical = (1 - 0.5 * taste.confidence) * typical + 0.5 * taste.confidence * taste.preferred_distance_km

    ready = clamp(readiness(user, checkin, recent) + rhythm.readiness_delta)

    long_run_factor, long_run_reason = 1.0, None
    if today.weekday() >= 5 and ready >= 0.5 and not rhythm.reason:
        long_run_factor = goal["weekend_long_run"]
        long_run_reason = "It's the weekend, a good day for a longer run"

    # pace: their logged runs once there are some, else what they told us at
    # signup, else a guess from their fitness level
    pace = (rhythm.median_pace or user.usual_pace_min_km
            or DEFAULT_PACE_MIN_KM.get(user.fitness_level, 6.0))
    return PersonalContext(today, ready, typical, taste, recovery, rhythm, pace,
                           long_run_factor, long_run_reason)


# Match % = points earned / points a route that fits everything could earn TODAY.
# Every check-in can earn ~70 (distance, climbing, closeness, surroundings, novelty);
# each extra thing they ask for (scenic, a surface, hills, mood, run type, somewhere
# new) adds what a route can earn for it. So a plain check-in isn't marked down
# for not ticking options, and a busy one isn't inflated by them.
MATCH_BASE_POINTS = 70.0


def perfect_points(checkin) -> float:
    pts = MATCH_BASE_POINTS
    if getattr(checkin, "wants_scenic", False):
        pts += W_SCENIC
    if getattr(checkin, "surface_preference", None):
        pts += W_SURFACE_PREF
    if getattr(checkin, "wants_adventure", False):
        pts += W_ADVENTURE
    if getattr(checkin, "hills_pref", None):
        pts += W_HILLS_PREF
    if getattr(checkin, "shape_pref", None):
        pts += W_SHAPE_PREF
    if getattr(checkin, "mood", None) not in (None, "normal"):  # "normal" asks for nothing extra
        pts += W_MOOD
    if getattr(checkin, "run_intent", None):
        pts += W_INTENT
    return pts


def match_pct(score: float, perfect: float) -> int:
    """0..99 (never 100%: nothing is a perfect fit)."""
    return int(max(0, min(99, round((score - BASE_SCORE) / perfect * 100))))


# planned distance: how far off is still a match. Tighter than before (a 3 mi plan
# shouldn't come back as 2.3 mi), and coming in under counts more than going a bit over.
DIST_TOL_UNDER = 0.12         # share of the plan you can come in under ...
DIST_TOL_OVER = 0.18          # ... or go over
DIST_TOL_MIN_UNDER_KM = 0.35
DIST_TOL_MIN_OVER_KM = 0.5
UNDER_COST = 1.5              # when picking laps etc., 1 km short counts like 1.5 km over


def distance_tolerance(target: float, effective: float) -> float:
    if effective >= target:
        return max(DIST_TOL_MIN_OVER_KM, target * DIST_TOL_OVER)
    return max(DIST_TOL_MIN_UNDER_KM, target * DIST_TOL_UNDER)


def distance_cost(d: float, target: float) -> float:
    """How far off d is from the target, with coming in short counting extra."""
    return (target - d) * UNDER_COST if d < target else d - target


def choose_format(route: RouteCandidate, target: float, max_repeats: int, allow_partial: bool = False,
                  shape_pref: Optional[str] = None):
    """Best way to run this route to hit target km.
    Returns (diff_km, format, repeat_count, effective_km, turnaround_km).
    Point-to-point routes are always out-and-back (running one-way would
    strand the runner); loops can be run once or repeated.
    allow_partial (a short time limit): when the whole route is too long, run out
    along its first part and turn around (turnaround_km = how far along the route)."""
    if not route.is_loop:
        d = route.distance_km * 2
        best = (distance_cost(d, target), "out_and_back", 1, d, None)
    else:
        best = (distance_cost(route.distance_km, target), "single", 1, route.distance_km, None)
        # laps repeat only the loop: a lollipop is out along the stem, round the loop
        # n times, back along the stem - not the whole thing (stem and all) n times
        stem = route.stem_km or 0.0
        loop = route.distance_km - 2 * stem
        if loop > 0.2:
            x = (target - 2 * stem) / loop
            for n in {math.floor(x), math.ceil(x)}:      # one lap short or one over: whichever fits better
                if 1 < n <= max_repeats:
                    d = 2 * stem + n * loop
                    if distance_cost(d, target) < best[0]:
                        best = (distance_cost(d, target), "repeat", n, d, None)
    def out_and_back(t: float):
        # turn around at half the distance, or sooner where the route stops heading away from
        # the start (a loop that doubles back): never "out" along a bit that's coming back
        reach = (route.reach_km or route.distance_km) if route.is_loop else route.distance_km
        out = min(t / 2, reach)
        return (distance_cost(2 * out, t), "out_and_back", 1, 2 * out, out)

    if allow_partial and best[3] > target * PARTIAL_OVER and target >= 0.4:
        best = out_and_back(target)
    # they asked for an out-and-back: run out along the loop for half the distance and turn
    # around - but only if the route keeps heading away from the start that whole way. A loop
    # that comes back on itself sooner (a lollipop, a loop round a few blocks) stays a loop:
    # cutting it would mean turning around somewhere odd.
    if shape_pref == "out_and_back" and route.is_loop and best[1] != "out_and_back" and target >= 0.8:
        cand = out_and_back(target)
        if cand[4] >= target / 2 - 0.05:
            best = cand
    return best


def describe_distance(effective: float, target: float, tol: float, approach: float,
                      timed: bool, inferred: bool = False) -> Tuple[str, str]:
    """How close the run is to the distance they wanted, in words the card can show as is.
    'match' within tolerance; 'near' up to twice that; 'off' beyond (only shown when few
    routes nearby fit, so say that)."""
    diff_mi = (effective - target) * 0.621371
    err = abs(effective - target)
    way = "shorter" if diff_mi < 0 else "longer"
    there = ""        # the run to the start and back is just part of the run: no need to say so
    if err <= tol:
        if inferred:
            return "match", "A good length for how you're feeling today" + there
        return "match", ("Fits the time you have" if timed else "Right around the distance you wanted") + there
    want = "your usual run for today" if inferred else ("the time you have" if timed else "you planned")
    if timed:
        mins_word = "Shorter" if diff_mi < 0 else "Longer"
        if err <= 2 * tol:
            return "near", f"{mins_word} than the time you have, by about {abs(diff_mi):.1f} mi" + there
        return "off", f"Well {way} than the time you have: one of the closest fits nearby" + there
    if err <= 2 * tol:
        return "near", f"{abs(diff_mi):.1f} mi {way} than {want}" + there
    return "off", f"{abs(diff_mi):.1f} mi {way} than {want}: few routes nearby fit, so this is one of the closest" + there


def distance_points(err: float, tol: float) -> float:
    """Continuous: 25 at a perfect match, 10 at the edge of tolerance,
    then falling to -15 for routes far off the target."""
    if err <= tol:
        return W_DISTANCE_MAX - 15 * err / tol
    return max(W_DISTANCE_FLOOR, 10 - 10 * (err - tol) / tol)


# What a runner can rank at signup, and the score parts each one covers. A part not listed
# here (soreness, weather, energy, variety...) is about today, not taste, and isn't touched.
PRIORITY_PARTS = {
    "distance": ("distance",),
    "scenery": ("scenic", "taste_scenic", "appeal"),
    "surface": ("surface_pref", "taste_surface", "footing"),
    "safety": ("crossing", "stops", "traffic", "freeway", "downtown", "quiet"),
    "shape": ("shape", "turns", "layout", "format", "rhythm", "taste_loop"),
    "hills": ("hills", "terrain", "steep"),
    "location": ("proximity", "approach"),
}
PRIORITY_KEYS = tuple(PRIORITY_PARTS)
# 1st counts half again as much as now, last about two thirds; unranked = as before
RANK_WEIGHTS = (1.5, 1.3, 1.15, 1.0, 0.9, 0.8, 0.7)
_PART_PRIORITY = {part: key for key, parts in PRIORITY_PARTS.items() for part in parts}


def priority_weights(priorities) -> dict:
    """score part -> multiplier, from their ranking. Empty when they haven't ranked."""
    ranked = [p for p in (priorities or []) if p in PRIORITY_PARTS]
    if not ranked:
        return {}
    by_key = {k: RANK_WEIGHTS[min(i, len(RANK_WEIGHTS) - 1)] for i, k in enumerate(ranked)}
    return {part: by_key[key] for part, key in _PART_PRIORITY.items() if key in by_key}


def score_route(
    route: RouteCandidate,
    user: UserProfile,
    checkin: DailyCheckin,
    recent: RecentRuns,
    ctx: Optional[PersonalContext] = None,
) -> ScoredRoute:
    if ctx is None:
        ctx = build_personal_context(user, checkin, recent)
    goal = GOAL_PROFILES.get(user.goal, GOAL_PROFILES["general_fitness"])
    parts: dict = {}          # component -> points, returned for transparency
    reasons: List[str] = []

    weights = priority_weights(getattr(user, "priorities", None))

    def add(name: str, pts: float, reason: Optional[str] = None):
        if pts:
            parts[name] = parts.get(name, 0.0) + pts * weights.get(name, 1.0)
        if reason:
            reasons.append(reason)

    surface = route.surface_type
    surface_label = SURFACE_LABEL.get(surface, "")
    ready = ctx.readiness
    hill = climb_per_km(route.distance_km, route.elevation_gain_m, route.elevation_loss_m)

    # --- 1. safety: soreness / injury vs. surface -------------------------
    sore_weight, sore_part = surface_strain(surface, checkin.sore_body_parts)
    # Only count the EXTRA strain versus the gentlest surface actually on offer today.
    # Sore knees + sore calves strain both road and trail; penalising every route
    # the same just drags every match down on a rough day without changing the order.
    baseline = ctx.sore_baseline if ctx.sore_baseline is not None else \
        min(surface_strain(s, checkin.sore_body_parts)[0] for s in SURFACE_STRAIN)
    sore_weight = max(0.0, sore_weight - baseline)
    wanted_surface = {"road": "pavement"}.get(checkin.surface_preference, checkin.surface_preference)
    if sore_weight > 0:
        # they know they're sore and still asked for this surface: warn, but count it half
        if wanted_surface and surface == wanted_surface:
            sore_weight *= 0.5
        add("soreness", -SORENESS_SURFACE_PENALTY * sore_weight,
            f"{SURFACE_NOUN[surface].capitalize()} is harder on your sore {pretty_part(sore_part)}")

    injury_weight, injury_part = surface_strain(surface, user.active_injury_body_parts)
    if injury_weight > 0:
        severities = [sev for part, sev in user.injury_severity.items()
                      if normalize_body_part(part) == injury_part]
        sev = max((SEVERITY_MULTIPLIER.get(x, 1.0) for x in severities), default=1.0)
        add("injury", -INJURY_SURFACE_PENALTY * injury_weight * sev,
            f"{SURFACE_NOUN[surface].capitalize()} puts strain on your {pretty_part(injury_part)} injury")

    relief_part = surface_relief(surface, checkin.sore_body_parts + user.active_injury_body_parts)
    # (no "gentler surface" bonus for a surface other than the one they asked for)
    if relief_part and sore_weight == 0 and injury_weight == 0 \
            and not (wanted_surface and surface != wanted_surface):
        add("surface_relief", FRIENDLY_SURFACE_BONUS,
            f"{surface_label} surface is easier on your {pretty_part(relief_part)}")

    # how THIS runner has felt after runs on this surface
    extra = ctx.recovery.surface_soreness.get(surface)
    if extra is not None:
        if extra >= 1.0:
            add("soreness_history", -min(8.0, 3 * extra),
                f"You've tended to be sorer after {SURFACE_NOUN.get(surface, surface)} runs"
                if extra >= 1.5 else None)
        elif extra <= -1.0:
            add("soreness_history", min(4.0, 2 * -extra))

    # ...and after hilly runs: graded by how hilly this route is
    if ctx.recovery.hill_tolerance < 1.0 and hill > FLAT_HILL_M_PER_KM:
        steepness = clamp((hill - FLAT_HILL_M_PER_KM) / 20)
        add("soreness_history", -(1 - ctx.recovery.hill_tolerance) * 25 * steepness,
            "Your legs have been sorer after hilly runs" if steepness >= 0.5 else None)

    # --- 2. explicit check-in choices --------------------------------------
    if checkin.wants_scenic and route.scenic:
        add("scenic", W_SCENIC, "Scenic, like you asked")
    elif route.scenic and "scenery" in (getattr(user, "priorities", None) or [])[:3]:
        # scenery is one of their top things: a scenic route counts a bit even on days
        # they don't ask for it
        add("scenic", W_SCENIC * 0.35, "Scenic, one of the things you care about most")

    # --- places they usually run (signup / Settings) -------------------------
    spots = getattr(user, "usual_spots", None) or []
    if spots:
        here = next((sp for sp in spots if in_spot(route, sp)), None)
        if here:
            # they run here all the time already: lean toward somewhere new
            add("usual_spot", -(W_USUAL_OFTEN if here["often"] else W_USUAL_SOMETIMES))
        from app.scoring.run_spots import spot_taste
        taste = spot_taste(spots)
        route_trail = {"trail": 1.0, "mixed": 0.5}.get(surface, 0.0)
        route_hilly = min(1.0, hill / 40.0)              # ~40 m/km and up reads as hilly
        pts = W_USUAL_TASTE * (1 - abs(route_trail - taste["trail"])) - W_USUAL_TASTE / 2
        pts += W_USUAL_TASTE * (1 - abs(route_hilly - taste["hilly"])) - W_USUAL_TASTE / 2
        if route.scenic:
            pts += 0.75 * W_USUAL_TASTE * taste["scenic"]
        add("taste_usual", round(pts, 1),
            "Like the places you usually run" if pts >= W_USUAL_TASTE and not here else None)

    if checkin.surface_preference:
        wanted = "pavement" if checkin.surface_preference == "road" else checkin.surface_preference
        if surface == wanted:
            add("surface_pref", W_SURFACE_PREF, f"{surface_label}, like you asked")
        elif surface == "mixed":
            add("surface_pref", W_SURFACE_PREF / 2, f"Partly {checkin.surface_preference}, like you asked")
        elif surface != "unknown":
            add("surface_pref", -W_SURFACE_PREF * 0.75)  # the other surface: they asked for this one

    days_since = recent.days_since_last_run_by_route_id.get(route.id)
    if checkin.wants_adventure and (days_since is None or days_since > 14) \
            and route.id not in recent.last_14_days_route_ids:
        add("adventure", W_ADVENTURE, "Somewhere new, like you asked")

    # --- 3. learned taste (from their own ratings) -------------------------
    taste = ctx.taste
    if taste.confidence > 0:
        aff = taste.surface_affinity.get(surface)
        if aff is not None:
            pts = clamp(W_TASTE_SURFACE * aff * taste.confidence, -10, 10)
            add("taste_surface", pts,
                f"You tend to rate {surface_label.lower()} runs highly" if pts >= 3 else None)
        if route.scenic and taste.scenic_affinity:
            pts = clamp(W_TASTE_SCENIC * taste.scenic_affinity * taste.confidence * 2, -6, 6)
            add("taste_scenic", pts, "You rate scenic runs highly" if pts >= 3 else None)
        if route.is_loop and taste.loop_affinity:
            add("taste_loop", clamp(W_TASTE_LOOP * taste.loop_affinity * taste.confidence * 2, -4, 4))

    if goal["steady_surface_bonus"] and surface in ("pavement", "track"):
        add("goal", goal["steady_surface_bonus"])
    if goal["scenic_bonus"] and route.scenic:
        add("goal", goal["scenic_bonus"])

    # --- 4. distance fit (explicit target, or inferred) --------------------
    # "Close to home" in the check-in = they run from where they are: the run to the
    # start and back counts toward today's distance, so the route part is that much
    # shorter. Any other travel choice (15/30/45 min) = they get to the start first.
    approach = 0.0
    close_to_home = checkin.willing_to_drive_km is not None and checkin.willing_to_drive_km <= CLOSE_TO_HOME_KM
    if close_to_home and None not in (user.home_lat, user.home_lon, route.start_lat, route.start_lon):
        straight = haversine_km(user.home_lat, user.home_lon, route.start_lat, route.start_lon)
        if straight <= RUN_FROM_HOME_KM:
            approach = straight * STREET_DETOUR
    typical = ctx.typical_km
    shape_pref = getattr(checkin, "shape_pref", None)
    if checkin.planned_distance_km:
        target = checkin.planned_distance_km
        err, run_format, repeat_count, effective_distance, turnaround = choose_format(
            route, max(0.4, target - 2 * approach), 1 if getattr(checkin, "no_laps", False) else MAX_REPEATS,
            allow_partial=bool(checkin.available_minutes) or (target <= SHORT_RUN_KM and shape_pref != "loop"),
            shape_pref=shape_pref)
        effective_distance += 2 * approach
        err = abs(effective_distance - target)
        tol = distance_tolerance(target, effective_distance)
        distance_matched = err <= tol
        add("distance", distance_points(err, tol) * goal["distance_weight"])
        if turnaround and shape_pref != "out_and_back":
            add("format", W_PARTIAL)
        distance_fit, distance_note = describe_distance(effective_distance, target, tol, approach,
                                                        bool(checkin.available_minutes))
        if distance_matched:
            mi = effective_distance * 0.621371
            if checkin.available_minutes and turnaround:
                reasons.append(f"Fits your {checkin.available_minutes:.0f} minutes: out {turnaround * 0.621371:.1f} mi on this route and back")
            elif checkin.available_minutes:
                reasons.append(f"Fits your {checkin.available_minutes:.0f} minutes")
            elif run_format == "single":
                # running there from home counts: say so, or a 2.9 mi route reads as a "match" for 5 mi
                reasons.append("Close match to your planned distance")
            elif run_format == "out_and_back":
                reasons.append(f"Out-and-Back: {mi:.1f} mi")
            else:
                reasons.append(f"{repeat_count}x Loop: {mi:.1f} mi")
    else:
        # no plan: aim for THEIR normal run, shorter when run-down, longer when
        # fresh, longer still on a weekend
        target = target_km(ctx, checkin)
        err, run_format, repeat_count, effective_distance, turnaround = choose_format(
            route, max(0.4, target - 2 * approach), 1,
            allow_partial=target <= SHORT_RUN_KM and shape_pref != "loop", shape_pref=shape_pref)
        effective_distance += 2 * approach
        err = abs(effective_distance - target)
        tol = max(0.8, target * 0.3)
        distance_matched = True
        if turnaround and shape_pref != "out_and_back":
            add("format", W_PARTIAL)
        pts = distance_points(err, tol) * INFERRED_DISTANCE_SCALE
        distance_fit, distance_note = describe_distance(effective_distance, target, tol, approach, False,
                                                        inferred=True)
        reason = None
        if pts >= 10:
            reason = ctx.long_run_reason or "Good length for how you're feeling today"
        add("distance", pts, reason)

    if run_format == "out_and_back":
        if shape_pref != "out_and_back":
            add("format", W_OUT_AND_BACK * (0.5 if checkin.run_intent == "easy" else 1.0))
    elif run_format == "repeat":
        lap_km = route.distance_km - 2 * (route.stem_km or 0.0)
        add("format", (W_REPEAT_PER_LAP + (W_SHORT_LAP if lap_km < SHORT_LAP_KM else 0)) * (repeat_count - 1))

    # Run from home: the streets to the start and back are part of the run, so what
    # the runner actually feels is the climb (and the parks) spread over the whole run,
    # not just the route part. A route that's mostly "getting there" isn't much of a route.
    route_hill = hill
    route_share = 1.0
    if approach > 0 and effective_distance > 0:
        route_share = clamp((effective_distance - 2 * approach) / effective_distance)
        hill = route_hill * route_share
        if route_share < MIN_ROUTE_SHARE:
            add("approach", -W_MOSTLY_APPROACH * (1 - route_share / MIN_ROUTE_SHARE),
                "Most of this run is getting to the route" if route_share < 0.3 else None)

    # how far today is from an ordinary day: -1 run-down .. 0 ordinary .. +1 fresh
    # (a little either side of ordinary counts as ordinary)
    lean = clamp((ready - FEEL_CENTER) / FEEL_WIDTH, -1, 1)
    lean = clamp((abs(lean) - FEEL_DEADZONE) / (1 - FEEL_DEADZONE)) * (1 if lean >= 0 else -1)

    # a long run: more distance means climbing adds up, so keep it gentler unless they ask for hills
    # (run type "long", or a planned distance well past their usual run)
    long_run = checkin.run_intent == "long" or (
        bool(checkin.planned_distance_km) and target >= max(LONG_RUN_KM, LONG_RUN_VS_USUAL * typical))

    # --- 5. terrain: hilliness vs. readiness, taste, recovery, goal -------
    if route.distance_km > 0:
        ideal = (5 + IDEAL_CLIMB_SPAN * ready ** IDEAL_CURVE) * FITNESS_HILL_FACTOR.get(user.fitness_level, 1.0)
        if taste.preferred_hill is not None and taste.confidence > 0:
            learned = taste.preferred_hill * (0.6 + 0.8 * ready)
            ideal = (1 - taste.confidence) * ideal + taste.confidence * learned
        ideal *= ctx.recovery.hill_tolerance * goal["hill_factor"]
        if checkin.run_intent == "easy" or ctx.rhythm.recovery_day:
            ideal = min(ideal, 8.0)                 # an easy / day-after-a-hard-effort run is a flat run
        if long_run:
            ideal = min(ideal, LONG_RUN_HILL_WANT if checkin.hills_pref == "want" else LONG_RUN_HILL_IDEAL)
        # how forgiving the fit is: tighter than before so a fresh day and an
        # ordinary day actually prefer different amounts of climbing
        # on an ordinary day their own taste leads; the further from ordinary they feel,
        # the more hilliness counts and the tighter the fit (so days pick different routes)
        w_terrain = W_TERRAIN + W_TERRAIN_EXTRA * abs(lean)
        scale = max(ideal, 15) * (TERRAIN_TIGHTNESS - TERRAIN_TIGHTEN * abs(lean))
        if hill > ideal:
            # on a tired day, climbing above the ideal costs more, sooner
            scale *= 0.5 + 0.5 * ready
        # too steep on a run-down day can cost more than the usual floor
        # flatter than ideal on a fresh day is a missed chance, not a problem: it costs less
        floor = W_TERRAIN_FLOOR - 12 * (1 - ready) if hill > ideal else W_TERRAIN_UNDER_FLOOR
        pts = clamp(w_terrain * (1 - abs(hill - ideal) / scale), floor, w_terrain)
        reason = None
        if hill < FLAT_HILL_M_PER_KM and ctx.recovery.hill_reason:
            reason = ctx.recovery.hill_reason
        elif hill < FLAT_HILL_M_PER_KM and ctx.rhythm.reason:
            reason = ctx.rhythm.reason
        elif ctx.rhythm.recovery_day:
            reason = None
        elif pts >= 8 and ready >= 0.7 and checkin.energy_score >= 7 and hill >= 20 \
                and checkin.hills_pref != "avoid":
            reason = ("Longer and hillier than your usual run, since you're feeling fresh"
                      if effective_distance >= 1.1 * typical and not checkin.planned_distance_km
                      else "You're feeling fresh, so it's a good day for some climbing")
        elif pts >= 8 and ready < ROUGH_READINESS and hill < FLAT_HILL_M_PER_KM:
            reason = ("Shorter and flatter than your usual run, since today's a rough day"
                      if effective_distance <= 0.9 * typical and not checkin.planned_distance_km
                      else "Gentle, flat route for a rough day")
        elif pts <= -5 and hill > ideal:
            reason = "Hillier than you'd want today"
        add("terrain", pts, reason)

    # how they feel today tilts the KIND of run, not just its hilliness: a fresh day leans
    # toward climbing and trails, a run-down day toward flat, even pavement.
    hillness = clamp((hill - 8) / 25)                               # 8 m/km -> 0, 33 m/km -> 1
    if long_run and checkin.hills_pref != "want":
        hillness = 0.0                       # feeling fresh doesn't mean a hilly long run
    rugged = {"trail": 1.0, "mixed": 0.5}.get(surface, 0.0)
    add("feel", W_FEEL * lean * (0.6 * hillness + 0.4 * rugged - 0.3))

    # the runner's own call on hills today outweighs anything inferred above
    if checkin.hills_pref == "avoid":
        steep = clamp((hill - 10) / 25)                    # 10 m/km -> 0, 35 m/km -> 1
        if hill < FLAT_HILL_M_PER_KM:
            add("hills", W_HILLS_PREF * 0.4, "Flat, like you asked")
        else:
            add("hills", -W_HILLS_PREF * steep,
                "Has some climbing (you asked to avoid hills)" if steep >= 0.5 else None)
    elif checkin.hills_pref == "want":
        climb = clamp((hill - 15) / 25)                    # 15 m/km -> 0, 40 m/km -> 1
        too_much = WANT_HILLS_MAX if not long_run else LONG_RUN_HILL_WANT * 1.4
        over = clamp((hill - too_much) / 25)               # past this, more climbing costs
        if climb > 0:
            add("hills", W_HILLS_PREF * (climb - 1.5 * over),
                "Plenty of climbing, like you asked" if climb >= 0.5 and over == 0 else None)
        elif hill < 10:
            add("hills", -W_HILLS_PREF * 0.5)

    # recovery day (hard effort yesterday / long streak): hills and extra length cost more
    if ctx.rhythm.recovery_day:
        steepness = clamp((hill - FLAT_HILL_M_PER_KM) / 20)
        longer = clamp(effective_distance / typical - 1)
        add("rhythm", -12 * steepness - 6 * longer)

    # --- 6. training load: long route while mileage is high ---------------
    ratio = load_ratio(user, recent)
    if ratio is not None and ratio > 1.2:
        severity = clamp((ratio - 1.2) / 0.3)                         # 1.2x -> 0, 1.5x -> 1
        length = clamp(effective_distance / typical, 0, 1.5) / 1.5
        pts = -W_OVERLOAD * severity * length
        add("overload", pts,
            "You've run more than usual this week, so keep the pace easy" if pts <= -3 else None)

    # tired legs + uneven terrain = higher trip / roll risk, so lean toward even footing
    poorly_rested = (
        (checkin.sleep_hours is not None and checkin.sleep_hours < 6)
        or (checkin.sleep_quality is not None and checkin.sleep_quality <= 2)
    )
    if poorly_rested and surface in ("trail", "mixed"):
        add("footing", -TIRED_TRAIL_PENALTY * (1.0 if surface == "trail" else 0.5),
            "You didn't sleep much, so even ground is safer than trail")

    # --- 6b. surroundings: how pleasant the route itself is --------------
    # Separate from the "scenic" request: this is a small, always-on nudge so a
    # path through a park or along the river beats a loop of plain streets.
    if route.scenic_pct is not None or route.shade is not None:
        appeal = 0.6 * (route.scenic_pct or 0.0) + 0.4 * (route.shade or 0.0)
        add("appeal", W_APPEAL * route_share * clamp((appeal - 0.15) / 0.6),
            "Runs through parks, trees or along water" if appeal >= 0.6 else None)

    # --- 6b1. a very steep stretch: barely runnable for most, brutal when tired ----
    g = route.steepest_grade
    if g is not None and g > STEEP_OK:
        scale = 0.3 if checkin.hills_pref == "want" else 1.5 if ctx.readiness < 0.5 else 1.0
        add("steep", -W_STEEP * scale * clamp((g - STEEP_OK) / (STEEP_FULL - STEEP_OK)),
            f"Has a very steep stretch ({g:.0%})" if g >= 0.15 else None)

    # --- 6b2. the shape they asked for: loop or out-and-back --------------
    if shape_pref:
        is_oab = run_format == "out_and_back"
        if (shape_pref == "out_and_back") == is_oab:
            add("shape", W_SHAPE_PREF,
                "An out-and-back, like you wanted" if is_oab else "A loop, like you wanted")

    # --- 6c. traffic and turns: busy roads, freeways, downtown, how easy to follow ----
    busy = route.busy_pct
    if busy is not None:
        add("traffic", -W_BUSY * route_share * clamp((busy - BUSY_OK) / (BUSY_FULL - BUSY_OK)),
            "Much of it runs along busy roads" if busy >= 0.35 else None)
        if busy <= 0.05 and not (route.freeway_crossings or 0):
            add("quiet", W_QUIET_BONUS * route_share, "Quiet streets and paths, away from traffic")
    if route.freeway_crossings:
        add("freeway", -min(W_FREEWAY_MAX, W_FREEWAY * route.freeway_crossings),
            "Crosses a freeway" if route.freeway_crossings == 1 else f"Crosses a freeway {route.freeway_crossings} times")
    if route.downtown_pct:
        add("downtown", -W_DOWNTOWN * clamp(route.downtown_pct / 0.5),
            "Goes through downtown" if route.downtown_pct >= 0.2 else None)
    spk, ipk = route.stops_per_km, route.intersections_per_km
    if spk is not None:
        add("stops", -W_STOPS * route_share * clamp((spk - STOPS_OK_PER_KM) / (STOPS_FULL_PER_KM - STOPS_OK_PER_KM)),
            "Lots of traffic lights" if spk >= 2.0 else None)
    if ipk is not None:
        add("stops", -W_INTERSECTIONS * route_share
            * clamp((ipk - INTERSECTIONS_OK_PER_KM) / (INTERSECTIONS_FULL_PER_KM - INTERSECTIONS_OK_PER_KM)))
    if spk is not None and ipk is not None and spk <= 0.3 and ipk <= 2.0:
        add("stops", W_FEW_STOPS * route_share, "Hardly any lights or street crossings, so you can keep moving")
    if route.unsafe_crossings:
        n = route.unsafe_crossings
        add("crossing", -min(W_UNSAFE_CROSSING_MAX, W_UNSAFE_CROSSING * n),
            "Crosses a busy road with no crosswalk or light" if n == 1
            else f"Crosses busy roads {n} times with no crosswalk or light")
    long_run = effective_distance >= LONG_RUN_KM
    shape_scale = LONG_RUN_SHAPE_SCALE if long_run else 1.0
    tpk = route.turns_per_km
    if tpk is not None:
        if tpk <= FEW_TURNS_PER_KM:
            add("turns", W_FEW_TURNS * route_share, "Few turns, so it's easy to follow")
        else:
            add("turns", -W_TURNS * shape_scale * route_share
                * clamp((tpk - TURNS_OK_PER_KM) / (TURNS_FULL_PER_KM - TURNS_OK_PER_KM)),
                "Lots of turns to keep track of" if tpk >= 4.0 else None)

    # shape: side trips, and loops that run back alongside themselves (when run as the loop:
    # an out-and-back runs back over itself by design)
    if route.jogs:
        add("layout", -min(W_JOG_MAX, W_JOG * route.jogs) * shape_scale * route_share,
            "Has a short dead-end dash or detour partway round" if route.jogs == 1
            else f"Has {route.jogs} short dead-end dashes or detours partway round")
    ns = route.near_self
    if ns is not None and run_format != "out_and_back":
        if ns > NEAR_SELF_OK:
            add("layout", -W_DOUBLE_BACK * shape_scale * route_share
                * clamp((ns - NEAR_SELF_OK) / (NEAR_SELF_FULL - NEAR_SELF_OK)),
                "Runs back alongside itself: a long out-and-back stretch or a parallel street"
                if ns >= 0.6 else None)
        elif ns <= 0.10 and not route.jogs:
            add("layout", W_OPEN_LOOP * route_share, "A big, open loop: no doubling back")
            if long_run and (tpk is None or tpk <= TURNS_OK_PER_KM) and run_format == "single":
                add("layout", W_BIG_LOOP, "One big loop on a few long roads")

    # --- 7. proximity to home ---------------------------------------------
    if None not in (user.home_lat, user.home_lon, route.start_lat, route.start_lon):
        d = haversine_km(user.home_lat, user.home_lon, route.start_lat, route.start_lon)
        radius = checkin.willing_to_drive_km or DEFAULT_RADIUS_KM
        # close-to-home matters most on a tired day; on a fresh day they're up for going farther
        near_weight = W_PROXIMITY * (1.1 - 0.3 * ctx.readiness)
        add("proximity", near_weight * clamp(1 - d / radius),
            "Starts close to home" if d < 1.0 else None)

    # --- 8. history: novelty and past ratings -----------------------------
    novelty = W_NOVELTY if days_since is None else W_NOVELTY * clamp(days_since / 30)
    # a great day is the day for somewhere new
    great = clamp((ctx.readiness - GREAT_READINESS + 0.1) / 0.2)
    add("novelty", novelty * goal["novelty_weight"] * (1 + GREAT_NOVELTY_BOOST * great))
    # already shown for another check-in this week (and not run): give other routes a turn
    shown_ago = recent.shown_days_ago_by_route_id.get(route.id)
    if shown_ago is not None:
        add("seen", -W_SEEN * (1.0 if shown_ago <= 3 else 0.5))

    avg_rating = recent.avg_rating_by_route_id.get(route.id)
    if avg_rating is not None:
        add("rating", (avg_rating - 3) * W_RATING_PER_STAR,
            "You've rated this route highly before" if avg_rating >= 4 else None)

    # --- 9. conditions: heat, air quality, wind, mud, daylight -------------
    cond = checkin.conditions
    if cond is not None:
        run_minutes = effective_distance * ctx.pace_min_km + hill * effective_distance * 0.05
        length = clamp(run_minutes / 90)          # 0 for a short jog, 1 at 90+ minutes
        steepness = clamp(hill / 40)              # climbing works harder in heat

        feels = getattr(cond, "feels_like_f", None)
        if feels is None:
            feels = getattr(cond, "temp_f", None)
        if feels is not None and feels > HEAT_START_F:
            heat = clamp((feels - HEAT_START_F) / (HEAT_SEVERE_F - HEAT_START_F))
            pts = -W_HEAT_MAX * heat * (0.3 + 0.7 * length) * (1 + 0.5 * steepness) / 1.5
            shade = getattr(route, "shade", None)
            if shade:
                pts *= 1 - SHADE_HEAT_RELIEF * shade        # trees take the edge off
                if shade >= 0.35:
                    add("shade", W_SHADE * heat * shade,
                        "Shady route for a hot day" if heat * shade >= 0.3 else None)
            reason = None
            if pts <= -4:
                reason = (f"It'll feel like {feels:.0f}°F, so shorter and flatter is the better call"
                          if heat < 1 else f"It'll feel like {feels:.0f}°F, which is dangerous. Keep it short or go early")
            add("heat", pts, reason)

        uv = getattr(cond, "uv_index", None)
        shade = getattr(route, "shade", None) or 0.0
        if uv is not None and uv >= UV_HIGH:
            # trees block the sun: shade cuts the long-run penalty and earns a small boost
            if run_minutes > 45:
                add("heat", -W_UV * clamp((run_minutes - 45) / 45) * (1 - shade))
            if shade >= 0.35 and not (cond.minutes_until_sunset is not None and cond.minutes_until_sunset <= 0):
                level = clamp((uv - UV_HIGH + 1) / 3)          # UV 8 -> 1/3, 10+ -> full
                add("shade", W_UV_SHADE * level * shade,
                    f"Shady route, and UV is very high today ({uv:.0f})" if shade >= 0.5 else None)

        wind = getattr(cond, "wind_mph", None)
        if wind is not None and wind >= WIND_STRONG_MPH and (hill >= 20 or surface == "trail"):
            add("wind", -W_WIND * clamp((wind - WIND_STRONG_MPH) / 15 + 0.3),
                f"It's windy ({wind:.0f} mph), so exposed ridges will be rough" if wind >= 25 else None)

        aqi = getattr(cond, "us_aqi", None)
        if aqi is not None and aqi > AQI_START:
            bad = clamp((aqi - AQI_START) / (AQI_SEVERE - AQI_START))
            pts = -W_AIR_MAX * bad * (0.35 + 0.65 * clamp(run_minutes / 60))
            add("air", pts,
                f"Air quality is poor (AQI {aqi:.0f}), so keep it short and easy" if pts <= -3 else None)

        rain = (getattr(cond, "rain_last_48h_mm", 0) or 0) + (getattr(cond, "rain_expected_mm", 0) or 0)
        rain_coming = (getattr(cond, "rain_expected_mm", 0) or 0) >= 1 \
            or (getattr(cond, "rain_chance_pct", None) or 0) >= 60
        if (rain >= RAIN_MUDDY_MM or rain_coming) and surface in ("trail", "mixed"):
            add("mud", -W_MUD * (1.0 if surface == "trail" else 0.5),
                "Rain is likely during your run, so trails may get muddy and slick" if rain_coming
                else "It rained recently, so trails may be muddy and slick")
        # roads too: a steep descent on wet pavement is slick (RJ's hill route after rain)
        steep_down = (route.steepest_grade or 0) >= 0.10 or hill >= 25
        if rain >= RAIN_MUDDY_MM and surface not in ("trail", "mixed") and steep_down:
            add("wet", -W_MUD * 0.4, "It rained recently, so the steep downhill may be slick")

        until_sunset = getattr(cond, "minutes_until_sunset", None)
        if until_sunset is not None and run_minutes > until_sunset - 10:
            dark = clamp((run_minutes - until_sunset + 10) / 30)
            if surface in ("trail", "mixed"):
                add("daylight", -W_DARK_TRAIL * dark, "You'd finish after sunset, and these trails aren't lit")
            else:
                add("daylight", -W_DARK_ROAD * dark)

    # --- 10. mood and what the run is for ----------------------------------
    never_run = days_since is None
    familiar = days_since is not None and days_since <= 60
    liked = avg_rating is not None and avg_rating >= 4
    # hills they've ruled out (avoid, or a low climb range) never earn a mood bonus
    rng = parse_climb_range(getattr(checkin, "climb_range", None))
    hills_ok = checkin.hills_pref != "avoid" and not (rng and rng[1] < 1e9 and rng[1] / max(effective_distance * 0.621371, 0.5) < 100)
    hilly = hill >= 20 and hills_ok
    soft = surface in ("trail", "mixed")
    home_km = None
    if None not in (user.home_lat, user.home_lon, route.start_lat, route.start_lon):
        home_km = haversine_km(user.home_lat, user.home_lon, route.start_lat, route.start_lon)

    mood = checkin.mood
    if mood == "stressed":
        pts = (0.6 if route.scenic else 0) + (0.4 if soft else 0) - (0.6 if route.difficulty == "hard" else 0)
        add("mood", W_MOOD * pts,
            "Scenic and away from traffic, good for clearing your head" if pts >= 0.6 else None)
    elif mood == "flat":
        pts = (0.5 if route.scenic else 0) + (0.4 if never_run or (days_since or 0) > 30 else 0) \
            - (0.5 if route.difficulty == "hard" else 0)
        add("mood", W_MOOD * pts, "Something a little different to get you going" if pts >= 0.5 else None)
    elif mood == "good":
        add("mood", W_MOOD * (0.4 if hilly else 0))
    elif mood in ("pumped", "restless"):  # "restless" is the old name for pumped
        new_ground = never_run or (days_since or 0) > 30
        pts = (0.6 if new_ground else 0) + (0.5 if hilly else 0)
        why = None
        if new_ground and hilly:
            why = "New ground and some climbing for a day you're itching to go"
        elif new_ground:
            why = "New ground for a day you're itching to go"
        add("mood", W_MOOD * pts, why)
    elif mood == "low":
        # comfort over novelty: familiar and well-liked counts double, new ground counts against
        pts = (1.0 if familiar else 0) + (0.5 if liked else 0) \
            + (0.5 if home_km is not None and home_km < 2 else 0) \
            - (0.4 if never_run else 0) - (1.5 if route.difficulty == "hard" else 0)
        add("mood", W_MOOD * pts, "Familiar and close to home for a low day" if pts >= 1.0 else None)

    intent = checkin.run_intent
    if intent == "easy":
        # any climbing counts against an easy day, flat counts for it
        flat = clamp(1 - hill / FLAT_HILL_M_PER_KM)
        add("intent", W_INTENT * (0.8 * flat - clamp((hill - 5) / 20)) - (4 if route.difficulty == "hard" else 0),
            "Flat and easy, like you wanted" if hill < 8 else None)
    elif intent == "workout":
        # a pace workout (tempo, intervals): flat, even footing, few turns to break stride
        even = 1.0 if surface in ("pavement", "track") else 0.3 if surface == "mixed" else -0.6
        flat = clamp(1 - hill / 20)
        simple = 0.5 if route.turns_per_km is None else clamp(1 - (route.turns_per_km - 1) / 4)
        add("intent", W_INTENT * (0.45 * even + 0.35 * flat + 0.2 * simple) + (3 if surface == "track" else 0),
            "Flat, even and few turns: good for holding a pace" if even >= 1 and flat >= 0.6 else None)
    elif intent == "long":
        add("intent", W_INTENT * (0.3 if route.scenic else 0))
    elif intent == "explore":
        add("intent", W_INTENT * (1.2 if never_run else 0.5 if (days_since or 0) > 60 else -0.3),
            "A route you've never run" if never_run else None)

    # difficulty of the run as actually run: an out-and-back or 3 laps
    # doubles / triples both the distance and the climbing
    run_gain = route_hill * max(0.0, effective_distance - 2 * approach)   # the streets to the start are counted flat
    run_difficulty = classify_difficulty(effective_distance, run_gain)
    # low mental energy: a Hard *climbing* run is a hard sell today. A run that's Hard only
    # because of the distance they chose isn't penalised (every option at that length is).
    if checkin.energy_score <= LOW_ENERGY and run_difficulty == "hard" \
            and not long_but_gentle(effective_distance, run_gain):
        add("energy", -W_LOW_ENERGY_HARD * (LOW_ENERGY + 1 - checkin.energy_score) / (LOW_ENERGY + 1),
            "A tough run for a low-energy day")

    # estimated time: their pace, plus ~5 min per 100 m of climbing
    minutes = effective_distance * ctx.pace_min_km + run_gain * 0.05

    score = round(BASE_SCORE + sum(parts.values()), 1)
    return ScoredRoute(
        route=route,
        score=score,
        reasons=reasons,
        run_format=run_format,
        repeat_count=repeat_count,
        effective_distance_km=effective_distance,
        distance_matched=distance_matched,
        distance_fit=distance_fit,
        distance_note=distance_note,
        distance_error_km=err if checkin.planned_distance_km else 0.0,
        target_km=target,
        target_explicit=bool(checkin.planned_distance_km),
        days_since_last_run=days_since,
        avg_rating=avg_rating,
        breakdown={k: round(v, 1) for k, v in parts.items()},
        base_score=score,
        estimated_minutes=round(minutes),
        run_gain_m=round(run_gain, 1),
        approach_km=round(approach, 2),
        turnaround_km=round(turnaround, 3) if turnaround else None,
        perfect_points=perfect_points(checkin),
        difficulty=run_difficulty,
    )

NEVER_RUN_DAYS = 10_000


def rank_key(s: ScoredRoute):
    """Sort key for ranking. Score decides first; equal scores are broken by:
      1. closest to the planned distance
      2. least recently run (never-run routes first) - keeps suggestions fresh
      3. highest past rating
      4. route id - so identical inputs always give identical order
    Score is rounded to 0.1 so float noise (e.g. 104.9999 vs 105.0) counts as a tie.
    Use with sort(key=rank_key) - ascending, best first."""
    days = s.days_since_last_run if s.days_since_last_run is not None else NEVER_RUN_DAYS
    rating = s.avg_rating if s.avg_rating is not None else 0.0
    return (
        -round(s.score, 1),
        round(s.distance_error_km, 2),
        -days,
        -rating,
        s.route.id,
    )


def path_overlap(a: RouteCandidate, b: RouteCandidate) -> float:
    """Share of the shorter route's path that runs on the same streets as the other
    (0..1, by ~150 m grid squares). 0 when either path is unknown."""
    if not a.cells or not b.cells:
        return 0.0
    return len(a.cells & b.cells) / min(len(a.cells), len(b.cells))


def looks_alike(a: ScoredRoute, b: ScoredRoute) -> bool:
    """Two picks a runner would see as the same run: same name family, or mostly the same streets."""
    return route_family(a.route.name) == route_family(b.route.name) \
        or path_overlap(a.route, b.route) >= LOOKALIKE_OVERLAP


def similarity(a: ScoredRoute, b: ScoredRoute, count_surface: bool = True) -> float:
    """0 (nothing alike) .. 1 (basically the same run)."""
    sim = 0.0
    # running on the same streets is what makes two picks feel the same
    sim += 0.6 * path_overlap(a.route, b.route)
    if count_surface and a.route.surface_type == b.route.surface_type:
        sim += 0.35
    # same length (within 5%) adds to "same run"; it no longer rewards picks
    # for being very different lengths, which pulled in 2 mi and 10 mi options
    da, db = a.effective_distance_km, b.effective_distance_km
    if max(da, db) > 0 and abs(da - db) <= 0.05 * max(da, db):
        sim += 0.25
    if None not in (a.route.start_lat, a.route.start_lon, b.route.start_lat, b.route.start_lon):
        if haversine_km(a.route.start_lat, a.route.start_lon,
                        b.route.start_lat, b.route.start_lon) <= 1.5:
            sim += 0.40
    # same family of generated loops ("Oxy Loop via A St" / "Oxy Loop via B St")
    if route_family(a.route.name) == route_family(b.route.name):
        sim += 0.30
    return min(sim, 1.0)


def long_but_gentle(distance_km: float, climb_m: float) -> bool:
    """Rated Hard only because of length: flat enough that it isn't a hard effort per mile."""
    return bool(distance_km) and (climb_m or 0) / distance_km < LONG_GENTLE_M_PER_KM \
        and classify_difficulty(distance_km, climb_m) == "hard"


GENERATED_LEN = re.compile(r"\s+-\s+\d+(\.\d+)?\s*km\b")


def route_family(name: str) -> str:
    """'Oxy Loop via Avenue 53' -> 'oxy loop'; 'Los Feliz North Loop (5.0 mi)' -> 'los feliz north loop';
    'Occidental College road loop - 8 km south' -> 'occidental college road loop south' (the card
    shows both 5 km and 8 km versions as 'Occidental College South Loop')."""
    n = GENERATED_LEN.sub("", (name or "").lower())
    for sep in (" via ", " (", " & back", " to "):
        n = n.split(sep)[0]
    return " ".join(n.split())


# Distance is a band, not just a score: routes far from the target only show
# up when there aren't enough within it. (Inferred targets get a wider band.)
# A distance they typed is a hard limit (round 3 testers got 5 mi picks for a 10 mi
# plan): the band matches the "match" tolerance and loosens only a little.
DISTANCE_BAND_EXPLICIT = (1 - DIST_TOL_UNDER, 1 + DIST_TOL_OVER)    # 0.88 .. 1.18
DISTANCE_BAND_INFERRED = (0.60, 1.50)
WIDEN_EXPLICIT = (1.0, 1.08)          # at most ~0.81 .. 1.27 of the plan
WIDEN_INFERRED = (1.0, 1.25, 1.6)


def in_distance_band(scored: List[ScoredRoute], top_n: int) -> List[ScoredRoute]:
    def ok(s, band):
        lo, hi = band
        return s.target_km <= 0 or lo * s.target_km <= s.effective_distance_km <= hi * s.target_km
    explicit = any(s.target_explicit for s in scored)
    kept: List[ScoredRoute] = []
    for widen in (WIDEN_EXPLICIT if explicit else WIDEN_INFERRED):   # loosen step by step if the area is thin
        kept = []
        for s in scored:
            lo, hi = DISTANCE_BAND_EXPLICIT if s.target_explicit else DISTANCE_BAND_INFERRED
            if ok(s, (lo / widen, hi * widen)):
                kept.append(s)
        if len(kept) >= top_n:
            return kept
    if not explicit:
        return scored
    # still not enough with a planned distance: fill with the routes CLOSEST to it,
    # not the best-scoring ones that happen to be way off
    inside = {id(s) for s in kept}
    rest = sorted((s for s in scored if id(s) not in inside), key=lambda s: s.distance_error_km)
    return kept + rest[:top_n - len(kept)]


def diversify(scored: List[ScoredRoute], top_n: int,
              surface_requested: bool = False) -> List[ScoredRoute]:
    """Greedy pick (maximal marginal relevance): each next pick is the best
    remaining route after a penalty for resembling routes already picked.
    Stops the top 3 from being e.g. the same loop run north vs. south.
    Uses base_score, so re-running it (main.py merges real + combined
    routes) never stacks penalties. When the runner asked for a surface,
    sharing that surface isn't counted as "too similar"."""
    pool = sorted(in_distance_band(scored, top_n), key=lambda s: (-s.base_score,) + rank_key(s)[1:])
    picked: List[ScoredRoute] = []
    while pool and len(picked) < top_n:
        best = None
        # never two versions of the same run in the picks (same name, or mostly the same
        # streets, e.g. a loop and a combined route built on it), unless nothing else is left
        fresh = [s for s in pool if not any(looks_alike(s, p) for p in picked)] or pool
        for s in fresh:
            sim = max((similarity(s, p, not surface_requested) for p in picked), default=0.0)
            adjusted = s.base_score - W_VARIETY * sim
            key = (-round(adjusted, 1),) + rank_key(s)[1:]
            if best is None or key < best[0]:
                best = (key, s, adjusted, sim)
        _, s, adjusted, sim = best
        pool.remove(s)
        breakdown = {k: v for k, v in s.breakdown.items() if k != "variety"}
        if sim > 0:
            breakdown["variety"] = round(-W_VARIETY * sim, 1)
        picked.append(replace(s, score=round(adjusted, 1), breakdown=breakdown))
    return picked


def recommend(
    user: UserProfile,
    checkin: DailyCheckin,
    recent: RecentRuns,
    candidates: List[RouteCandidate],
    top_n: int = 3,
    gate: bool = True,
) -> List[ScoredRoute]:
    """gate=False skips the fitness-level difficulty limit (last resort, to still show 3)."""
    ctx, checkin = prepare_context(user, checkin, recent)
    surfaces = {c.surface_type for c in candidates if c.surface_type in SURFACE_STRAIN or c.surface_type == "track"}
    if surfaces:
        ctx.sore_baseline = min(surface_strain(s, checkin.sore_body_parts)[0] for s in surfaces)
    scored = [score_route(r, user, checkin, recent, ctx) for r in candidates]
    # gate on the difficulty of the run as it would actually be run
    allowed = [s for s in scored if passes_difficulty_gate(s.difficulty, user)] if gate else list(scored)
    # never fewer than top_n because of the gate: add the easiest of the rest
    if len(allowed) < top_n:
        rest = sorted((s for s in scored if s not in allowed), key=lambda s: DIFFICULTY_RANK[s.difficulty])
        allowed += rest[:top_n - len(allowed)]
    scored = allowed
    scored = limit_places(scored, checkin.avoid_places, top_n)
    scored = limit_hills(scored, checkin.hills_pref, top_n)
    scored = limit_rough_day(scored, ctx.readiness, checkin.hills_pref, top_n)
    scored = limit_safe_crossings(scored, top_n)
    scored = limit_quiet(scored, getattr(checkin, "quiet_streets", False), top_n)
    scored = limit_shape(scored, getattr(checkin, "shape_pref", None), top_n)
    scored = limit_climb(scored, getattr(checkin, "climb_range", None), top_n)
    scored = fit_time_limit(scored, checkin.available_minutes, top_n)
    scored = limit_usual_spots(scored, getattr(user, "usual_spots", None) or [], top_n)
    # Always rank every eligible route and return the best top_n, even if
    # none is a great distance match, so the user always sees options.
    return diversify(scored, top_n, surface_requested=bool(checkin.surface_preference))


def run_climb_rate(s: ScoredRoute) -> float:
    """m of climbing per km of the run as it's run (laps and the run to the start included)."""
    return (s.run_gain_m or 0.0) / s.effective_distance_km if s.effective_distance_km else 0.0


def limit_rough_day(scored: List[ScoredRoute], ready: float, hills_pref: Optional[str],
                    top_n: int) -> List[ScoredRoute]:
    """A rough day: gentle routes only, like an automatic "avoid hills" (unless they asked for
    hills). Drop runs climbing more than ROUGH_MAX_M_PER_KM when enough gentle ones are left;
    otherwise keep the gentlest of the rest to make up the picks."""
    if ready >= ROUGH_READINESS or hills_pref == "want":
        return scored
    gentle = [s for s in scored if run_climb_rate(s) <= ROUGH_MAX_M_PER_KM]
    if len(gentle) >= top_n:
        return gentle
    rest = sorted((s for s in scored if s not in gentle), key=run_climb_rate)
    return gentle + rest[:top_n - len(gentle)]


def in_spot(r: RouteCandidate, spot: dict) -> bool:
    """Is this route in one of their usual places (start inside it, or named after it)?"""
    name = re.sub(r"( beach)? (loop|path)$", "", spot["label"].lower())
    if name and name in (r.name or "").lower():
        return True
    return r.start_lat is not None and \
        haversine_km(spot["lat"], spot["lon"], r.start_lat, r.start_lon) <= spot["radius_km"]


def limit_usual_spots(scored: List[ScoredRoute], spots: List[dict], top_n: int) -> List[ScoredRoute]:
    """At most one pick from each place they usually run, so three picks aren't three versions
    of their regular spot. Kept only if there are enough other routes to fill the picks."""
    if not spots:
        return scored
    seen, out, held = set(), [], []
    for s in sorted(scored, key=lambda s: -s.score):
        sp = next((sp["key"] for sp in spots if in_spot(s.route, sp)), None)
        if sp and sp in seen:
            held.append(s)
            continue
        if sp:
            seen.add(sp)
        out.append(s)
    return out if len(out) >= top_n else out + held[:top_n - len(out)]


def in_place(r: RouteCandidate, place: str) -> bool:
    """Is this route in a place they named (by its name, or its start inside the place)?"""
    from app.scoring.note_places import place_circle
    if place in (r.name or "").lower():
        return True
    lat, lon, radius = place_circle(place)
    return r.start_lat is not None and haversine_km(lat, lon, r.start_lat, r.start_lon) <= radius


def limit_places(scored: List[ScoredRoute], avoid: List[str], top_n: int) -> List[ScoredRoute]:
    """Their note said to stay away from somewhere ("I hate Glendale"): a limit, like the other
    check-in choices. Drop routes there; if too few are left, keep the best of them (and say so)."""
    if not avoid:
        return scored
    out = [s for s in scored if not any(in_place(s.route, p) for p in avoid)]
    names = " or ".join(p.title() for p in avoid)
    for s in out:
        s.reasons.append(f"Stays out of {names}, like your note said")
    if len(out) >= top_n:
        return out
    rest = sorted((s for s in scored if s not in out), key=lambda s: -s.score)[:top_n - len(out)]
    for s in rest:
        s.reasons.insert(0, f"In {names}, which your note said to avoid: not enough other routes nearby")
    return out + rest


def limit_hills(scored: List[ScoredRoute], hills_pref: Optional[str], top_n: int) -> List[ScoredRoute]:
    """They said avoid hills: that's a limit, not a nudge. Drop runs climbing more than
    AVOID_HILLS_MAX_M_PER_KM; if too few are left, fill with the flattest of the rest."""
    if hills_pref != "avoid":
        return scored
    flat = [s for s in scored if run_climb_rate(s) <= AVOID_HILLS_MAX_M_PER_KM]
    if len(flat) >= top_n:
        return flat
    rest = sorted((s for s in scored if s not in flat), key=run_climb_rate)
    return flat + rest[:top_n - len(flat)]


# total climb range (feet) the runner picks at check-in with a min-max slider: a hard
# limit, like "avoid hills". Sent as "LO_HI" (e.g. "200_900") or "LO_max" for no top.
# The old fixed buckets still parse, for check-ins saved before the slider.
CLIMB_RANGES_FT = {"under300": (0, 300), "300_700": (300, 700), "700_1200": (700, 1200), "over1200": (1200, 1e9)}
CLIMB_RANGE_RE = re.compile(r"^(\d{1,5})_(\d{1,5}|max)$")


def parse_climb_range(value: Optional[str]) -> Optional[Tuple[float, float]]:
    """(min_ft, max_ft) or None for "any climb"."""
    if not value:
        return None
    if value in CLIMB_RANGES_FT:
        return CLIMB_RANGES_FT[value]
    m = CLIMB_RANGE_RE.match(value)
    if not m:
        return None
    lo = float(m.group(1))
    hi = 1e9 if m.group(2) == "max" else float(m.group(2))
    if hi < lo:
        lo, hi = hi, lo
    if lo <= 0 and hi >= 1e9:
        return None
    return lo, hi
CLIMB_SLACK_FT = 40           # a few feet either side still counts (DEM noise)
OUTSIDE_CLIMB = "Outside your climb range"


def run_climb_ft(s: ScoredRoute) -> float:
    return (s.run_gain_m or 0.0) * 3.28084


def limit_climb(scored: List[ScoredRoute], climb_range: Optional[str], top_n: int) -> List[ScoredRoute]:
    """They picked a total climb (e.g. 700-1,200 ft): only runs in that range. If too few,
    fill with the runs closest to it and say so on the card."""
    rng = parse_climb_range(climb_range)
    if not rng:
        return scored
    lo, hi = rng[0] - CLIMB_SLACK_FT, rng[1] + CLIMB_SLACK_FT
    ok = [s for s in scored if lo <= run_climb_ft(s) <= hi]
    if len(ok) >= top_n:
        return ok

    def off(s):
        ft = run_climb_ft(s)
        return lo - ft if ft < lo else ft - hi
    rest = sorted((s for s in scored if s not in ok), key=off)
    extra = rest[:top_n - len(ok)]
    for s in extra:
        s.reasons.insert(0, f"{OUTSIDE_CLIMB}: about {run_climb_ft(s):,.0f} ft, one of the closest nearby")
    return ok + extra


def limit_shape(scored: List[ScoredRoute], shape_pref: Optional[str], top_n: int) -> List[ScoredRoute]:
    """They picked loop or out-and-back: show that shape. If too few routes can be run
    that way, fill with the best of the rest."""
    if not shape_pref:
        return scored
    want_oab = shape_pref == "out_and_back"
    ok = [s for s in scored if (s.run_format == "out_and_back") == want_oab]
    if len(ok) >= top_n:
        return ok
    rest = sorted((s for s in scored if s not in ok), key=lambda s: -s.score)
    return ok + rest[:top_n - len(ok)]


def is_quiet(r: RouteCandidate) -> bool:
    """Side streets and paths: little busy road, no freeway crossing, not downtown.
    A route we haven't measured yet counts as quiet (can't tell)."""
    return ((r.busy_pct or 0.0) <= QUIET_MAX_BUSY and not (r.freeway_crossings or 0)
            and (r.downtown_pct or 0.0) < QUIET_MAX_DOWNTOWN and not (r.unsafe_crossings or 0))


def busyness(r: RouteCandidate) -> float:
    return (r.busy_pct or 0.0) + 0.15 * (r.freeway_crossings or 0) + (r.downtown_pct or 0.0)


UNSAFE_FILL_NOTE = "Few routes nearby avoid it: one busy-road crossing here has no crosswalk or light, so cross carefully"


def limit_safe_crossings(scored: List[ScoredRoute], top_n: int) -> List[ScoredRoute]:
    """Crossing a busy road needs a crosswalk, light or stop sign: always a limit, not a
    nudge. Drop routes that cross one without; if too few are left, fill with the ones
    that have the fewest such crossings (and say so on the card)."""
    ok = [s for s in scored if not (s.route.unsafe_crossings or 0)]
    if len(ok) >= top_n:
        return ok
    rest = sorted((s for s in scored if s not in ok), key=lambda s: (s.route.unsafe_crossings, -s.score))
    extra = rest[:top_n - len(ok)]
    for s in extra:
        s.reasons.insert(0, UNSAFE_FILL_NOTE)
    return ok + extra


def limit_quiet(scored: List[ScoredRoute], quiet: bool, top_n: int) -> List[ScoredRoute]:
    """They asked for quiet side streets only: a limit, not a nudge. Drop busy routes;
    if too few are left, fill with the quietest of the rest (and say so)."""
    if not quiet:
        return scored
    ok = [s for s in scored if is_quiet(s.route)]
    if len(ok) >= top_n:
        return ok
    rest = sorted((s for s in scored if s not in ok), key=lambda s: busyness(s.route))
    extra = rest[:top_n - len(ok)]
    for s in extra:
        s.reasons.insert(0, "Not many quiet routes nearby - this is one of the calmest")
    return ok + extra


def fit_time_limit(scored: List[ScoredRoute], minutes: Optional[float], top_n: int) -> List[ScoredRoute]:
    """They said how long they have: that's a limit, not a wish. Drop runs that take
    much longer. If too few fit, fill with the quickest of the rest (and say so)."""
    if not minutes:
        return scored
    limit = minutes * TIME_SLACK + 3
    fits = [s for s in scored if (s.estimated_minutes or 0) <= limit]
    if len(fits) >= top_n:
        return fits
    rest = sorted((s for s in scored if (s.estimated_minutes or 0) > limit), key=lambda s: s.estimated_minutes or 0)
    extra = rest[:top_n - len(fits)]
    for s in extra:
        s.reasons.insert(0, f"Nothing nearby fits in {minutes:.0f} minutes - this is one of the quickest")
    return fits + extra


def prepare_context(user: UserProfile, checkin: DailyCheckin, recent: RecentRuns):
    """Runner context for today, with the run's purpose and any time budget
    folded in. Returns (ctx, checkin) - the check-in may gain a distance."""
    ctx = build_personal_context(user, checkin, recent)
    # what the run is for shifts the target length when they didn't set one
    if checkin.run_intent == "long":
        ctx = replace(ctx, long_run_factor=max(1.5, ctx.long_run_factor), long_run_reason="Longer route for your long run")
    elif checkin.run_intent == "easy":
        ctx = replace(ctx, long_run_factor=0.8, long_run_reason=None)
    elif checkin.run_intent == "workout":
        ctx = replace(ctx, long_run_factor=1.0, long_run_reason=None)
    # "I have 40 minutes" -> a distance target at their usual pace (with a
    # little slack for stoplights and warm-up)
    if not checkin.planned_distance_km and checkin.available_minutes:
        checkin = replace(checkin, planned_distance_km=round(
            checkin.available_minutes * 0.9 / ctx.pace_min_km, 2))
    # hot out: aim shorter, whether they gave a distance or not
    cut, feels = heat_distance_factor(checkin.conditions)
    if cut < 1:
        ctx = replace(ctx, heat_cut=cut, heat_feels_f=feels)
        if checkin.planned_distance_km:
            checkin = replace(checkin, planned_distance_km=round(checkin.planned_distance_km * cut, 2))
        else:
            ctx = replace(ctx, long_run_factor=ctx.long_run_factor * cut)
    return ctx, checkin


def heat_distance_factor(conditions) -> tuple:
    """(multiplier for today's target distance, feels-like °F). 1.0 when it isn't hot."""
    if conditions is None:
        return 1.0, None
    feels = getattr(conditions, "feels_like_f", None)
    if feels is None:
        feels = getattr(conditions, "temp_f", None)
    if feels is None or feels <= HEAT_CUT_START_F:
        return 1.0, feels
    frac = min(1.0, (feels - HEAT_CUT_START_F) / (HEAT_CUT_FULL_F - HEAT_CUT_START_F))
    return round(1 - HEAT_CUT_MAX * frac, 3), feels


def target_km(ctx: PersonalContext, checkin: DailyCheckin) -> float:
    """The distance this runner should aim for today (their own or inferred)."""
    if checkin.planned_distance_km:
        return checkin.planned_distance_km
    # rough day ~0.8x their usual run, ordinary ~1x, great day ~1.2x
    return ctx.typical_km * (0.62 + 0.62 * ctx.readiness) * ctx.long_run_factor
