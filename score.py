
#!/usr/bin/env python3
"""
Reduce benchmark-summary.csv for Hermes Agent model comparison.

Usage:
    python3 hermes-scores.py < benchmark-summary.csv > hermes.csv

Scores:
    intelligence_agent_score: 0-100
    coding_score:             0-100

Prices:
    input:  merged AA/DA input price
    output: merged AA/DA output price

Model ID:
    provider/model_id -> provider + model_id

Warnings:
    Price discrepancies greater than 10% go to stderr.

Missing benchmark values are ignored, with remaining weights
renormalized for each model.
"""

import csv
import sys
import math


# ------------------------------------------------------------
# Scoring weights
# ------------------------------------------------------------

INTEL_WEIGHTS = {
    "aa_intel": 0.25,
    "aa_agent": 0.20,
    "aa_engineering": 0.10,
    "aa_decision": 0.10,
    "aa_multilingual": 0.05,
    "or_gpqa_acc": 0.10,
    "or_hle_acc": 0.05,
    "or_browsecomp_acc": 0.05,
    "or_dsqa_acc": 0.025,
    "or_tau_airline_acc": 0.05,
    "or_widesearch_f1_item": 0.025,
}

CODE_WEIGHTS = {
    "aa_code": 0.40,
    "da_codecategories_elo": 0.30,
    "da_website_elo": 0.20,
    "da_uicomponent_elo": 0.10,
}


# ------------------------------------------------------------
# Output schema
# ------------------------------------------------------------

OUTPUT_COLUMNS = [
    "provider",
    "model_id",
    "country",
    "aa_openness",
    "intelligence_agent_score",
    "coding_score",
    "input",
    "output",
]


# ------------------------------------------------------------
# Utility functions
# ------------------------------------------------------------

def number(value):
    """Convert CSV value to float; missing/invalid -> None."""

    if value is None or not str(value).strip():
        return None

    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def split_model_id(value):
    """Split provider/model_id at the first slash."""

    if not value:
        return "", ""

    if "/" not in value:
        return "", value

    provider, model = value.split("/", 1)
    return provider, model


def percentile_ranks(values):
    """
    Convert raw metric values to percentile ranks (0-100).

    Higher values are better.
    Ties receive average ranks.
    Missing values remain None.
    A single valid observation receives 50.
    """

    valid = sorted(
        (value, index)
        for index, value in enumerate(values)
        if value is not None
    )

    result = [None] * len(values)
    n = len(valid)

    if n == 0:
        return result

    i = 0

    while i < n:
        j = i + 1

        while j < n and valid[j][0] == valid[i][0]:
            j += 1

        rank = (i + j - 1) / 2

        percentile = (
            50.0 if n == 1
            else 100.0 * rank / (n - 1)
        )

        for k in range(i, j):
            result[valid[k][1]] = percentile

        i = j

    return result


def weighted_score(row_index, weights, ranked, available):
    """Calculate weighted score with missing-value renormalization."""

    numerator = 0.0
    denominator = 0.0

    for column, weight in weights.items():

        if column not in available:
            continue

        value = ranked[column][row_index]

        if value is None:
            continue

        numerator += value * weight
        denominator += weight

    if denominator == 0:
        return None

    return numerator / denominator


# ------------------------------------------------------------
# Price merging
# ------------------------------------------------------------

def merge_price(row, aa_col, da_col, model_id, label):
    """
    Merge AA and DA prices.

    - Only AA available: use AA.
    - Only DA available: use DA.
    - Both available: use arithmetic mean.
    - Difference > 10%: emit warning to stderr.
    """

    aa = number(row.get(aa_col))
    da = number(row.get(da_col))

    if aa is None:
        return da

    if da is None:
        return aa

    average = (aa + da) / 2

    if average != 0:
        difference = abs(aa - da) / abs(average)

        if difference > 0.10:
            print(
                f"WARNING: {model_id}: {label} prices differ "
                f"by {difference:.1%} "
                f"(AA={aa}, DA={da})",
                file=sys.stderr,
            )

    return average


# ------------------------------------------------------------
# Main processing
# ------------------------------------------------------------

def main():

    reader = csv.DictReader(sys.stdin)

    if not reader.fieldnames:
        raise SystemExit("ERROR: CSV header not found")

    columns = set(reader.fieldnames)

    if "model_id" not in columns:
        raise SystemExit(
            "ERROR: Required column 'model_id' not found"
        )

    rows = list(reader)

    # Read benchmark metrics.
    metric_columns = set(INTEL_WEIGHTS) | set(CODE_WEIGHTS)

    raw = {
        col: [
            number(row.get(col))
            for row in rows
        ]
        for col in metric_columns
        if col in columns
    }

    # Normalize each metric independently.
    ranked = {
        col: percentile_ranks(values)
        for col, values in raw.items()
    }

    # Prepare CSV writer.
    writer = csv.DictWriter(
        sys.stdout,
        fieldnames=OUTPUT_COLUMNS,
        extrasaction="ignore",
    )

    writer.writeheader()

    # Process models.
    for i, row in enumerate(rows):

        output = {}

        original_id = row.get("model_id", "")
        provider, model_id = split_model_id(original_id)

        output["provider"] = provider
        output["model_id"] = model_id

        output["country"] = row.get("country", "")
        output["aa_openness"] = row.get("aa_openness", "")

        # Intelligence / agent score.
        intel = weighted_score(
            i,
            INTEL_WEIGHTS,
            ranked,
            raw,
        )

        # Coding score.
        code = weighted_score(
            i,
            CODE_WEIGHTS,
            ranked,
            raw,
        )

        output["intelligence_agent_score"] = (
            f"{intel:.2f}" if intel is not None else ""
        )

        output["coding_score"] = (
            f"{code:.2f}" if code is not None else ""
        )

        # Merge input prices.
        input_price = merge_price(
            row,
            "aa_prompt_mtok",
            "da_prompt_mtok",
            original_id,
            "input",
        )

        # Merge output prices.
        output_price = merge_price(
            row,
            "aa_completion_mtok",
            "da_completion_mtok",
            original_id,
            "output",
        )

        output["input"] = (
            f"{input_price:.6g}" if input_price is not None else ""
        )

        output["output"] = (
            f"{output_price:.6g}" if output_price is not None else ""
        )

        writer.writerow(output)


if __name__ == "__main__":
    main()

