#!/usr/bin/env python3
"""Shared helpers for orbm2sql."""
from __future__ import annotations
import csv, json, re, sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

PRICE_SCALE = Decimal("1000000")


def parse_snapshot(obj: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if isinstance(obj, list):
        records, meta = obj, {}
    elif isinstance(obj, dict) and isinstance(obj.get("data"), list):
        records, meta = obj["data"], obj.get("meta") or {}
    else:
        raise ValueError("expected a JSON array or an object containing a 'data' array")
    if any(not isinstance(row, dict) for row in records):
        raise ValueError("snapshot data must be an array of objects")
    if not isinstance(meta, dict):
        raise ValueError("snapshot meta must be an object")
    return records, meta


def load_records() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return parse_snapshot(json.load(sys.stdin))


def number(value: Any) -> Any:
    if value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            d = Decimal(value)
            return int(d) if d == d.to_integral_value() else float(d)
        except (InvalidOperation, ValueError):
            return value
    return value


def price(value: Any) -> Any:
    if value is None:
        return None
    try:
        d = Decimal(str(value)) * PRICE_SCALE
        return int(d) if d == d.to_integral_value() else float(d)
    except (InvalidOperation, ValueError):
        raise ValueError(f"invalid price value: {value!r}")


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def _date_token(token: str) -> bool:
    """Recognize compact MMDD and YYMM release-date suffixes."""
    if not token.isdigit() or len(token) != 4:
        return False
    a, b = int(token[:2]), int(token[2:])
    return (1 <= a <= 12 and 1 <= b <= 31) or (20 <= a <= 29 and 1 <= b <= 12)


def strip_date(name: str) -> str:
    """Remove terminal release-date markers, including markers before config labels."""
    s = (name or "").strip()
    # Human-readable month/year labels, e.g. (May '25), (Sep '25).
    s = re.sub(r"\s*\((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+'?\d{2,4}\)", "", s, flags=re.I)
    # Month-year shorthand at the end, e.g. 09-2025.
    s = re.sub(r"\s+(?:0[1-9]|1[0-2])-20\d{2}$", "", s)
    # Compact date before a trailing mode word, e.g. Kimi K2 0905 Preview.
    s = re.sub(r"\s+(\d{4})(?=\s+(?:Preview|Reasoning|Thinking|Non[- ]reasoning)\b)",
               lambda m: "" if _date_token(m.group(1)) else m.group(0), s, flags=re.I)
    # Remove a compact date immediately before a trailing configuration in parentheses.
    s = re.sub(r"\s*\((\d{4})\)(?=\s*\([^()]*\)\s*$)",
               lambda m: "" if _date_token(m.group(1)) else m.group(0), s)
    s = re.sub(r"\s+(\d{4})(?=\s*\([^()]*\)\s*$)",
               lambda m: "" if _date_token(m.group(1)) else m.group(0), s)
    # Terminal date forms: YYYY-MM-DD, YYYYMMDD, YYMMDD, MM-DD, MMDD, YYMM.
    patterns = (
        r"\s*\(\d{4}-\d{2}-\d{2}\)$",
        r"[-_ ]\d{4}-\d{2}-\d{2}$",
        r"[-_ ]\d{8}$",
        r"[-_ ]\d{6}$",
        r"[-_ ]\d{2}[-_]\d{2}$",
        r"[-_ ](?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$",
        r"[-_ ]2\d(?:0[1-9]|1[0-2])$",
        r"\s*\((?:\d{4})\)$",
    )
    for pat in patterns:
        s = re.sub(pat, "", s)
    return re.sub(r"\s+", " ", s).strip(" -_")



def release_code(permaslug: str) -> str | None:
    """Return a compact MMDD/YYMM release suffix when present in a raw model slug."""
    raw = permaslug.split("/", 1)[-1]
    m = re.search(r"(?:^|[-_])(\d{8}|\d{6}|\d{4})$", raw)
    if m:
        token = m.group(1)
        if len(token) == 8:
            return token[4:]
        if len(token) == 6:
            return token[2:]
        return token if _date_token(token) else None
    m = re.search(r"(?:^|[-_])(0[1-9]|1[0-2])[-_](0[1-9]|[12]\d|3[01])$", raw)
    if m:
        return m.group(1) + m.group(2)
    return None


def release_rank(permaslug: str) -> int:
    """Sortable YYYYMMDD-like rank for dated raw model slugs; undated ranks as zero."""
    raw = permaslug.split("/", 1)[-1]
    m = re.search(r"(?:^|[-_])(\d{8}|\d{6}|\d{4})$", raw)
    if not m:
        return 0
    token = m.group(1)
    if len(token) == 8:
        return int(token)
    if len(token) == 6 and 20 <= int(token[:2]) <= 29:
        return int("20" + token)
    if len(token) == 4 and 20 <= int(token[:2]) <= 29 and 1 <= int(token[2:]) <= 12:
        return int("20" + token + "00")
    return 0


def split_model(permaslug: str) -> tuple[str, str]:
    if "/" not in permaslug:
        raise ValueError(f"model_permaslug lacks provider/model separator: {permaslug!r}")
    provider, model = permaslug.split("/", 1)
    return provider.lower(), strip_date(model).lower()


def identity(permaslug: str, display_name: str | None = None) -> tuple[str, str, str]:
    provider, model = split_model(permaslug)
    return provider, model, strip_date(display_name or model)


def _base_name(s: str) -> str:
    return re.sub(r"^[^:]+:\s*", "", strip_date(s)).strip()


def _tokens(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _base_name(s).lower())


def _explicit_config(name: str) -> str | None:
    """Return a recognized terminal config label, not a product alias in parentheses."""
    s = _base_name(name)
    m = re.search(r"\(([^()]*)\)\s*$", s)
    if not m:
        return None
    label = slug(m.group(1))
    known = {
        "high", "low", "medium", "xhigh", "max", "none", "minimal", "default",
        "thinking", "reasoning", "non_reasoning", "edit", "distilled", "distilled_edit",
        "oss", "oct_preview", "design_skill_medium", "max_default_fallback",
        "xhigh_default_fallback", "vision", "chatgpt", "decisions",
    }
    return label if label in known else None


def _single_config(name: str) -> str:
    """Infer a config from a single display name when it has an explicit suffix."""
    explicit = _explicit_config(name)
    if explicit:
        return explicit
    s = _base_name(name)
    tail = re.search(r"\b(Thinking|Reasoning|Non[- ]reasoning|High|Low|Medium|Xhigh|Max|Minimal|Default|Edit|Distilled(?: Edit)?|Vision)\s*$", s, re.I)
    return slug(tail.group(1)) if tail else "default"


def labels_for_names(names: list[str]) -> dict[str, str]:
    """Assign stable variant/config labels from display-name differences within a model."""
    cleaned = sorted({strip_date(n) for n in names if n})
    if not cleaned:
        return {}
    if len(cleaned) == 1:
        return {cleaned[0]: _single_config(cleaned[0])}
    token_lists = [_tokens(n) for n in cleaned]
    prefix = 0
    while all(len(t) > prefix and t[prefix] == token_lists[0][prefix] for t in token_lists):
        prefix += 1
    if prefix < 2:
        prefix = 0
    out = {}
    for name, toks in zip(cleaned, token_lists):
        explicit = _explicit_config(name)
        suffix = toks[prefix:]
        label = explicit or ("_".join(suffix) if suffix else "default")
        out[name] = label or "default"
    return out


def write_csv(rows: list[dict[str, Any]], columns: list[str]) -> None:
    w = csv.DictWriter(sys.stdout, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


def report(verbose: bool, records: list[dict[str, Any]], rows: list[dict[str, Any]],
           columns: list[str], meta: dict[str, Any], notes: list[str] = ()) -> None:
    if not verbose:
        return
    counts = Counter(r.get("source", "<missing>") for r in records)
    lines = [f"orbm2sql: {len(rows)} rows, {len(columns)} columns",
             "input records: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
             f"snapshot as_of: {meta.get('as_of', '<not supplied>')}"]
    lines.extend(notes)
    print("\n".join(lines), file=sys.stderr)
