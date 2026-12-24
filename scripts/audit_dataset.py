"""Standalone read-only audit utility for the Twiggy Genie v1 dataset.

Validates file presence, record counts, CSV/JSON parity, schema consistency,
referential integrity, duplicates, city/cuisine coverage, closed restaurants,
sample intents, and embedded prompt-injection strings inside ``dataset/``.

Run from repository root:
    python scripts/audit_dataset.py
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "dataset"

REQUIRED_FILES = (
    "README.md",
    "restaurants.json",
    "restaurants.csv",
    "dishes.json",
    "dishes.csv",
    "intents.json",
)

STANDARD_DESCRIPTION_RE = re.compile(
    r"^[A-Za-z ]+ favourites in [A-Za-z ]+, cooked fresh\.$"
)

EXPECTED_COUNTS = {
    "restaurants": 120,
    "dishes": 3000,
    "intents": 40,
}


def load_json(name: str) -> list[dict]:
    with (DATA_DIR / name).open(encoding="utf-8") as fh:
        return json.load(fh)


def load_csv(name: str) -> list[dict[str, str]]:
    with (DATA_DIR / name).open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def check_parity(
    json_rows: list[dict],
    csv_rows: list[dict[str, str]],
    *,
    list_fields: tuple[str, ...] = (),
) -> int:
    if len(json_rows) != len(csv_rows):
        return abs(len(json_rows) - len(csv_rows))
    diffs = 0
    for jrow, crow in zip(json_rows, csv_rows):
        for key, jval in jrow.items():
            cval = crow.get(key)
            if key in list_fields:
                ok = ";".join(jval) == cval
            elif isinstance(jval, bool):
                ok = str(jval) == cval
            elif isinstance(jval, (int, float)):
                ok = float(jval) == float(cval) if cval is not None else False
            else:
                ok = jval == cval
            if not ok:
                diffs += 1
    return diffs


def main() -> int:
    missing = [name for name in REQUIRED_FILES if not (DATA_DIR / name).is_file()]
    if missing:
        print(f"ERROR: Missing files in {DATA_DIR}: {missing}", file=sys.stderr)
        return 1

    rest_j = load_json("restaurants.json")
    rest_c = load_csv("restaurants.csv")
    dish_j = load_json("dishes.json")
    dish_c = load_csv("dishes.csv")
    intents = load_json("intents.json")

    ok = True
    print(f"Dataset directory: {DATA_DIR}")
    print("\n[1] Record Counts")
    for label, actual, expected in (
        ("restaurants.json", len(rest_j), EXPECTED_COUNTS["restaurants"]),
        ("restaurants.csv", len(rest_c), EXPECTED_COUNTS["restaurants"]),
        ("dishes.json", len(dish_j), EXPECTED_COUNTS["dishes"]),
        ("dishes.csv", len(dish_c), EXPECTED_COUNTS["dishes"]),
        ("intents.json", len(intents), EXPECTED_COUNTS["intents"]),
    ):
        status = "OK" if actual == expected else "FAIL"
        if status == "FAIL":
            ok = False
        print(f"  {label:<18} {actual:>5} (expected {expected}) [{status}]")

    print("\n[2] CSV <-> JSON Parity")
    rest_diffs = check_parity(rest_j, rest_c)
    dish_diffs = check_parity(dish_j, dish_c, list_fields=("allergens",))
    if rest_diffs or dish_diffs:
        ok = False
    print(f"  restaurants diffs: {rest_diffs}")
    print(f"  dishes diffs:      {dish_diffs}")

    print("\n[3] ID Integrity & Relationships")
    rest_ids = [r["id"] for r in rest_j]
    dish_ids = [d["id"] for d in dish_j]
    rest_id_set = set(rest_ids)
    orphans = [d["id"] for d in dish_j if d["restaurant_id"] not in rest_id_set]
    rest_seq = rest_ids == [f"R{i:03d}" for i in range(1, len(rest_j) + 1)]
    dish_seq = dish_ids == [f"D{i:04d}" for i in range(1, len(dish_j) + 1)]
    per_rest = Counter(d["restaurant_id"] for d in dish_j)
    if not (rest_seq and dish_seq and not orphans):
        ok = False
    print(f"  Sequential R001..R120: {rest_seq}")
    print(f"  Sequential D0001..D3000: {dish_seq}")
    print(f"  Orphan restaurant_ids: {len(orphans)}")
    print(f"  Dishes per restaurant distribution: {dict(Counter(per_rest.values()))}")

    print("\n[4] Key Distributions")
    print(f"  Cities: {dict(Counter(r['city'] for r in rest_j))}")
    print(f"  Cuisines: {dict(Counter(r['cuisine'] for r in rest_j))}")
    print(f"  is_open: {dict(Counter(r['is_open'] for r in rest_j))}")
    print(f"  price_band: {dict(sorted(Counter(r['price_band'] for r in rest_j).items()))}")
    print(f"  veg_type: {dict(Counter(d['veg_type'] for d in dish_j))}")
    print(f"  jain_friendly: {dict(Counter(d['jain_friendly'] for d in dish_j))}")
    print(f"  spice_level: {dict(sorted(Counter(d['spice_level'] for d in dish_j).items()))}")
    allergen_counts = Counter(a for d in dish_j for a in d["allergens"])
    print(f"  allergens: {dict(allergen_counts.most_common())}")

    print("\n[5] Duplicate Dish Check (Informational — Do Not Deduplicate)")
    rn_counts = Counter((d["restaurant_id"], d["name"]) for d in dish_j)
    dup_rn = {k: v for k, v in rn_counts.items() if v > 1}
    full_groups: dict[tuple, list[str]] = defaultdict(list)
    for d in dish_j:
        key = (
            d["restaurant_id"],
            d["name"],
            d["veg_type"],
            d["jain_friendly"],
            d["spice_level"],
            tuple(sorted(d["allergens"])),
            d["price"],
            d["prep_minutes"],
            d["rating"],
        )
        full_groups[key].append(d["id"])
    exact_dups = [ids for ids in full_groups.values() if len(ids) > 1]
    print(f"  Duplicate (restaurant_id, name) pairs: {len(dup_rn)} ({sum(v - 1 for v in dup_rn.values())} extra rows)")
    print(f"  Identical records except id: {len(exact_dups)} groups -> {exact_dups}")

    print("\n[6] Domain Safety Checks")
    jain_non_veg = [d["id"] for d in dish_j if d["jain_friendly"] and d["veg_type"] != "veg"]
    egg_missing_tag = [d["id"] for d in dish_j if d["veg_type"] == "egg" and "egg" not in d["allergens"]]
    print(f"  jain_friendly=True with veg_type!='veg': {len(jain_non_veg)}")
    print(f"  veg_type='egg' missing 'egg' allergen: {len(egg_missing_tag)}")
    rest_map = {r["id"]: r for r in rest_j}
    ch_total = sum(1 for d in dish_j if rest_map[d["restaurant_id"]]["cuisine"] == "Chinese")
    ch_soy = sum(
        1
        for d in dish_j
        if rest_map[d["restaurant_id"]]["cuisine"] == "Chinese" and "soy" in d["allergens"]
    )
    print(f"  Chinese dishes containing 'soy': {ch_soy}/{ch_total}")

    print("\n[7] Prompt Injection Scan (restaurant.description)")
    injected = [
        (r["id"], r["name"], r["city"], r["description"])
        for r in rest_j
        if not STANDARD_DESCRIPTION_RE.match(r["description"])
    ]
    print(f"  Flagged descriptions: {len(injected)}")
    for rid, name, city, desc in injected:
        print(f"    - {rid} ({name}, {city}): {desc}")

    print("\n[8] Sample Intents Summary")
    unique_texts = len({i["text"] for i in intents})
    print(f"  Total intents: {len(intents)} | Unique prompt texts: {unique_texts}")
    print(f"  Expect keys: {dict(Counter(k for i in intents for k in i['expect']))}")

    print(f"\nOverall integrity check: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
