# Pathos user study data

Anonymized data from the three rounds of moderated user tests reported in the paper
(round 1: Oct 20–23, round 2: Nov 1–12, round 3: Nov 16–18, 2026).
Participants are numbered P01–P21 in session order. A pilot session before round 1
is excluded, as in the paper.

| Round | Participants |
|---|---|
| 1 | P01–P05 |
| 2 | P06–P15 |
| 3 | P16–P21 |

## Files

- `ratings.csv`: one row per participant and scenario (real, rough, average, great day).
  Likelihood-to-run ratings (1–5) for the three picks in the order the app showed them,
  the pick the participant chose, and the four fit questions for the chosen route.
  Half-point ratings are kept as given; a blank cell is a question the participant left unanswered.
  Where a participant did not state a choice, it was taken from the session notes or,
  failing that, from their highest rating.
- `sus.csv`: the ten System Usability Scale answers (1–5) for each participant.
- `exports/Pxx/checkins.csv`: every check-in the participant submitted (energy, sleep,
  soreness, planned distance, travel limit, run type and options).
- `exports/Pxx/picks.csv`: the three routes shown for each check-in, with their rank,
  match percentage, distance, climb, surface, shade, scenery and the reasons shown on the card.
- `scenario_checkins.csv`: which exported check-in each rated scenario was. Participants with more than four check-ins refreshed or redid a scenario; the mapping uses the protocol order and each check-in's energy, sleep and soreness.
- `compute_metrics.py`: recomputes the paper's main results table and the score-validity analysis from these files.
- `plot_fit_heatmap.py`: redraws the paper's fit heatmap from `ratings.csv` (needs matplotlib).

Some participants have more than four check-ins, because they refreshed or redid a
scenario during the session. If a check-in's picks were refreshed, only the last set
shown was saved.

## Privacy

Names, email addresses, free-text notes and start locations have been removed.
Interview notes are not included. Route names can still indicate the general area
a participant ran in.

## Reproducing the results table

From the repository root:

```bash
python3 study-data/compute_metrics.py
```

It needs only the Python 3.10+ standard library.
