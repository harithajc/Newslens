"""Export the next batch of stories that still need labels.

Run from the repo root (the Newslens folder), not from backend:
    py export_unlabeled.py
"""
import csv
import random
import re
from pathlib import Path

from APP.backend.database import get_stories

ML_DIR = Path("APP/ml")
BATCH_SIZE = 70


def norm(text):
    """Lowercase and collapse spaces so near-identical headlines match."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


# 1. Collect ids and headlines that are already labeled or already exported
used_ids, used_titles = set(), set()
for pattern in ("labeled_ai_batch*.csv", "to_label_batch*.csv"):
    for path in ML_DIR.glob(pattern):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                used_ids.add(row.get("id", ""))
                used_titles.add(norm(row.get("title") or row.get("headline")))

# 2. Build the pool of stories that still need a label
pool, seen = [], set(used_titles)
for story in get_stories(100000, None):
    title = norm(story.get("title"))
    if not title or story["id"] in used_ids or title in seen:
        continue
    seen.add(title)
    pool.append(story)

# 3. Shuffle (fixed seed) and take one batch
random.Random(42).shuffle(pool)
batch = pool[:BATCH_SIZE]
if not batch:
    print("No unlabeled stories left. Fetch more news first.")
    raise SystemExit

# 4. Pick the next free batch number (batch 1 is already labeled)
n = 2
while (ML_DIR / f"to_label_batch{n}.csv").exists() or (ML_DIR / f"labeled_ai_batch{n}.csv").exists():
    n += 1
out = ML_DIR / f"to_label_batch{n}.csv"

# 5. Write the file
with open(out, "w", newline="", encoding="utf-8-sig") as f:
    writer = csv.writer(f)
    writer.writerow(["id", "headline", "summary", "label", "note"])
    for story in batch:
        writer.writerow([story["id"], story.get("title", ""), story.get("summary", ""), "", ""])

print(f"Wrote {len(batch)} rows to {out}. {len(pool) - len(batch)} unlabeled stories remain.")