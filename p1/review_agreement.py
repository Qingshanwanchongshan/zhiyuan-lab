"""Report agreement from independently coded, matched pre-adjudication results."""
import argparse
from collections import Counter
import json
from pathlib import Path
import random

QUOTAS = {"scan": 30, "table": 15, "missing": 15}


def kappa(pairs):
    count = len(pairs)
    observed = sum(a == b for a, b in pairs) / count
    left = sum(a for a, _ in pairs) / count
    right = sum(b for _, b in pairs) / count
    expected = left * right + (1 - left) * (1 - right)
    return None if expected == 1 else (observed - expected) / (1 - expected)


def agreement(rows, *, draws=10000, seed=42):
    ids = [row["id"] for row in rows]
    if len(ids) != len(set(ids)) or Counter(row["kind"] for row in rows) != QUOTAS:
        raise ValueError("expected 60 unique IDs split 30 scan, 15 table and 15 missing")
    if any(type(row[key]["correct"]) is not bool or not isinstance(row[key]["error_type"], str)
           for row in rows for key in ("a", "b")):
        raise ValueError("each review requires Boolean correct and string error_type")
    pairs = [(row["a"]["correct"], row["b"]["correct"]) for row in rows]
    point = kappa(pairs)
    rng = random.Random(seed)
    strata = [[pair for row, pair in zip(rows, pairs) if row["kind"] == kind] for kind in QUOTAS]
    estimates = []
    if point is not None:
        for _ in range(draws):
            sample = [pair for group in strata for pair in rng.choices(group, k=len(group))]
            estimate = kappa(sample)
            if estimate is not None:
                estimates.append(estimate)
    estimates.sort()
    interval = ([estimates[round((len(estimates) - 1) * p)] for p in (0.025, 0.975)]
                if estimates else None)
    eligible_errors = [row for row in rows if not row["a"]["correct"] or not row["b"]["correct"]]
    matching_errors = sum(not row["a"]["correct"] and not row["b"]["correct"]
                          and row["a"]["error_type"] == row["b"]["error_type"] for row in eligible_errors)
    return dict(
        questions=len(rows), kappa=point, ci95=interval,
        ci_method="stratified paired percentile bootstrap", bootstrap_seed=seed,
        bootstrap_draws=draws, defined_bootstrap_draws=len(estimates),
        raw_agreement=sum(a == b for a, b in pairs) / len(rows),
        error_type_agreement=matching_errors / len(eligible_errors) if eligible_errors else None,
        error_type_agreement_count=matching_errors, error_type_agreement_denominator=len(eligible_errors),
        gate_passed=point is not None and point >= 0.70,
    )


def reviewer_rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    by_id = {row["id"]: row for row in rows}
    if len(rows) != len(by_id):
        raise ValueError(f"{path.name}: duplicate review ID")
    return by_id


def join_reviews(id_map, left, right):
    if id_map.keys() != left.keys() or id_map.keys() != right.keys():
        raise ValueError("both reviewers must return every packet ID exactly once")
    result = []
    for alias, original in id_map.items():
        pair = {"a": left[alias], "b": right[alias]}
        for review in pair.values():
            if not review.get("evidence") or not review.get("standard_answer"):
                raise ValueError(f"{alias}: missing independent evidence or standard answer")
            if review.get("correct") is False and not review.get("error_type"):
                raise ValueError(f"{alias}: incorrect verdict needs an error type")
        result.append({"id": original["question_id"], "kind": original["kind"], **pair})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="paired JSONL, or private ID map with --review-files")
    parser.add_argument("--review-files", type=Path, nargs=2, metavar=("REVIEW_A", "REVIEW_B"))
    args = parser.parse_args()
    try:
        input_rows = reviewer_rows(args.input)
        if args.review_files:
            rows = join_reviews(input_rows, *(reviewer_rows(path) for path in args.review_files))
        else:
            rows = list(input_rows.values())
        print(json.dumps(agreement(rows), ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.exit(1, f"P1 agreement check: {exc}\n")
