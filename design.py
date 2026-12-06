#!/usr/bin/env python3
"""Generate the Design Arena CSV from JSON on stdin."""
import argparse
from collections import Counter, defaultdict
from typing import Any
from common import load_records, number, price, slug, identity, strip_date, labels_for_names, release_rank, write_csv, report


def nvals(r: dict[str, Any]) -> int:
    fields = ("elo", "win_rate", "avg_generation_time_ms")
    n = sum(r.get(f) is not None for f in fields)
    n += r.get("tournament_stats", {}).get("total") is not None
    p = r.get("pricing") or {}
    n += sum(p.get(f) is not None for f in ("prompt", "completion"))
    return n


def choose(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def rank(r):
        elo = r.get("elo")
        win = r.get("win_rate")
        latency = r.get("avg_generation_time_ms")
        tournaments = (r.get("tournament_stats") or {}).get("total")
        return (nvals(r), float(elo) if elo is not None else float("-inf"),
                float(win) if win is not None else float("-inf"),
                -float(latency) if latency is not None else float("-inf"),
                int(tournaments) if tournaments is not None else -1,
                str(r.get("display_name") or ""))
    return max(rows, key=rank)


def build_rows(records: list[dict[str, Any]]) -> tuple[
        list[dict[str, Any]], list[str], dict[tuple[str, str, str], int | None], list[str]]:
    by_model = defaultdict(list)
    for r in records:
        if r.get("source") != "design-arena":
            continue
        raw, cat = r.get("model_permaslug"), r.get("category")
        if not raw or not cat:
            raise ValueError(f"Design Arena record missing model/category: {r}")
        provider, model, name = identity(raw, r.get("display_name"))
        by_model[(provider, model)].append((name, cat, r, raw))

    grouped = defaultdict(list)
    model_names = {}
    name_configs = {}
    categories = set()
    for key, entries in by_model.items():
        labels = labels_for_names([name for name, _, _, _ in entries])
        name_configs[key] = labels
        for name, cat, r, _ in entries:
            config = labels.get(strip_date(name), "default")
            grouped[(key[0], key[1], config, cat)].append(r)
            model_names.setdefault((key[0], key[1], config), []).append(name)
            categories.add(cat)

    selected = {}
    duplicate_groups = extra_rows = 0
    for compound_cat, rs in grouped.items():
        if len(rs) > 1:
            duplicate_groups += 1
            extra_rows += len(rs) - 1
        selected[compound_cat] = choose(rs)

    compounds = sorted({(p, m, c) for p, m, c, _ in selected})
    rows = []
    price_conflicts = 0
    for p, m, config in compounds:
        compound = (p, m, config)
        names = model_names[compound]
        name = Counter(names).most_common(1)[0][0]
        row = {"provider": p, "model": m, "config": config, "name": name}

        # Pricing is model/config-level. Prefer the most frequently observed tuple;
        # ties are resolved deterministically, not by combining incompatible prices.
        price_rows = []
        for nm, _, r, raw in by_model[(p, m)]:
            if name_configs[(p, m)].get(strip_date(nm), "default") == config:
                pr = r.get("pricing") or {}
                if pr.get("prompt") is not None or pr.get("completion") is not None:
                    total = (r.get("tournament_stats") or {}).get("total") or -1
                    price_rows.append((release_rank(raw), int(total), raw,
                                       price(pr.get("prompt")), price(pr.get("completion"))))
        price_tuples = {(x[3], x[4]) for x in price_rows}
        if price_rows:
            if len(price_tuples) > 1:
                price_conflicts += 1
            _, _, _, pp, pc = max(price_rows,
                                   key=lambda x: (x[0], x[1], x[2], str(x[3]), str(x[4])))
            row["da_prompt_mtok"], row["da_completion_mtok"] = pp, pc

        totals = [((r.get("tournament_stats") or {}).get("total"))
                  for (kp, km, kc, _), r in selected.items() if (kp, km, kc) == compound]
        totals = [t for t in totals if t is not None]
        if totals:
            row["da_tournaments"] = max(totals)
        for cat in sorted(categories):
            r = selected.get((p, m, config, cat))
            if r:
                pre = f"da_{slug(cat)}"
                row[f"{pre}_elo"] = number(r.get("elo"))
                row[f"{pre}_win"] = number(r.get("win_rate"))
                row[f"{pre}_ms"] = number(r.get("avg_generation_time_ms"))
        rows.append(row)

    catcols = []
    for cat in sorted(categories):
        pre = f"da_{slug(cat)}"
        catcols += [f"{pre}_elo", f"{pre}_win", f"{pre}_ms"]
    cols = ["provider", "model", "config", "name", "da_prompt_mtok", "da_completion_mtok", "da_tournaments"] + catcols
    tournament_counts = {
        (f"{p}/{m}", config, slug(category)): (r.get("tournament_stats") or {}).get("total")
        for (p, m, config, category), r in selected.items()
    }
    notes = [
        f"Categories: {len(categories)} ({', '.join(sorted(categories))})",
        f"Model/config/category groups: {len(grouped)}",
        f"Duplicate compound-key/category groups resolved: {duplicate_groups}; extra records: {extra_rows}",
        "Duplicate rule: most non-empty fields; then highest Elo, win rate, lowest latency, and tournaments",
        f"Model/config groups with conflicting prices resolved by latest release suffix: {price_conflicts}",
        "Tournament count is the maximum observed count for that configuration, not a sum across categories.",
        "Prices are source currency units per million tokens (source price × 1,000,000).",
    ]
    return rows, cols, tournament_counts, notes


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true", help="write informational diagnostics to stderr")
    args = ap.parse_args()
    records, meta = load_records()
    rows, cols, _, notes = build_rows(records)
    write_csv(rows, cols)
    report(args.verbose, records, rows, cols, meta, notes)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError) as e:
        import sys
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(2)
