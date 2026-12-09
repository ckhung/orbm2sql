# orbm2sql

`orbm2sql` imports OpenRouter benchmark snapshots into SQLite and exports CSV
reports to help you filter, sort, and plot models.

It also keeps three nearly static provider-research tables: provider namespaces,
the organizations they map to, and evidence supporting country/control claims.

Python uses only the standard library. The export scripts need the `sqlite3`
command-line program.

## Quick start

Import the included snapshot and write a model summary:

```sh
./orbm2sql.py -v orbm.json orbm.sqlite
./gen-benchmark-summary.sh orbm.sqlite > benchmark-summary.csv
```

For the provider/organization report:

```sh
./gen-provider-affiliation.sh orbm.sqlite > provider-affiliation.csv
```

To fetch a new snapshot:
```sh
export OPENROUTER_API_KEY=sk-or-v1-210fed...
curl -fsS -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  'https://openrouter.ai/api/v1/benchmarks' > orbm.json
./orbm2sql.py -v orbm.json orbm.sqlite
```

The importer also accepts `-` as the input path and reads UTF-8 JSON from
standard input:

```sh
curl -fsS -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  'https://openrouter.ai/api/v1/benchmarks' |
  ./orbm2sql.py -v - orbm.sqlite
```

## A sample filtering program and a bubble chart

See [OpenRouter Model Comparison, v26b](https://ckhung.github.io/scatplot/?c=llm/or26b.json)
for a sample bubble chart. The `or26b.csv` dataset was made with:

```sh
python3 filter/hermes-coding.py < benchmark-summary.csv | \
  mlr --csv filter 'is_not_empty($intelligence_agent_score) && is_not_empty($coding_score)' > or26b.csv
```

ChatGPT was given the header of `benchmark-summary.csv` and asked to choose
columns useful for coding with Hermes Agent, combine them into two scores, and
keep the scores alongside provider, model ID, country, `aa_openness`, and
prices. It produced `filter/hermes-coding.py`; Miller (`mlr`) then removes rows
missing either score so they can be plotted.

These scores are heuristics, not universal rankings. A removed row may still
contain a model worth considering.

## What's in the JSON

`orbm.json` is a list of observations, not one complete record per model. The
same model can appear in Artificial Analysis, in several OpenRouter benchmark
runs, and again for multiple Design Arena categories.
Each observation has a `source` tag and a `model_permaslug`;
the importer uses those to determine which table it lands into.

## The database

![ER diagram of the orbm2sql database](ordb-schema.png)

The picture shows how the tables connect. `schema.sql` creates schema version 3.
The benchmark snapshot is a flat list of observations; the database groups those
observations by the kind of information they contain.

`model` is the long-lived list of models. Its key, `model_id`, is the canonical
provider/model name. The importer lowercases both parts and removes recognized
release-date suffixes, so dated observations can land on the same model row.
This is useful for comparison, but it can combine distinct releases; keep the
original JSON if you need release-level identity.

The provider tables are separate from the benchmark observations and are
manually researched. `provider` maps the namespace before `/` in a model ID to
an `organization`; `control_country` is the country attributed to its controlling
entity, where that is known.
`evidence` stores the URLs, excerpts, and check dates that support the
association claims. People who prefer or want to avoid models controlled
by certain countries (for example, models trained with CCP ideology)
may find this information somewhat helpful.

### The sources

The observations come from three distinct sources,
and fields associated with each source are prefixed accordingly:
Artificial Analysis (`aa_`), OpenRouter (`or_`), and Design Arena (`da_`).

`general` stores the fixed Artificial Analysis fields when available. It has one
row per `(model_id, variant)`, since a model can have several tested variants.
A row can still exist for an OpenRouter-only variant; its `aa_` fields are then
NULL. In this snapshot, the `default` row for `openai/gpt-5.6-luna` has no
non-NULL `aa_` fields; its benchmark results are in `general_metric`.
For example, `deepseek/deepseek-v4-flash` has two variants `high` and `max` tested,
while `openai/gpt-5.6-luna` has two variants `default` and `max` tested.
<!--
SELECT model_id, variant
FROM general
WHERE model_id IN (
    SELECT model_id
    FROM general
    GROUP BY model_id
    HAVING COUNT(*) > 1
)
ORDER BY model_id, variant;
-->
Each result contains capability indices, prices, a display label,
the representative-row flag, and several fields prefixed with `aa_`
such as `aa_code`.

`general_metric` holds benchmark results from OpenRouter.
It is keyed by `(model_id, variant, benchmark, metric)`,
not only because different variants of a model may be tested,
but also because each row contains just a single metric from a single benchmark.
For example, `anthropic/claude-opus-5` has two variants `default` and `max` tested,
and so does `z-ai/glm-5.3-flash`,
while the `default` variant of `openai/gpt-5.6-luna`
has these metric results `acc`, `cost_task`, `latency_ms`, `tasks` from the `browsecomp` benchmark,
and similar metric results from `dsqa`. This snapshot also has `widesearch` rows
for that same variant.
<!--
sqlite3 -header -column orbm.sqlite "
SELECT model_id, variant, benchmark, metric, value
FROM general_metric
WHERE model_id = 'openai/gpt-5.6-luna' AND variant = 'default'
ORDER BY benchmark, metric;
"
-->

`design_config` stores model/configuration-level information from Design Arena,
such as the configuration label, prices, and tournament count. `design` stores
the results for each `(model_id, config, category)` combination: Elo, win rate,
latency, and category tournament count. A model's website result and code
result are separate rows, even when they share one configuration.

For example, these rows all belong to one model and configuration, but cover
different Design Arena categories:

| model_id | config | category | Elo | win rate | generation ms |
|---|---|---|---:|---:|---:|
| `anthropic/claude-opus-5` | `default` | `3d` | 1306 | 59.6 | 337024 |
| `anthropic/claude-opus-5` | `default` | `asciiart` | 1332 | 67.4 | 259510 |
| `anthropic/claude-opus-5` | `default` | `codecategories` | 1370 | 56.8 | 318019 |

<!--
sqlite3 -header -column orbm.sqlite "
SELECT model_id, config, category, elo, win_rate,
       avg_generation_time_ms, tournaments
FROM design
WHERE model_id = 'anthropic/claude-opus-5'
ORDER BY config, category;
"
-->

The model-summary view pivots those rows into wide CSV columns for easy filtering and plotting.

### Provider status and country notes

`provider.mapping_status` describes the provider-namespace-to-organization
match. `organization.evidence_status` describes the evidence for the
organization's country/control attribution. Both use the same evidence grades:

- `3` — verified
- `2` — supported
- `1` — tentative
- `NULL` — unresolved

These are categories, not probabilities. The registry covers 50 provider
namespaces and has 60 evidence records: 48 primary-source records and 12
directory/context records. The OpenRouter provider directory helps find candidate
organizations; it is not primary proof of corporate control. This is screening
research, not legal due diligence. A country tag is not a claim about a model's
ideology or behavior.

Country basis matters: incorporation, operating location, headquarters, and
ultimate control are different things. Read `country_basis` and the notes rather
than treating every country value as the same claim.

### Notes on some columns

The `aa_openness` field can help filter for models with greater openness. It
reflects Artificial Analysis's assessment of availability (such as API access,
open weights, and licensing) and transparency about a model's methods and data.

