#!/usr/bin/env python3
"""Import an OpenRouter benchmark snapshot into SQLite."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import identity, parse_snapshot, slug
from general import AA_FIELDS, OR_BENCH, OR_METRIC, build_rows as build_general_rows
from design import build_rows as build_design_rows

ROOT = Path(__file__).resolve().parent
AA_COLUMNS = [f"aa_{short}" for short in AA_FIELDS.values()]
PRICE_COLUMNS = ["aa_prompt_mtok", "aa_completion_mtok"]
SCHEMA_VERSION = 3


def _sql_name(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _make_benchmark_summary_view(conn: sqlite3.Connection, metrics: set[tuple[str, str]],
                                 categories: set[str]) -> None:
    metric_cols = [
        f"MAX(CASE WHEN benchmark={_sql_text(benchmark)} AND metric={_sql_text(metric)} "
        f"THEN value END) AS {_sql_name(f'or_{benchmark}_{metric}')}"
        for benchmark, metric in sorted(metrics)
    ]
    category_cols = [
        f"MAX(CASE WHEN category={_sql_text(category)} THEN {field} END) "
        f"AS {_sql_name(f'da_{category}_{suffix}')}"
        for category in sorted(categories)
        for field, suffix in (("elo", "elo"), ("win_rate", "win"),
                              ("avg_generation_time_ms", "ms"))
    ]
    metric_pivot = ("SELECT model_id, variant, " + ", ".join(metric_cols) +
                    " FROM general_metric GROUP BY model_id, variant") if metric_cols else (
                    "SELECT model_id, variant FROM general")
    category_pivot = ("SELECT model_id, config, " + ", ".join(category_cols) +
                      " FROM design GROUP BY model_id, config") if category_cols else (
                      "SELECT model_id, config FROM design_config")
    general_select = ",\n    ".join(f"g.{_sql_name(col)}" for col in AA_COLUMNS + PRICE_COLUMNS)
    general_pivot_select = ",\n    ".join(f"gm.{_sql_name(f'or_{b}_{m}')}" for b, m in sorted(metrics))
    design_select = ",\n    ".join(
        f"dp.{_sql_name(f'da_{category}_{suffix}')}"
        for category in sorted(categories)
        for suffix in ("elo", "win", "ms")
    )
    select = [
        "m.model_id", "m.name", "o.control_country AS country",
        "p.mapping_status AS mapping_status", "o.evidence_status AS evidence_status",
        "g.variant AS general_variant",
        *([general_select] if general_select else []),
        *([general_pivot_select] if general_pivot_select else []),
        "dc.config AS design_config",
        "dc.prompt_mtok AS da_prompt_mtok", "dc.completion_mtok AS da_completion_mtok",
        "dc.tournaments AS da_tournaments", *([design_select] if design_select else []),
    ]
    sql = """CREATE VIEW benchmark_summary AS
WITH general_pivot AS (""" + metric_pivot + """),
design_pivot AS (""" + category_pivot + """)
SELECT
    """ + ",\n    ".join(select) + """
