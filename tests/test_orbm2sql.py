import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "orbm2sql.py"


def record(source, model="OpenAI/GPT-5-2025-01-15", name="GPT-5 (default)", **fields):
    return {"source": source, "model_permaslug": model, "display_name": name, **fields}


def snapshot(as_of, include_second=True):
    records = [
        record("artificial-analysis", pricing={"prompt": 0.00001, "completion": 0.00002},
               intelligence_index=50, openness_index=72, coding_index=45),
        record("openrouter", benchmark_type="gpqa_diamond", primary_metric="accuracy",
               accuracy=0.6, accuracy_stddev=0.02, avg_cost_per_task=0.1,
               total_tasks=20, avg_latency_per_task_ms=500,
               last_run_timestamp="2025-01-19T00:00:00Z"),
        record("design-arena", category="website", elo=1200, win_rate=55,
               avg_generation_time_ms=800, tournament_stats={"total": 40},
               pricing={"prompt": 0.00003, "completion": 0.00004}),
        record("design-arena", category="code", elo=1250, win_rate=60,
               avg_generation_time_ms=700, tournament_stats={"total": 30}),
    ]
    if include_second:
        records.append(record("artificial-analysis", "Anthropic/Claude-3-20250101",
                              "Claude 3 (default)", intelligence_index=60,
                              pricing={"prompt": 0.00005, "completion": 0.00006}))
    return {"meta": {"as_of": as_of}, "data": records}


def run_ingest(snapshot_data, db_path, from_stdin=False):
    with tempfile.TemporaryDirectory() as tmp:
        input_path = Path(tmp) / "snapshot.json"
        input_path.write_text(json.dumps(snapshot_data), encoding="utf-8")
        snapshot_arg = "-" if from_stdin else str(input_path)
        return subprocess.run(
            [sys.executable, str(SCRIPT), snapshot_arg, str(db_path)],
            input=json.dumps(snapshot_data) if from_stdin else None,
            text=True, encoding="utf-8", capture_output=True,
        )


