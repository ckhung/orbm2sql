#!/usr/bin/env python3
"""Select one representative variant/config per provider/model from CSV on stdin."""
import argparse
import csv
import sys
from collections import defaultdict

IDENTITY = {"provider", "model", "name", "variant", "config"}


def val(row, key):
    try:
        s = row.get(key, "")
        return float(s) if s not in (None, "") else None
    except (TypeError, ValueError):
        return None


def populated(row, fields):
    return sum(row.get(k, "") not in (None, "") for k in fields if k not in IDENTITY)


def general_score(row, fields):
    scores = []
    for k in fields:
        v = val(row, k)
        if v is None:
            continue
        if k.startswith("or_") and (k.endswith("_acc") or k.endswith("_f1_item")):
            v *= 100.0
        elif not k.startswith("aa_"):
            continue
        else:
            if k.endswith(("_prompt_mtok", "_completion_mtok")):
                continue
        scores.append(v)
    return sum(scores) / len(scores) if scores else float("-inf")


def baseline_preference(label):
    x = (label or "").lower().replace("-", "_")
    order = ("default", "none", "non_reasoning", "standard", "medium", "low", "high", "max", "xhigh")
    for i, token in enumerate(order):
        if x == token or token in x:
            return len(order) - i
    return 0


def design_rank(row, fields):
    tournaments = val(row, "da_tournaments")
    elo = [val(row, k) for k in fields if k.startswith("da_") and k.endswith("_elo")]
    elo = [x for x in elo if x is not None]
    lat = [val(row, k) for k in fields if k.startswith("da_") and k.endswith("_ms")]
    lat = [x for x in lat if x is not None]
    return (tournaments if tournaments is not None else -1,
            populated(row, fields),
            sum(elo) / len(elo) if elo else float("-inf"),
            -(sum(lat) / len(lat)) if lat else float("-inf"),
            baseline_preference(row.get("config", "")),
            row.get("config", ""))


def general_rank(row, fields):
    label = row.get("variant", "")
    return (populated(row, fields), general_score(row, fields),
            baseline_preference(label), label)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true", help="write diagnostics to stderr")
    args = ap.parse_args()
    reader = csv.DictReader(sys.stdin)
    if not reader.fieldnames:
        raise ValueError("input CSV must have a header")
    fields = reader.fieldnames
    if not {"provider", "model"}.issubset(fields):
        raise ValueError("input CSV must contain provider and model columns")
    is_design = "config" in fields
    if not is_design and "variant" not in fields:
        raise ValueError("input CSV must contain either a variant or config column")
    rows = list(reader)
    groups = defaultdict(list)
    for row in rows:
        groups[(row["provider"], row["model"])].append(row)
    rank = design_rank if is_design else general_rank
    output = [max(rs, key=lambda r: rank(r, fields)) for _, rs in sorted(groups.items())]
    writer = csv.DictWriter(sys.stdout, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(output)
    if args.verbose:
        multi = sum(len(rs) > 1 for rs in groups.values())
        method = ("highest tournament count; then completeness, mean Elo, lower latency"
                  if is_design else "most complete; then mean normalized AA/OR score; then baseline preference")
        print(f"orbm2sql representative: {len(rows)} rows -> {len(output)} models; "
              f"{multi} models had multiple variants/configs", file=sys.stderr)
        print(f"selection: {method}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(2)
