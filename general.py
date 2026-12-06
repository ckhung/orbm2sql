#!/usr/bin/env python3
"""Generate the Artificial Analysis + OpenRouter CSV from JSON on stdin."""
import argparse
from collections import defaultdict
from typing import Any
from common import (load_records, number, price, slug, identity, strip_date,
                    labels_for_names, release_code, write_csv, report)

OR_BENCH = {
    "gpqa_diamond": "gpqa", "search_browsecomp": "browsecomp", "search_dsqa": "dsqa",
    "search_hle": "hle", "search_widesearch": "widesearch",
    "tau_bench_verified_airline": "tau_airline",
}
OR_METRIC = {"accuracy": "acc", "f1_by_item": "f1_item"}
AA_FIELDS = {
    "intelligence_index": "intel", "coding_index": "code", "agentic_index": "agent",
    "finance_and_accounting_index": "finance", "strategy_and_ops_index": "strategy",
    "legal_index": "legal", "healthcare_and_medical_index": "health",
    "engineering_index": "engineering", "economics_index": "economics",
    "cyber_index": "cyber", "openness_index": "openness",
    "multilingual_index": "multilingual", "decision_index": "decision",
}


def nonnull_count(row: dict[str, Any]) -> int:
    return sum(v is not None and v != "" for v in row.values())


def aa_performance(row: dict[str, Any]) -> float:
    vals = [float(row[f"aa_{s}"]) for s in AA_FIELDS.values() if row.get(f"aa_{s}") is not None]
    return sum(vals) / len(vals) if vals else float("-inf")


def choose_aa(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return max(rows, key=lambda r: (nonnull_count(r), aa_performance(r),
                                    str(r.get("display_name") or "")))


def build_rows(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    aa_raw = defaultdict(list)
    for r in records:
        if r.get("source") != "artificial-analysis":
            continue
        raw = r.get("model_permaslug")
        if not raw:
            raise ValueError(f"Artificial Analysis record missing model_permaslug: {r}")
        provider, model, name = identity(raw, r.get("display_name"))
        aa_raw[(provider, model)].append((raw, name, r))

    # Derive variant labels once per normalized model; raw slugs link OpenRouter
    # records to the corresponding Artificial Analysis variant when possible.
    aa_labels = {}
    raw_to_variants = defaultdict(set)
    date_to_variants = defaultdict(set)
    for key, entries in aa_raw.items():
        labels = labels_for_names([name for _, name, _ in entries])
        for raw, name, _ in entries:
            variant = labels.get(strip_date(name), "default")
            aa_labels[(key, raw, name)] = variant
            raw_to_variants[(key, raw)].add(variant)
            code = release_code(raw)
            if code:
                date_to_variants[(key, code)].add(variant)

    aa_rows = defaultdict(list)
    aa_names_by_compound = defaultdict(list)
    for (provider, model), entries in aa_raw.items():
        for raw, name, r in entries:
            variant = aa_labels[((provider, model), raw, name)]
            row = {f"aa_{short}": number(r.get(field)) for field, short in AA_FIELDS.items()}
            p = r.get("pricing") or {}
            row["aa_prompt_mtok"] = price(p.get("prompt"))
            row["aa_completion_mtok"] = price(p.get("completion"))
            compound = (provider, model, variant)
            aa_rows[compound].append(row)
            aa_names_by_compound[compound].append(name)

    aa_duplicate_groups = sum(len(v) > 1 for v in aa_rows.values())
    aa_duplicate_extras = sum(len(v) - 1 for v in aa_rows.values() if len(v) > 1)

    or_names = defaultdict(list)
    for r in records:
        if r.get("source") == "openrouter" and r.get("model_permaslug"):
            key = identity(r["model_permaslug"], r.get("display_name"))[:2]
            or_names[key].append(strip_date(r.get("display_name") or key[1]))
    or_labels = {key: labels_for_names(names) for key, names in or_names.items()}

    or_rows = defaultdict(dict)
    or_seen = {}
    or_names_by_compound = defaultdict(list)
    orcols = set()
    for r in records:
        if r.get("source") != "openrouter":
            continue
        raw = r.get("model_permaslug")
        if not raw:
            raise ValueError(f"OpenRouter record missing model_permaslug: {r}")
        provider, model, name = identity(raw, r.get("display_name"))
        key = (provider, model)
        mapped = raw_to_variants.get((key, raw), set())
        if not mapped:
            code = release_code(raw)
            if code:
                mapped = date_to_variants.get((key, code), set())
        if len(mapped) == 1:
            variant = next(iter(mapped))
        else:
            variant = or_labels.get(key, {}).get(strip_date(name), "default")
        compound = (provider, model, variant)
        or_names_by_compound[compound].append(name)

        bench = OR_BENCH.get(slug(r.get("benchmark_type") or "unknown"),
                             slug(r.get("benchmark_type") or "unknown"))
        metric = OR_METRIC.get(slug(r.get("primary_metric") or "accuracy"),
                               slug(r.get("primary_metric") or "accuracy"))
        score = r.get("accuracy") if r.get("accuracy") is not None else r.get("primary_score")
        vals = {}
        if score is not None:
            vals[f"or_{bench}_{metric}"] = number(score)
        for source_field, suffix in (("avg_cost_per_task", "cost_task"),
                                     ("total_tasks", "tasks"),
                                     ("accuracy_stddev", "sd"),
                                     ("avg_latency_per_task_ms", "latency_ms")):
            if r.get(source_field) is not None:
                vals[f"or_{bench}_{suffix}"] = number(r[source_field])
        ts = r.get("last_run_timestamp") or ""
        for col, value in vals.items():
            token = (compound, col)
            if token not in or_seen or ts > or_seen[token]:
                or_rows[compound][col] = value
                or_seen[token] = ts
            elif ts == or_seen[token] and or_rows[compound].get(col) != value:
                raise ValueError(f"conflicting OpenRouter values with equal timestamps: {compound}, {col}")
            orcols.add(col)

    rows = []
    compounds = sorted(set(aa_rows) | set(or_rows))
    aa_cols = [f"aa_{s}" for s in AA_FIELDS.values()] + ["aa_prompt_mtok", "aa_completion_mtok"]
    for compound in compounds:
        provider, model, variant = compound
        aa = choose_aa(aa_rows[compound]) if aa_rows.get(compound) else {}
        names = aa_names_by_compound.get(compound) or or_names_by_compound.get(compound) or [model]
        name = sorted(names)[0]
        row = {"provider": provider, "model": model, "variant": variant, "name": name}
        row.update(aa)
        row.update(or_rows.get(compound, {}))
        rows.append(row)

    cols = ["provider", "model", "variant", "name"] + aa_cols + sorted(orcols)
    notes = [
        f"Artificial Analysis normalized model keys: {len(aa_raw)}",
        f"Artificial Analysis model/variant groups: {len(aa_rows)}",
        f"Duplicate AA compound groups resolved: {aa_duplicate_groups}; extra records: {aa_duplicate_extras}",
        f"OpenRouter model/config groups: {len(or_rows)}",
        f"Compound keys: {len(compounds)}",
        "Compound duplicate rule: most non-empty AA fields; then highest mean AA index; then display name",
        "OpenRouter observations: latest timestamp wins within each compound key and metric",
        "Prices are source currency units per million tokens (source price × 1,000,000).",
    ]
    return rows, cols, notes


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true", help="write informational diagnostics to stderr")
    args = ap.parse_args()
    records, meta = load_records()
    rows, cols, notes = build_rows(records)
    write_csv(rows, cols)
    report(args.verbose, records, rows, cols, meta, notes)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError) as e:
        import sys
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(2)