class IngestTests(unittest.TestCase):
    def test_shared_snapshot_parser_normalizes_array_and_wrapped_json(self):
        from common import parse_snapshot

        self.assertEqual(parse_snapshot([{"source": "openrouter"}]),
                         ([{"source": "openrouter"}], {}))
        self.assertEqual(parse_snapshot({"data": [{"source": "openrouter"}], "meta": None}),
                         ([{"source": "openrouter"}], {}))
        self.assertEqual(parse_snapshot({"data": [], "meta": {"as_of": "today"}}),
                         ([], {"as_of": "today"}))
        with self.assertRaisesRegex(ValueError, "data.*array"):
            parse_snapshot({"wrong": []})

    def test_general_builder_maps_fixed_aa_and_variable_openrouter_fields(self):
        from general import build_rows

        records = snapshot("2025-01-20T00:00:00Z")["data"]
        rows, columns, _ = build_rows(
            [row for row in records if row["source"] in ("artificial-analysis", "openrouter")]
        )
        row = next(r for r in rows if r["provider"] == "openai")
        self.assertEqual((row["aa_openness"], row["or_gpqa_acc"], row["or_gpqa_tasks"]),
                         (72, 0.6, 20))
        self.assertIn("or_gpqa_acc", columns)

    def test_design_builder_returns_category_tournament_counts(self):
        from design import build_rows

        records = [r for r in snapshot("2025-01-20T00:00:00Z")["data"]
                   if r["source"] == "design-arena"]
        rows, columns, tournaments, _ = build_rows(records)
        row = next(r for r in rows if r["provider"] == "openai")
        model_id = "openai/gpt-5"
        self.assertEqual((row["da_code_elo"], row["da_website_elo"]), (1250, 1200))
        self.assertEqual(tournaments[(model_id, "default", "code")], 30)
        self.assertEqual(tournaments[(model_id, "default", "website")], 40)
        self.assertIn("da_code_elo", columns)

    def test_migrates_v1_placeholder_provider_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "v1.sqlite"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("""CREATE TABLE provider (
                    provider_id TEXT PRIMARY KEY, country TEXT, confidence REAL,
                    country_notes TEXT)""")
                conn.execute("INSERT INTO provider VALUES ('openai', NULL, NULL, NULL)")
                conn.execute("PRAGMA user_version=1")

            result = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(result.returncode, 0, result.stderr)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (3,))
                self.assertEqual(conn.execute("SELECT provider_id, mapping_status FROM provider WHERE provider_id='openai'").fetchone(),
                                 ("openai", None))

    def test_v1_migration_refuses_to_discard_legacy_provider_annotations(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "annotated-v1.sqlite"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("""CREATE TABLE provider (
                    provider_id TEXT PRIMARY KEY, country TEXT, confidence REAL,
                    country_notes TEXT)""")
                conn.execute("INSERT INTO provider VALUES ('openai', 'USA', 0.9, 'legacy note')")
                conn.execute("PRAGMA user_version=1")

            result = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertNotEqual(result.returncode, 0)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (1,))
                self.assertEqual(conn.execute("SELECT country, confidence, country_notes FROM provider").fetchone(),
                                 ("USA", 0.9, "legacy note"))

    def test_dash_reads_snapshot_from_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "stdin.sqlite"
            result = run_ingest(snapshot("2025-01-20T00:00:00Z", include_second=False), db,
                                from_stdin=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM model").fetchone(), (1,))

    def test_ingests_normalized_models_and_benchmark_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "benchmarks.sqlite"
            result = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(result.returncode, 0, result.stderr)

            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("SELECT model_id FROM model ORDER BY model_id").fetchall(),
                                 [("anthropic/claude-3",), ("openai/gpt-5",)])
                self.assertEqual(conn.execute("SELECT aa_openness FROM general WHERE model_id='openai/gpt-5'").fetchone(), (72,))
                self.assertEqual(conn.execute("SELECT metric, value FROM general_metric WHERE model_id='openai/gpt-5' ORDER BY metric").fetchall(),
                                 [("acc", 0.6), ("cost_task", 0.1), ("latency_ms", 500), ("sd", 0.02), ("tasks", 20)])
                self.assertEqual(conn.execute("SELECT category, elo FROM design WHERE model_id='openai/gpt-5' ORDER BY category").fetchall(),
                                 [("code", 1250), ("website", 1200)])
                self.assertEqual(conn.execute("SELECT category, tournaments FROM design WHERE model_id='openai/gpt-5' ORDER BY category").fetchall(),
                                 [("code", 30), ("website", 40)])
                self.assertEqual(conn.execute("SELECT provider_id, org_id, mapping_status FROM provider ORDER BY provider_id").fetchall(),
                                 [("anthropic", None, None), ("openai", None, None)])
                self.assertIn("evidence", {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")})
                self.assertNotIn("research_metadata", {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")})
                self.assertNotIn("state_control_status", [row[1] for row in conn.execute("PRAGMA table_info(organization)")])
                self.assertNotIn("provider_id", [row[1] for row in conn.execute("PRAGMA table_info(evidence)")])
                summary_columns = {row[1] for row in conn.execute("PRAGMA table_info(benchmark_summary)")}
                self.assertTrue({"country", "mapping_status", "evidence_status", "model_id", "name"} <= summary_columns)
                self.assertNotIn("general_name", summary_columns)
                self.assertNotIn("provider", summary_columns)
                self.assertIn("provider_affiliation", {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")})
                self.assertEqual(conn.execute("SELECT count(*) FROM general WHERE is_representative=1").fetchone(), (2,))
                self.assertEqual(conn.execute("SELECT count(*) FROM design_config WHERE is_representative=1").fetchone(), (1,))
                self.assertIn("or_gpqa_acc", summary_columns)

    def test_rerun_refreshes_benchmarks_but_preserves_history_and_provider_classification(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "benchmarks.sqlite"
            first = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(first.returncode, 0, first.stderr)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("""INSERT INTO organization
                    (org_id, organization, control_entity, control_country, operating_country,
                     country_basis, evidence_status, notes)
                    VALUES ('openai', 'OpenAI', 'OpenAI Foundation', 'USA', 'USA',
                            'foundation governance', 3, 'Reviewed reference')""")
                conn.execute("""UPDATE provider SET org_id='openai', mapping_status=3,
                    affiliation_source_url='https://openai.com/our-structure/', notes='Publisher mapping'
                    WHERE provider_id='openai'""")
                conn.commit()
                first_seen = conn.execute("SELECT first_seen FROM model WHERE model_id='openai/gpt-5'").fetchone()[0]

            newer = snapshot("2025-02-01T00:00:00Z", include_second=False)
            newer["data"][1]["accuracy"] = 0.75
            newer["data"].append(record("openrouter", benchmark_type="novel_bench",
                                          primary_metric="f1_by_item", accuracy=None,
                                          primary_score=0.42,
                                          last_run_timestamp="2025-01-31T00:00:00Z"))
            second = run_ingest(newer, db)
            self.assertEqual(second.returncode, 0, second.stderr)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM model").fetchone(), (2,))
                self.assertEqual(conn.execute("SELECT first_seen, last_seen FROM model WHERE model_id='openai/gpt-5'").fetchone(),
                                 (first_seen, "2025-02-01T00:00:00Z"))
                self.assertEqual(conn.execute("SELECT org_id, mapping_status, affiliation_source_url, notes FROM provider WHERE provider_id='openai'").fetchone(),
                                 ("openai", 3, "https://openai.com/our-structure/", "Publisher mapping"))
                self.assertEqual(conn.execute("SELECT control_country, evidence_status, notes FROM organization WHERE org_id='openai'").fetchone(),
                                 ("USA", 3, "Reviewed reference"))
                self.assertEqual(conn.execute("SELECT value FROM general_metric WHERE model_id='openai/gpt-5' AND metric='acc'").fetchone(), (0.75,))
                self.assertEqual(conn.execute("SELECT value FROM general_metric WHERE model_id='openai/gpt-5' AND benchmark='novel_bench' AND metric='f1_item'").fetchone(), (0.42,))
                self.assertIn("or_novel_bench_f1_item", [row[1] for row in conn.execute("PRAGMA table_info(benchmark_summary)")])
                self.assertEqual(conn.execute("SELECT count(*) FROM general WHERE model_id='anthropic/claude-3'").fetchone(), (0,))

    def test_failed_snapshot_does_not_replace_existing_benchmark_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "benchmarks.sqlite"
            good = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(good.returncode, 0, good.stderr)
            invalid = snapshot("2025-02-01T00:00:00Z")
            invalid["data"][0]["model_permaslug"] = "missing-separator"
            result = run_ingest(invalid, db)
            self.assertNotEqual(result.returncode, 0)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("""CREATE TRIGGER reject_metric BEFORE INSERT ON general_metric
                    BEGIN SELECT RAISE(ABORT, 'test transaction failure'); END""")
                conn.commit()
            failing_update = snapshot("2025-02-01T00:00:00Z")
            failing_update["data"][1]["accuracy"] = 0.75
            result = run_ingest(failing_update, db)
            self.assertNotEqual(result.returncode, 0)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("SELECT value FROM general_metric WHERE model_id='openai/gpt-5' AND metric='acc'").fetchone(), (0.6,))
                self.assertEqual(conn.execute("SELECT count(*) FROM model").fetchone(), (2,))
                self.assertEqual(conn.execute("SELECT last_seen FROM model WHERE model_id='openai/gpt-5'").fetchone(),
                                 ("2025-01-20T00:00:00Z",))

    def test_benchmark_summary_script_writes_wide_csv_with_historical_models_and_left_joins(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            db = work / "benchmarks.sqlite"
            result = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(result.returncode, 0, result.stderr)
            # The executable export script writes CSV to stdout, not a file.
            export = subprocess.run(
                [str(ROOT / "gen-benchmark-summary.sh"), str(db)],
                cwd=work, text=True, encoding="utf-8", capture_output=True,
            )
            self.assertEqual(export.returncode, 0, export.stderr)
            rows = list(csv.DictReader(export.stdout.splitlines()))
            self.assertFalse((work / "orbm.csv").exists())
            self.assertEqual([row["model_id"] for row in rows], ["anthropic/claude-3", "openai/gpt-5"])
            self.assertEqual(rows[1]["or_gpqa_acc"], "0.6")
            self.assertEqual(rows[0]["or_gpqa_acc"], "")
            self.assertIn("da_website_elo", rows[1])
            self.assertIn("country", rows[1])
            self.assertIn("mapping_status", rows[1])
            self.assertIn("evidence_status", rows[1])

            affiliation = subprocess.run(
                [str(ROOT / "gen-provider-affiliation.sh"), str(db)],
                cwd=work, text=True, encoding="utf-8", capture_output=True,
            )
            self.assertEqual(affiliation.returncode, 0, affiliation.stderr)
            providers = list(csv.DictReader(affiliation.stdout.splitlines()))
            self.assertEqual([row["provider_id"] for row in providers], ["anthropic", "openai"])
            self.assertIn("control_entity", providers[0])
            self.assertIn("affiliation_source_url", providers[0])

    def test_v2_migration_converts_provider_mapping_status_and_removes_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "v2.sqlite"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript("""
                    CREATE TABLE organization (
                        org_id TEXT PRIMARY KEY, organization TEXT NOT NULL,
                        control_entity TEXT, control_country TEXT, operating_country TEXT,
                        country_basis TEXT, evidence_status INTEGER, notes TEXT);
                    CREATE TABLE provider (
                        provider_id TEXT PRIMARY KEY, org_id TEXT REFERENCES organization(org_id),
                        mapping_status TEXT NOT NULL, affiliation_source_url TEXT, notes TEXT);
                    CREATE INDEX provider_org_idx ON provider(org_id);
                    CREATE TABLE research_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO organization VALUES ('acme','Acme','Acme','USA','USA','issuer',3,'note');
                    INSERT INTO provider VALUES ('verified','acme','verified','https://a.test','v');
                    INSERT INTO provider VALUES ('supported','acme','supported','https://b.test','s');
                    INSERT INTO provider VALUES ('tentative','acme','tentative','https://c.test','t');
                    INSERT INTO provider VALUES ('unresolved',NULL,'unresolved',NULL,NULL);
                    INSERT INTO research_metadata VALUES ('checked_on','2026-12-04');
                    PRAGMA user_version=2;
                """)

            result = run_ingest(snapshot("2025-01-20T00:00:00Z"), db)
            self.assertEqual(result.returncode, 0, result.stderr)
            with closing(sqlite3.connect(db)) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (3,))
                self.assertEqual(conn.execute("SELECT provider_id,mapping_status FROM provider WHERE provider_id IN ('verified','supported','tentative','unresolved') ORDER BY provider_id").fetchall(),
                                 [("supported", 2), ("tentative", 1), ("unresolved", None), ("verified", 3)])
                self.assertNotIn("research_metadata", {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")})
                self.assertEqual(conn.execute("SELECT control_country,evidence_status FROM organization WHERE org_id='acme'").fetchone(),
                                 ("USA", 3))
                self.assertEqual(conn.execute("SELECT control_country,mapping_status,evidence_status FROM provider_affiliation WHERE provider_id='verified'").fetchone(),
                                 ("USA", 3, 3))


if __name__ == "__main__":
    unittest.main()
