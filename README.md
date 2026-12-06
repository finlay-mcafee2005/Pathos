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
- **Conditions.** The forecast for your whole run, from start to finish, shapes the picks, including heat, UV, wind, air quality and the chance of rain (likely rain counts against trail routes).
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

**Requirements:** Python 3.10+, Node.js 20+ with npm, Git and Docker. Python package versions are specified in `backend/requirements.txt`, and `backend/requirements.lock` records the exact versions used during the user study (install it with `pip install -r requirements.lock` for an identical setup). JavaScript packages are locked in `frontend/package-lock.json`.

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

The `*_hidden.json` files record which routes the hide scripts removed, so a hide can be undone. Because the catalog was built and cleaned over several weeks, a rebuild gives a very similar catalog but not an identical one.

## Other scripts

These live in `backend/scripts/` and are run from `backend/`.

| Script | Purpose |
|---|---|
| `create_tables.py` | Creates the database tables (setup step 2) |
| `seed_clubs.py` | Loads the local run clubs shown on the Run clubs page (start the backend once first) |
| `test_scoring.py` | Sanity check for the scoring engine, no database needed |
| `audit_recommendations.py` | Runs the engine on a grid of made-up runners and flags picks that look wrong |
| `export_study_data.py` | Exports one participant's check-ins and picks, used to build `study-data/` |
| `study_profiles.py` | Counts study participants by experience level and goal |
| `cleanup_test_accounts.py` | Deletes practice accounts between test sessions |
| `export_route_map.py`, `draw_route_map.py` | Draw the route coverage map used on the poster |

## Study data

Anonymized data from the three rounds of user testing is in [`study-data/`](study-data). `python3 study-data/compute_metrics.py` recomputes the paper's main results table, and `python3 study-data/plot_fit_heatmap.py study-data/ratings.csv paper/figures/fit_heatmap.pdf` redraws the fit heatmap (needs matplotlib).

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

## Results

Pathos was evaluated in three rounds of moderated user testing (October 20 to November 18, 2026) with 21 runners. Each runner completed four check-ins (their real day, a rough day, an average day and a great day), giving 84 sets of recommendations. The model was revised between rounds.

| Metric | Round 1 | Round 2 | Round 3 | All |
|---|---|---|---|---|
| Runners | 5 | 10 | 6 | 21 |
| Check-ins with a pick rated 4+ out of 5 | 85% | 93% | 96% | 92% |
| MRR (random order = 0.61) | 0.74 | 0.72 | 0.63 | 0.70 |
| NDCG@3 (random order = 0.88) | 0.92 | 0.92 | 0.89 | 0.91 |
| SUS usability score (benchmark = 68) | 90.0 | 86.0 | 86.3 | 87.0 |
| Routes shared by rough-day and great-day picks | 0/15 | 5/27 | 1/18 | 6/60 |
| Avg. climb, rough day → great day (ft) | 64 → 918 | 140 → 531 | 154 → 463 | — |

- **The picks were consistently usable.** 92% of check-ins included a route rated at least 4 out of 5, rising every round, and chosen routes averaged about 4.5 out of 5 on all four fit questions.
- **The picks responded to how runners felt.** Rough-day and great-day sets rarely overlapped, and great-day picks climbed far more. 17 of 21 runners said the picks changed the way they expected.
- **Runners found it easy to use.** All 21 scored the app above the SUS benchmark of 68. 19 of 21 said the picks reflected how they felt that day, and 17 said it improved on how they usually find routes.
- **Ordering was the weak spot.** The top pick was chosen in 48% of check-ins (versus 33% by chance), but this advantage shrank as the second and third picks improved, and by round 3 runners chose the second pick more often than the first. The match percentage agreed with runners' preferences only modestly (within-check-in r = 0.21).

`python3 study-data/compute_metrics.py` reproduces these numbers from the anonymized data.

## Discussion

Pathos is better at assembling a strong set of three routes than at deciding which one belongs first. Ratings clustered between 3 and 5, so runners usually found all three picks acceptable, and with only three items even a random order scores well. The remaining misses were all on extreme days (five great, two rough), where the catalog has the fewest routes long and hilly enough, or short and flat enough, to fit.

The most common complaint, raised by 13 runners, was route shape, specifically laps, dead-end branches and too many turns. Shape improved every round but stayed the most persistent issue, which suggests the quality of the route catalog, rather than the readiness model, is now what limits Pathos.

**Limitations.** The sample is small and local (21 runners, mostly Occidental students), ratings were given with the developer present, the scenarios were hypothetical, and each round tested a different model with different people. The study measures perceived fit, not whether following Pathos reduces injuries or helps people run more often.

## Changes since the study

These were made after round 3 and have not yet been tested with users.

- Weather now covers the whole run window, including the chance of rain.
- A typed distance is a firm range (88–118%, widening only to about 81–127% when few routes fit), and any shortfall is filled with the routes closest to that distance.
- Weather, air quality and walking routes are fetched in parallel, and each route's shape and elevation data are cached, so picks load faster.

## Future work

- **Coverage.** Expand beyond Northeast Los Angeles. Two runners said Pathos would be most useful when traveling or after moving somewhere new.
- **A social layer.** Show how other runners rated each route, allow trusted written reviews, and let runners follow friends and see where they run. Twelve runners said ratings from others would raise their trust, and those ratings would also give Pathos the data to learn its weights instead of setting them by hand.
- **Route shape.** Keep refining the catalog toward simple, memorable loops, and run another round of testing to check the post-study changes.
- **Automatic run import.** Many runners said they would use Pathos regularly only if runs synced from their watch, which would also feed the training-load part of readiness.

## Paper

The full comps paper, *Pathos: Running Routes Picked for How You Feel*, is in [`paper/`](paper) (LaTeX source, figures, and PDF). The same source is also in its own repository, [Pathos-CS-Comps-Paper](https://github.com/finlay-mcafee2005/Pathos-CS-Comps-Paper).

## Status

Pathos is a student project by Finlay McAfee (Occidental College, Math & Computer Science) and is live at [pathosrun.com](https://pathosrun.com).