If you want to include or exclude models based on attributed country
(for example, to exclude models trained with CCP ideology), use
`country` together with `mapping_status` and `evidence_status`.
Be warned that this is a screen based on the provider organization's
attribution, not proof of a model's training data, ideology, or behavior.
Treat NULL or tentative entries as unknown/weak evidence,
not as evidence for the opposite conclusion.

The importer does not bundle or copy a second static set of provider data from
`provider.sqlite`. Keep the populated `orbm.sqlite` as the curated working
database. The schema can be created for a new database, but newly observed
providers start with NULL status and no organization mapping until they are
added.

### Import and representative rows

The importer parses the whole snapshot before writing, preserves each model's
`first_seen`, updates `last_seen`, and refreshes benchmark tables in a
transaction. Provider and organization research is left untouched. Models that
disappear from a later snapshot stay in the registry, with empty benchmark
cells. A failed import rolls back its benchmark changes.

General and Design Arena representative rows are selected using the existing
`general.py`, `design.py`, and `representative.py` rules; different variants or
configurations are not averaged together. These rankings use completeness and
benchmark-specific tie-breakers. They are practical selection heuristics, not a
single universal measure of model quality.

Prices are source currency units per million tokens. OpenRouter task costs are
not token prices. Missing values remain NULL, not zero.

## CSV export

`benchmark_summary` is the numerical/categorical model projection, retaining
`model_id`, model `name`, the organization's control-country attribution
(`country`), both status codes, numeric benchmark/pricing fields, and
categorical fields such as general variant and Design Arena configuration. It
keeps models with incomplete coverage through LEFT JOINs and orders by
`model_id`. Generate the CSV to stdout (default database `orbm.sqlite`):

```sh
./gen-benchmark-summary.sh [database] > benchmark-summary.csv
```

The importer rebuilds `benchmark_summary` with deterministic column ordering:
wide `or_<benchmark>_<metric>` columns and pivoted
`da_<category>_{elo,win,ms}` columns reflect the current snapshot. It orders by
`model_id`; redundant `provider`, `general_name`, and display-name columns are
omitted.

`provider_affiliation` is the descriptive provider view. It includes
organization, control/operating country, country basis, statuses, affiliation
source URL, and notes. Generate it with:

```sh
./gen-provider-affiliation.sh [database] > provider-affiliation.csv
```

Provider mappings and organization annotations can be edited manually; snapshot
imports preserve them:

```sh
sqlite3 orbm.sqlite "UPDATE organization SET control_country='USA', evidence_status=3, notes='Reviewed reference' WHERE org_id='openai';"
sqlite3 orbm.sqlite "UPDATE provider SET org_id='openai', mapping_status=3, affiliation_source_url='https://openai.com/our-structure/' WHERE provider_id='openai';"
```

Keep `country_basis` explicit: incorporation, operating location, and ultimate
control are not interchangeable. A country tag is an organizational screening
signal, not a claim that every model has a uniform value system.

## Tests

Run the offline integration tests with:

```sh
python3 -m unittest tests.test_orbm2sql -v
```

They cover file and stdin ingestion, schema migrations, normalized tables,
both stdout CSV scripts, reruns, preserved provider annotations/history, and
rollback on failure.