FROM model AS m
LEFT JOIN provider AS p ON p.provider_id = substr(m.model_id, 1, instr(m.model_id, '/') - 1)
LEFT JOIN organization AS o ON o.org_id = p.org_id
LEFT JOIN general AS g ON g.model_id = m.model_id AND g.is_representative = 1
LEFT JOIN general_pivot AS gm ON gm.model_id = g.model_id AND gm.variant = g.variant
LEFT JOIN design_config AS dc ON dc.model_id = m.model_id AND dc.is_representative = 1
LEFT JOIN design_pivot AS dp ON dp.model_id = dc.model_id AND dp.config = dc.config;"""
    conn.execute("DROP VIEW IF EXISTS export")
    conn.execute("DROP VIEW IF EXISTS benchmark_summary")
    conn.execute(sql)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(provider)")}
    if not {"country", "confidence", "country_notes"} <= columns:
        raise sqlite3.DatabaseError("schema v1 provider table has an unexpected shape")
    annotated = conn.execute("""SELECT COUNT(*) FROM provider
        WHERE country IS NOT NULL OR confidence IS NOT NULL OR country_notes IS NOT NULL""").fetchone()[0]
    if annotated:
        raise sqlite3.DatabaseError(
            "schema v1 provider annotations are nonempty; export or migrate them before upgrading"
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP VIEW IF EXISTS export")
        conn.execute("ALTER TABLE provider RENAME TO provider_v1")
        conn.execute("""CREATE TABLE organization (
            org_id TEXT PRIMARY KEY,
            organization TEXT NOT NULL,
            control_entity TEXT,
            control_country TEXT CHECK (control_country IS NULL OR (length(control_country) = 3 AND control_country = upper(control_country))),
            operating_country TEXT CHECK (operating_country IS NULL OR (length(operating_country) = 3 AND operating_country = upper(operating_country))),
            country_basis TEXT,
            evidence_status INTEGER CHECK (evidence_status IS NULL OR evidence_status IN (1, 2, 3)),
            notes TEXT)""")
        conn.execute("""CREATE TABLE provider (
            provider_id TEXT PRIMARY KEY, org_id TEXT REFERENCES organization(org_id),
            mapping_status TEXT NOT NULL DEFAULT 'unresolved'
              CHECK (mapping_status IN ('verified','supported','tentative','unresolved')),
            affiliation_source_url TEXT, notes TEXT)""")
        conn.execute("CREATE INDEX provider_org_idx ON provider(org_id)")
        conn.execute("INSERT INTO provider(provider_id) SELECT provider_id FROM provider_v1")
        conn.execute("DROP TABLE provider_v1")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v2(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(provider)")}
    if not {"provider_id", "org_id", "mapping_status", "affiliation_source_url", "notes"} <= columns:
        raise sqlite3.DatabaseError("schema v2 provider table has an unexpected shape")
    statuses = {row[0] for row in conn.execute("SELECT DISTINCT mapping_status FROM provider")}
    invalid = statuses - {"verified", "supported", "tentative", "unresolved"}
    if invalid:
        raise sqlite3.DatabaseError(f"schema v2 has unknown mapping_status values: {sorted(invalid)}")

    conn.execute("BEGIN IMMEDIATE")
    try:
        for view in ("export", "benchmark_summary", "provider_country", "provider_affiliation"):
            conn.execute(f"DROP VIEW IF EXISTS {view}")
        conn.execute("DROP INDEX IF EXISTS provider_org_idx")
        conn.execute("ALTER TABLE provider RENAME TO provider_v2")
        conn.execute("""CREATE TABLE provider (
            provider_id TEXT PRIMARY KEY,
            org_id TEXT REFERENCES organization(org_id),
            mapping_status INTEGER CHECK (mapping_status IS NULL OR mapping_status IN (1, 2, 3)),
            affiliation_source_url TEXT,
            notes TEXT
        )""")
        conn.execute("""INSERT INTO provider
            (provider_id, org_id, mapping_status, affiliation_source_url, notes)
            SELECT provider_id, org_id,
                CASE mapping_status WHEN 'verified' THEN 3 WHEN 'supported' THEN 2
                     WHEN 'tentative' THEN 1 ELSE NULL END,
                affiliation_source_url, notes
            FROM provider_v2""")
        conn.execute("DROP TABLE provider_v2")
        conn.execute("DROP TABLE IF EXISTS research_metadata")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def ingest(records: list[dict[str, Any]], meta: dict[str, Any], db_path: str | Path) -> dict[str, int]:
    """Parse a snapshot first, then atomically replace benchmark data and refresh the view."""
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise ValueError("snapshot data must be an array of objects")
    if not isinstance(meta, dict):
        raise ValueError("snapshot meta must be an object")
    general_records = [r for r in records if r.get("source") in ("artificial-analysis", "openrouter")]
    design_records = [r for r in records if r.get("source") == "design-arena"]
    general_rows, _, _ = build_general_rows(general_records)
    design_rows, _, design_tournaments, _ = build_design_rows(design_records)

    metric_map: dict[str, tuple[str, str]] = {}
    for r in general_records:
        if r.get("source") != "openrouter":
            continue
        bench_raw = slug(r.get("benchmark_type") or "unknown")
        benchmark = OR_BENCH.get(bench_raw, bench_raw)
        metric_raw = slug(r.get("primary_metric") or "accuracy")
        metric = OR_METRIC.get(metric_raw, metric_raw)
        score = r.get("accuracy") if r.get("accuracy") is not None else r.get("primary_score")
        if score is not None:
            metric_map[f"or_{benchmark}_{metric}"] = (benchmark, metric)
        for source_field, suffix in (("avg_cost_per_task", "cost_task"),
                                     ("total_tasks", "tasks"),
                                     ("accuracy_stddev", "sd"),
                                     ("avg_latency_per_task_ms", "latency_ms")):
            if r.get(source_field) is not None:
                metric_map[f"or_{benchmark}_{suffix}"] = (benchmark, suffix)

    categories: dict[str, str] = {}
    for r in design_records:
        category = r.get("category")
        if category:
            normalized = slug(category)
            if normalized in categories and categories[normalized] != category:
                raise ValueError(f"Design Arena categories normalize to the same identifier: {category!r}")
            categories[normalized] = category
    model_names: dict[str, Counter[str]] = {}
    providers: set[str] = set()
    for r in records:
        if r.get("source") not in ("artificial-analysis", "openrouter", "design-arena"):
            continue
        raw = r.get("model_permaslug")
        if not raw:
            raise ValueError(f"{r['source']} record missing model_permaslug")
        provider, model, name = identity(raw, r.get("display_name"))
        model_id = f"{provider}/{model}"
        providers.add(provider)
        model_names.setdefault(model_id, Counter())[name] += 1

    current_models = set()
    for row in general_rows:
        current_models.add(f"{row['provider']}/{row['model']}")
    for row in design_rows:
        current_models.add(f"{row['provider']}/{row['model']}")
    missing_names = current_models - model_names.keys()
    for model_id in missing_names:
        model_names[model_id] = Counter({model_id.split('/', 1)[1]: 1})
    snapshot_time = meta.get("as_of") or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    snapshot_time = str(snapshot_time)

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise sqlite3.DatabaseError(f"database schema version {version} is newer than supported version {SCHEMA_VERSION}")
        if version == 1:
            _migrate_v1(conn)
            version = 2
        if version == 2:
            _migrate_v2(conn)
        conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO provider(provider_id) VALUES (?) ON CONFLICT(provider_id) DO NOTHING",
            ((provider,) for provider in sorted(providers)),
        )
        for model_id, names in sorted(model_names.items()):
            name = min(names, key=lambda x: (-names[x], x))
            conn.execute("""INSERT INTO model(model_id, name, first_seen, last_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(model_id) DO UPDATE SET name=excluded.name,
                    last_seen=MAX(model.last_seen, excluded.last_seen)""",
                (model_id, name, snapshot_time, snapshot_time))

        conn.execute("DELETE FROM general_metric")
        conn.execute("DELETE FROM general")
        conn.execute("DELETE FROM design")
        conn.execute("DELETE FROM design_config")

        general_base = ["model_id", "variant", "name", "is_representative", *AA_COLUMNS, *PRICE_COLUMNS]
        insert_general = "INSERT INTO general (" + ",".join(general_base) + ") VALUES (" + ",".join("?" for _ in general_base) + ")"
        for row in general_rows:
            model_id = f"{row['provider']}/{row['model']}"
            values = [model_id, row["variant"], row["name"], 0]
            values.extend(row.get(col) for col in AA_COLUMNS + PRICE_COLUMNS)
            conn.execute(insert_general, values)
            for col, (benchmark, metric) in metric_map.items():
                value = row.get(col)
                if value is not None:
                    conn.execute("INSERT INTO general_metric VALUES (?, ?, ?, ?, ?)",
                                 (model_id, row["variant"], benchmark, metric, value))

        config_columns = ["model_id", "config", "name", "prompt_mtok", "completion_mtok", "tournaments", "is_representative"]
        insert_config = "INSERT INTO design_config (" + ",".join(config_columns) + ") VALUES (" + ",".join("?" for _ in config_columns) + ")"
        for row in design_rows:
            model_id = f"{row['provider']}/{row['model']}"
            conn.execute(insert_config, (model_id, row["config"], row["name"],
                         row.get("da_prompt_mtok"), row.get("da_completion_mtok"),
                         int(row["da_tournaments"]) if row.get("da_tournaments") else None, 0))
            for category in sorted(categories):
                key = (model_id, row["config"], category)
                if key not in design_tournaments:
                    continue
                conn.execute("""INSERT INTO design
                    (model_id, config, category, elo, win_rate, avg_generation_time_ms, tournaments)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (model_id, row["config"], category,
                     row.get(f"da_{category}_elo"),
                     row.get(f"da_{category}_win"),
                     row.get(f"da_{category}_ms"),
                     design_tournaments[key]))

        _mark_representatives(conn)
        _make_benchmark_summary_view(conn, set(metric_map.values()), set(categories))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {"models": len(model_names), "general": len(general_rows), "design_configs": len(design_rows),
            "metrics": len(metric_map), "categories": len(categories)}


