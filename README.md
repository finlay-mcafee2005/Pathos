<p align="center">
  <img src="frontend/public/pathos-logo.png" alt="Pathos" width="96" />
</p>

<h1 align="center">Pathos</h1>

<p align="center"><b>Running routes picked for how you feel today.</b></p>

<p align="center">
  <a href="https://pathosrun.com"><b>Try it at pathosrun.com →</b></a>
</p>

---

Most route apps answer *"where can I run?"* Pathos answers *"where should I run **today**?"*

Each day you do a quick check-in (energy, sleep, mood, sore spots, how far you want to go and how far you'll travel). Pathos then ranks about 1,070 real routes around Los Angeles, Glendale and Pasadena for that day, and explains why each one fits.

## Features

- **Daily check-in.** Energy, sleep, mood and run intent (easy, workout, long, explore). A tap-to-select body map marks sore muscles. Includes a "Same as yesterday" shortcut.
- **Personalized recommendations.** Ranked picks with a match score and plain-language reasons, such as "Close match to your planned distance."
- **Travel-aware.** Routes stay within the distance you're willing to travel, with closer starts preferred.
- **Conditions.** Heat, UV, wind and air quality at your planned run time shape the picks.
- **Turn-by-turn Follow view.** Cues for running the route, plus GPX export.
- **Run together.** Friends check in separately and get one shared route that works for everyone. Picks are ranked by the least-ready runner, and faster runners get optional extra laps.
- **Run clubs.** Local club sessions in the coming week are ranked by how well they match your pace and readiness.
- **Run log and stats.** Log runs by hand or import GPX/TCX/FIT files from a watch. Includes weekly mileage, streaks and surface mix.
- **Feedback loop.** After a run, Pathos asks whether the pick fit. Answers are logged so the recommender can be evaluated.

## How the recommender works

Pathos uses a transparent, rules-based scoring engine rather than a black-box model, so every recommendation can be explained.

1. **Candidates.** PostGIS finds visible routes that start within your travel radius.
2. **Readiness.** Your check-in, recent training load and usual pace combine into a readiness level and target distance.
3. **Scoring.** Each route starts at a base score, then gains or loses points for:
   - distance fit
   - terrain and hills versus readiness
   - surface strain on sore or injured areas
   - travel distance
   - scenery and novelty
   - weather
   - your past ratings and surface preferences
4. **Diversity.** Near-duplicate routes are pushed down so the top picks offer real choices.
5. **Group picks.** Routes are scored for each member and combined as half the average fit plus half the lowest member's fit, so no one gets stuck on a route that's wrong for them.

The engine lives in [`backend/app/scoring/`](backend/app/scoring). `scripts/test_scoring.py` runs a quick check without a database.

## Tech stack

| Layer | Tools |
|---|---|
| Frontend | React, TypeScript, Vite, React Leaflet |
| Backend | Python, FastAPI, SQLModel |
| Database | PostgreSQL + PostGIS |
| Routing & data | OSRM (foot profile), OpenStreetMap, Open-Meteo (weather and air quality), Nominatim (geocoding), Meta & WRI Global Canopy Height (route shade, CC BY 4.0) |
| Hosting | Vercel (frontend), Render (API), Supabase (database) |

## Project structure

```
backend/
  app/
    main.py            API endpoints
    auth.py            password hashing and login tokens
    models.py          database tables
    scoring/           recommendation engine
    directions.py      turn-by-turn cues via OSRM
    conditions.py      weather and air quality
  scripts/             route generation, naming, elevation and data cleanup
frontend/
  src/pages/           check-in, recommendations, run together, stats, ...
  src/components/      nav bar, body map, shared UI
```

## Running it locally

**Requirements:** Python 3.10+, Node.js 20+ with npm, Git and Docker. Python packages are pinned in `backend/requirements.txt` and JavaScript packages in `frontend/package-lock.json`.

**1. Database**

```bash
docker run -d --name run-recommender-db -p 5432:5432 \
  -e POSTGRES_PASSWORD=devpassword -e POSTGRES_DB=run_recommender \
  postgis/postgis:16-3.4
```

**2. Backend and route catalog**

```bash
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python scripts/create_tables.py
docker exec -i run-recommender-db psql -U postgres -d run_recommender < ../data/routes.sql
uvicorn app.main:app --reload
```

The load should end with `COPY 1648` (1,070 visible routes plus 578 hidden ones). The API runs at `http://127.0.0.1:8000`, with interactive docs at `/docs`.

**3. Frontend**

```bash
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173`, sign up with a start address in Northeast Los Angeles, and complete a check-in.

**4. Check the scoring engine (no database needed)**

```bash
cd backend && python scripts/test_scoring.py
```

## Optional: turn-by-turn directions (OSRM)

The OpenStreetMap data is about 1.4 GB, so it is not in the repository. To run a local OSRM server on port 5001 with the foot profile:

```bash
mkdir -p osrm-data && cd osrm-data
curl -LO https://download.geofabrik.de/north-america/us/california/socal-latest.osm.pbf
# clip to the area Pathos covers (needs osmium-tool: brew install osmium-tool)
osmium extract -b -118.49,33.738,-117.669,34.382 socal-latest.osm.pbf -o la.osm.pbf && rm socal-latest.osm.pbf
docker run --rm -t -v "$PWD:/data" osrm/osrm-backend:v5.27.1 osrm-extract -p /opt/foot.lua /data/la.osm.pbf
docker run --rm -t -v "$PWD:/data" osrm/osrm-backend:v5.27.1 osrm-contract /data/la.osrm
docker run -d --name osrm -p 5001:5000 -v "$PWD:/data" osrm/osrm-backend:v5.27.1 osrm-routed --algorithm ch /data/la.osrm
```

Without a local server, set `OSRM_URL` to a public OSRM foot server.

## Rebuilding the route catalog (optional)

`data/routes.sql` is the exact catalog used in the study, so this is only needed to regenerate it. It needs the `.osm.pbf` file and OSRM server above, plus network access for elevation and canopy data. Run the scripts in `backend/scripts/` from `backend/`, in this order (most have a `--dry-run` flag):

1. **Generate routes:** `generate_routes_from_relations.py` (named trails from OSM route relations), `generate_trail_routes.py`, `generate_road_loops.py` (OSRM road loops), then the park and path generator: `extract_route_network.py`, `generate_park_routes.py`, `generate_more_routes.py`, `generate_green_loops.py`, `generate_long_loops.py`, `load_park_routes.py`.
2. **Clean the lines:** `clean_route_spurs.py`, `loopify_routes.py`, `straighten_routes.py`, `tidy_ends.py`, `simplify_turns.py` (then again with `--strong`), `find_duplicate_routes.py`, `hide_routes.py`.
3. **Measure each route:** `update_elevation_dem.py`, `update_elevation_profile.py`, `update_steepness.py`, `update_route_shape.py`, `update_shape_quality.py`, `update_traffic.py`, `update_crossings.py`, `extract_scenic_osm.py` then `update_scenic.py`, `update_shade_canopy.py`, `update_difficulty.py`, `update_starts.py`.
4. **Hide messy routes:** `hide_messy_routes.py`, `hide_turny_routes.py`.
5. **Name routes:** `name_routes.py`, `fix_route_names.py`, `name_long_loops.py`, `shorten_route_names.py`, `check_route_names.py`, `fix_green_loop_names.py`.

`generate_real_routes.py`, `generate_routes_from_osm.py`, `update_elevation.py`, `extract_shade_osm.py` and `update_shade.py` are earlier versions kept for reference and are not needed. Because the catalog was built and cleaned over several weeks, a rebuild gives a very similar catalog but not an identical one.

## Study data

Anonymized data from the three rounds of user testing is in [`study-data/`](study-data). `python3 study-data/compute_metrics.py` recomputes the paper's main results table.

## Configuration

| Variable | Where | Purpose |
|---|---|---|
| `DATABASE_URL` | backend | Postgres connection (defaults to the local Docker database) |
| `AUTH_SECRET` | backend | Secret used to sign login tokens |
| `FRONTEND_ORIGINS` | backend | Comma-separated sites allowed to call the API |
| `OSRM_URL` | backend | Routing server for directions |
| `OSRM_CAR_URL` | backend | Car routing server for drive-time limits (default: public FOSSGIS `routed-car`) |
| `ADMIN_EMAILS` | backend | Accounts that can see research summaries for all users |
| `VITE_API_URL` | frontend | Address of the backend API |

## Status

Pathos is a student project by Finlay McAfee (Occidental College, Math & Computer Science) and is in active development. Next up: user interviews, a consent flow for research participants, and evaluating recommendation quality from the "did this pick fit?" feedback.
