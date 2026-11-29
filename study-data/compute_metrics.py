"""
Recompute the main results table of the Pathos paper (Table "Main results by round")
from ratings.csv and sus.csv in this folder.

Run from the repository root:
    python3 study-data/compute_metrics.py

Uses only the Python standard library.

Definitions (see the Evaluation Metrics section of the paper):
  hit rate@3      share of check-ins in which the participant chose any of the three picks
  best-pick rate  share of check-ins with at least one pick rated 4 or 5 for likelihood to run
  MRR             mean of 1 / (position of the chosen pick)
  NDCG@3          likelihood ratings as graded gains (2^r - 1), discounted by log2(position + 1)
  random          expected value of the metric over every ordering of the same three ratings
  SUS             standard scoring: odd items (r - 1), even items (5 - r), sum x 2.5
"""
import csv
import itertools
import math
import os
import statistics
from decimal import Decimal, ROUND_HALF_UP


def r2(x, places="0.01"):
    """Round half up, as in the paper (0.625 -> 0.63)."""
    return str(Decimal(repr(x)).quantize(Decimal(places), rounding=ROUND_HALF_UP))

HERE = os.path.dirname(os.path.abspath(__file__))


def dcg(gains):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def ndcg(gains):
    ideal = dcg(sorted(gains, reverse=True))
    return dcg(gains) / ideal if ideal else 0.0


def sus_score(items):
    return 2.5 * sum((v - 1) if i % 2 == 0 else (5 - v) for i, v in enumerate(items))


def load(name):
    with open(os.path.join(HERE, name), newline="") as f:
        return list(csv.DictReader(f))


ratings = load("ratings.csv")
sus = load("sus.csv")

groups = {"R1": "1", "R2": "2", "R3": "3", "All": None}
rows = {k: {} for k in groups}

for label, rnd in groups.items():
    rs = [r for r in ratings if rnd is None or r["round"] == rnd]
    ss = [s for s in sus if rnd is None or s["round"] == rnd]
    likes = [[float(r[f"likelihood_pick{i}"]) for i in (1, 2, 3)] for r in rs]
    chosen = [int(r["chosen_pick"]) for r in rs if r["chosen_pick"]]
    out = rows[label]
    out["Runners"] = len({r["participant"] for r in rs})
    out["Check-ins"] = len(rs)
    out["Hit rate@3"] = r2(100 * len(chosen) / len(rs), "1") + "%"
    out["Best-pick rate"] = r2(100 * sum(max(l) >= 4 for l in likes) / len(rs), "1") + "%"
    out["MRR"] = r2(statistics.mean(1 / c for c in chosen))
    out["MRR random"] = r2(statistics.mean(1 / c for c in (1, 2, 3)))
    out["NDCG@3"] = r2(statistics.mean(ndcg(l) for l in likes))
    out["NDCG@3 random"] = r2(statistics.mean(statistics.mean(ndcg(list(p)) for p in itertools.permutations(l)) for l in likes))
    scores = [sus_score([int(s[f"q{i}"]) for i in range(1, 11)]) for s in ss]
    out["SUS mean"] = r2(statistics.mean(scores), "0.1")
    out["SUS SD"] = r2(statistics.stdev(scores), "0.1")
    out["SUS runners"] = len(scores)

metrics = list(rows["All"].keys())
print(f"{'':16}" + "".join(f"{k:>9}" for k in groups))
for m in metrics:
    print(f"{m:16}" + "".join(f"{str(rows[k][m]):>9}" for k in groups))

print("\nMean fit of the chosen route (1-5), all check-ins:")
for q in ("fit_overall", "fit_energy_soreness", "fit_preferences", "fit_weather"):
    vals = [float(r[q]) for r in ratings if r[q]]
    print(f"  {q:22} {r2(statistics.mean(vals))}  (n = {len(vals)})")
