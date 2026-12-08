# orbm2sql

`orbm2sql` turns an OpenRouter benchmark JSON snapshot into a local SQLite
database and two CSV reports. Use the model report to filter, sort, or plot
benchmarks; use the provider report to inspect the organization and evidence
behind a provider-country tag.

Python uses only the standard library. The export scripts need the `sqlite3`
command-line program. `jq` is only needed if you fetch a fresh snapshot.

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
  'https://openrouter.ai/api/v1/benchmarks' | jq '.data' > orbm.json
./orbm2sql.py -v orbm.json orbm.sqlite
```

The importer also accepts `-` as the input path and reads UTF-8 JSON from
standard input:

```sh
curl -fsS -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  'https://openrouter.ai/api/v1/benchmarks' | jq '.data' |
  ./orbm2sql.py -v - orbm.sqlite
```

## A sample filtering program and a bubble chart

See [OpenRouter Model Comparison, v26b](https://ckhung.github.io/scatplot/?c=llm/or26b.json) for a sample bubble chart. The dataset or26b.csv was created by the following command:
```
python3 filter/hermes-coding.py < benchmark-summary.csv | mlr --csv filter 'is_not_empty($intelligence_agent_score) && is_not_empty($coding_score)' > or26b.csv
```
ChatGPT was given the header of benchmark-summary.csv , and asked to (1) select relevant columns for choosing LLM's to drive a Hermes Agent mainly for coding (2) summarize them into two scores (3) preserve only the resulting scores along with the model provider and model id (separated), country , aa_openness, and pricing information. It then produced the program hermes-coding.py . Miller/mlr was used to remove rows that cannot be plotted. Note that (1) the score is a heuristic, not an objective universal ranking. (2) Removed rows might contain models that are worth consideration.

## What's in the JSON

`orbm.json` is a list of observations, not one complete record per model. The
same model can appear in Artificial Analysis, in several OpenRouter benchmark
runs, and again for multiple Design Arena categories.

The included snapshot has 1,858 records: 260 Artificial Analysis, 300
OpenRouter, and 1,298 Design Arena records. Those counts describe this snapshot
only; they change with later snapshots. Each object has a `source` tag and a
`model_permaslug`; the importer uses those to route and associate the record.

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

The provider tables are a separate, manually researched layer. `provider` maps
the namespace before `/` in a model ID to an `organization`, which is
possibly (or verified to be) regulated/controlled by the `control_country`.
`evidence` stores the URLs, excerpts, and check dates that support the
association claims. People who prefer or want to avoid models controlled
by certain countries (for example, models trained with CCP ideology)
may find this information useful.

### Why `general` and `general_metric` are separate

Despite its broad-sounding name, `general` holds the fixed Artificial Analysis
fields for each `(model_id, variant)`: capability indices, prices, a display
label, and the representative-row flag. Fields such as `aa_openness` come from
Artificial Analysis.

`general_metric` holds the OpenRouter benchmark results—not Artificial Analysis
or Design Arena results. An OpenRouter observation names a benchmark and
provides metrics such as accuracy, cost per task, standard deviation, latency,
or task count. Each available result becomes a row keyed by
`(model_id, variant, benchmark, metric)`, with its number in `value`.

The split is practical. Artificial Analysis provides a fairly stable set of
named fields; OpenRouter can add benchmarks and metrics at any time. Keeping the
latter in rows avoids adding a new, mostly-empty column to `general` whenever a
benchmark appears. The model-summary view pivots those rows into wide CSV columns
for easy filtering and plotting.

### The Design Arena tables

Design Arena observations are category-specific. `design_config` stores what
applies to a model configuration as a whole, such as its label, prices, and
tournament count. `design` stores the scores for each configuration/category
pair: Elo, win rate, latency, and tournament count. For example, a model's
website result and code result are separate `design` rows, while they can share
one `design_config` row. In short: Artificial Analysis goes to `general`,
OpenRouter to `general_metric`, and Design Arena to `design_config` plus `design`.

### Provider status and country notes

`provider.mapping_status` describes the provider-namespace-to-organization
match. `organization.evidence_status` describes the evidence for the
organization's country/control attribution. Both use the same evidence grades:

- `3` — verified
- `2` — supported
- `1` — tentative
- `NULL` — unresolved

These are categories, not probabilities. The initial registry covers 50
provider namespaces (checked 2026-12-04) and has 30 evidence records: 18
primary-source records and 12 directory/context records. The OpenRouter provider
directory helps find candidate organizations; it is not primary proof of
corporate control. This is screening research, not legal due diligence. A
country tag is not a claim about a model's ideology or behavior.

Country basis matters: incorporation, operating location, headquarters, and
ultimate control are different things. Read `country_basis` and the notes rather
than treating every country value as the same claim.

### Notes on some columns

The `aa_openness` field can be used for filtering rows based on
(1) availability: the ability to use a model via API,
self-hosting through open weights, and use freely
with permissive licensing (2) transparency: the degree to which
a model's methodology and data have been disclosed, shared,
and permissively licensed.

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
