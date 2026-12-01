"""
Count study runners by experience level and goal (for the poster).
Reads only. Run from backend/:
    python3 scripts/study_profiles.py                      (Oct 20 - Nov 8 testers)
    python3 scripts/study_profiles.py 2026-10-20 2026-11-08
Prints first names only.
"""
import os, sys
from collections import Counter
if "DATABASE_URL" not in os.environ:
    sys.exit('DATABASE_URL isn\'t set. Run: export DATABASE_URL="<your Supabase link>"')
from sqlalchemy import create_engine, text

START = sys.argv[1] if len(sys.argv) > 1 else "2026-10-20"
END = sys.argv[2] if len(sys.argv) > 2 else "2026-11-08"
SKIP = ("fmcafee", "camarilloabad")      # you and your advisor

with create_engine(os.environ["DATABASE_URL"]).connect() as conn:
    rows = conn.execute(text("""
        SELECT u.full_name, u.email, u.fitness_level, u.goal, u.weekly_mileage_avg,
               count(*) AS n, min(c.checkin_date) AS first
        FROM checkin c JOIN "user" u ON u.id = c.user_id
        WHERE c.checkin_date BETWEEN CAST(:a AS date) AND CAST(:b AS date)
        GROUP BY u.id ORDER BY min(c.checkin_date)"""), {"a": START, "b": END}).mappings().all()

rows = [r for r in rows if not any(s in (r["email"] or "").lower() for s in SKIP)]
for r in rows:
    first = (r["full_name"] or "?").split()[0]
    print(f"{first:<12} {str(r['first']):<11} {r['fitness_level']:<13} {r['goal']:<16} "
          f"{(r['weekly_mileage_avg'] or 0):>4.0f} km/wk  {r['n']} check-ins")
print(f"\n{len(rows)} runners")
print("Level:", dict(Counter(r["fitness_level"] for r in rows)))
print("Goal: ", dict(Counter(r["goal"] for r in rows)))