def _mark_representatives(conn: sqlite3.Connection) -> None:
    # Reuse the source generator's representative ranking exactly, including its tie-breaks.
    from representative import design_rank, general_rank

    for table, label in (("general", "variant"), ("design_config", "config")):
        groups: dict[str, list[dict[str, Any]]] = {}
        if table == "general":
            rows = conn.execute("SELECT * FROM general ORDER BY model_id, variant").fetchall()
            fields = [row[1] for row in conn.execute("PRAGMA table_info(general)")]
            metric_rows = conn.execute("SELECT model_id, variant, benchmark, metric, value FROM general_metric").fetchall()
            by_key: dict[tuple[str, str], dict[str, str]] = {}
            for model_id, variant, benchmark, metric, value in metric_rows:
                by_key.setdefault((model_id, variant), {})[f"or_{benchmark}_{metric}"] = str(value)
            for raw in rows:
                row = dict(zip(fields, raw))
                row.update(by_key.get((row["model_id"], row["variant"]), {}))
                groups.setdefault(row["model_id"], []).append(row)
            rank = general_rank
        else:
            rows = conn.execute("SELECT * FROM design_config ORDER BY model_id, config").fetchall()
            fields = [row[1] for row in conn.execute("PRAGMA table_info(design_config)")]
            categories = conn.execute("SELECT model_id, config, category, elo, win_rate, avg_generation_time_ms FROM design").fetchall()
            by_key: dict[tuple[str, str], dict[str, str]] = {}
            for model_id, config, category, elo, win, latency in categories:
                dest = by_key.setdefault((model_id, config), {})
                if elo is not None:
                    dest[f"da_{category}_elo"] = str(elo)
                if win is not None:
                    dest[f"da_{category}_win"] = str(win)
                if latency is not None:
                    dest[f"da_{category}_ms"] = str(latency)
            for raw in rows:
                row = dict(zip(fields, raw))
                row["da_prompt_mtok"] = row.pop("prompt_mtok")
                row["da_completion_mtok"] = row.pop("completion_mtok")
                row["da_tournaments"] = row.pop("tournaments")
                row.update(by_key.get((row["model_id"], row["config"]), {}))
                groups.setdefault(row["model_id"], []).append(row)
            rank = design_rank
        for model_id, choices in groups.items():
            winner = max(choices, key=lambda row: rank(row, list(row)))
            conn.execute(f"UPDATE {table} SET is_representative=1 WHERE model_id=? AND {label}=?",
                         (model_id, winner[label]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", help="benchmark JSON file, or '-' to read stdin")
    parser.add_argument("database", help="SQLite database to create or update")
    parser.add_argument("-v", "--verbose", action="store_true", help="print import counts")
    args = parser.parse_args()
    if args.snapshot == "-":
        obj = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    else:
        with open(args.snapshot, encoding="utf-8") as source:
            obj = json.load(source)
    records, meta = parse_snapshot(obj)
    counts = ingest(records, meta, args.database)
    if args.verbose:
        print("orbm2sql: " + ", ".join(f"{key}={value}" for key, value in counts.items()), file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2)
