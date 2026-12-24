"""How well does the match rule find duplicates whose names are NOT identical?

The Chicago data cannot answer that: every licence of one account carries the same legal name,
letter for letter, so grouping on the raw name already finds every pair (printed first). So this
takes 6,000 public records (one per account), adds one altered twin of each, runs the shipped
profiles, and counts what happened to every pair.

    python bench/name_variation.py        # after 'fetch --limit 40000' (see the README)

The alterations are synthetic. They show which kinds of variation the rule handles, not how often
each kind occurs in a real CRM.
"""
import collections
import csv
import json
import random
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "data" / "raw" / "chicago-business-licenses" / "source.csv"
WORK = ROOT / "data" / "raw" / "bench"
SUFFIX = re.compile(r"[,. ]+(INC|LLC|L\.L\.C|CORP|CORPORATION|CO|LTD|INCORPORATED)\.?$", re.I)


def swap(s, i):
    return s[:i] + s[i + 1] + s[i] + s[i + 2:]


def swapped_letters(s):
    spots = [i for i in range(1, len(s) - 1) if s[i] != s[i + 1]]
    return swap(s, random.choice(spots))


def missing_letter(s):
    i = random.randrange(5, len(s) - 1)
    return s[:i] + s[i + 1:]


def missing_word(s):
    words = s.split()
    return " ".join(words[:-2] + words[-1:]) if len(words) > 2 else words[0]


KINDS = {
    "case and punctuation": lambda s: s.title().replace(" ", "  ") + ".",
    "legal suffix added or dropped": lambda s: SUFFIX.sub("", s) if SUFFIX.search(s) else s + " LLC",
    "two letters swapped": swapped_letters,
    "one letter missing": missing_letter,
    "words in another order": lambda s: " ".join(s.split()[1:] + s.split()[:1]),
    "one word missing": missing_word,
}


def group_by_raw_name(records):
    def pairs(keys):
        return sum(n * (n - 1) // 2 for n in collections.Counter(keys).values())
    names = {}
    for r in records:
        names.setdefault(r["account_number"], set()).add(r["legal_name"])
    true = pairs(r["account_number"] for r in records)
    found = pairs(r["legal_name"] for r in records)
    right = pairs((r["account_number"], r["legal_name"]) for r in records)
    print(f"{len(records):,} records; accounts with more than one legal_name spelling: "
          f"{sum(len(n) > 1 for n in names.values())}")
    print(f"GROUP BY legal_name: precision {right / found:.1%}, recall {right / true:.1%}, "
          f"{found - right} false merges, {true - right} missed pairs")


def main():
    random.seed(1223)
    records = list(csv.DictReader(SOURCE.open(encoding="utf-8")))
    group_by_raw_name(records)
    one_each = {}
    for r in records:
        if len(r["legal_name"]) >= 8 and " " in r["legal_name"].strip():
            one_each.setdefault(r["account_number"], r)
    picked = random.sample(sorted(one_each.values(), key=lambda r: r["id"]), 6000)

    names, kind, rows = list(KINDS), {}, []
    for i, r in enumerate(picked):
        name = names[i % len(names)]
        kind[r["account_number"]] = name
        altered = KINDS[name](r["legal_name"])
        for tag, legal in (("A", r["legal_name"]), ("B", altered)):
            rows.append({**r, "id": f"{r['id']}-{tag}", "legal_name": legal, "doing_business_as_name": legal})
    random.shuffle(rows)
    account = {r["id"]: r["account_number"] for r in rows}

    WORK.mkdir(parents=True, exist_ok=True)
    source = WORK / "source.csv"
    with source.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    for shipped in ("chicago-business-licenses", "chicago-business-licenses-company"):
        profile = json.loads((ROOT / "config" / f"{shipped}.json").read_text(encoding="utf-8"))
        profile["name"] = f"bench-{shipped}"
        profile["source"] = {"kind": "local", "path": str(source)}
        path = WORK / f"{profile['name']}.json"
        path.write_text(json.dumps(profile), encoding="utf-8")
        for step in ("fetch", "build", "dedupe"):
            subprocess.run([sys.executable, "-m", "src.pipeline", step, "--profile", str(path), "--force"],
                           cwd=ROOT, check=True, stdout=subprocess.DEVNULL)

        fate = {}
        for file, label in (("match_review.csv", "review"), ("merged_pairs.csv", "merged")):
            for p in csv.DictReader((ROOT / "output" / profile["name"] / file).open(encoding="utf-8")):
                a, b = account[p["left_id"]], account[p["right_id"]]
                if a == b:
                    fate[a] = label
        print(f"\n{shipped}\n{'name variation':32s}{'merged':>8s}{'review':>8s}{'missed':>8s}")
        for name in names + ["all"]:
            group = [a for a, k in kind.items() if name in (k, "all")]
            count = collections.Counter(fate.get(a, "missed") for a in group)
            print(f"{name:32s}" + "".join(f"{count[x] / len(group):8.0%}" for x in ("merged", "review", "missed")))


if __name__ == "__main__":
    main()
