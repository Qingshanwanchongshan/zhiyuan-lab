"""Compare complete paired P1 evaluations and select checkpoints on development data."""
from collections import Counter
from math import comb
from random import Random

ERRORS = ("false_refusal", "wrong_value", "unsupported")
KINDS = ("scan", "table", "missing")


def paired_outcomes(questions, baseline, candidate):
    ids = {row["id"]: row["kind"] for row in questions}
    if not ids or len(ids) != len(questions) or not set(ids.values()) <= set(KINDS):
        raise ValueError("expected unique scored questions with known kinds")

    def indexed(rows):
        index = {row["id"]: row.get("outcome") for row in rows}
        if len(index) != len(rows) or index.keys() != ids.keys():
            raise ValueError("evaluation must contain each question exactly once")
        if not set(index.values()) <= {"correct", *ERRORS}:
            raise ValueError("evaluation contains an unscored or failed request")
        return index

    control, trial = indexed(baseline), indexed(candidate)
    wins = sum(control[id] != "correct" and trial[id] == "correct" for id in ids)
    losses = sum(trial[id] != "correct" and control[id] == "correct" for id in ids)
    before, after = Counter(control.values()), Counter(trial.values())
    return {
        "n": len(ids), "wins": wins, "losses": losses, "net": wins - losses,
        "control_correct": before["correct"], "candidate_correct": after["correct"],
        "error_deltas": {key: after[key] - before[key] for key in ERRORS},
        "missing_unsupported": sum(ids[id] == "missing" and trial[id] == "unsupported" for id in ids),
    }


def infer(report, *, draws=10000, seed=42):
    """Two-sided exact McNemar and paired percentile bootstrap, in percentage points."""
    n, wins, losses = (report[key] for key in ("n", "wins", "losses"))
    discordant = wins + losses
    p = min(1.0, 2 * sum(comb(discordant, k) for k in range(min(wins, losses) + 1)) / (2 ** discordant))
    rng = Random(seed)
    # The empirical paired differences consist of gains (+1), losses (-1), and zeroes.
    weights = (wins, losses, n - discordant)
    samples = sorted(100 * sum(rng.choices((1, -1, 0), weights, k=n)) / n for _ in range(draws))
    return {**report, "mcnemar_exact_p": p, "disagreement_rate": discordant / n,
            "delta_ci95_pp": [samples[round((draws - 1) * q)] for q in (0.025, 0.975)],
            "ci_method": "paired percentile bootstrap", "bootstrap_seed": seed, "bootstrap_draws": draws}


def choose_checkpoint(questions, baseline, per_step):
    if Counter(row["kind"] for row in questions) != {"scan": 60, "table": 30, "missing": 30}:
        raise ValueError("checkpoint selection requires the 120-item development cohort")
    results = {step: paired_outcomes(questions, baseline, answers) for step, answers in per_step.items()}
    feasible = [step for step, result in results.items() if max(result["error_deltas"].values()) <= 0]
    step = min(feasible, key=lambda step: (-results[step]["candidate_correct"], step)) if feasible else None
    return {"selected_step": step, "checkpoints": results}


def choose_development_candidates(questions, baseline, by_seed):
    selections = {seed: choose_checkpoint(questions, baseline, steps) for seed, steps in by_seed.items()}
    eligible = {seed: value["selected_step"] for seed, value in selections.items()
                if value["selected_step"] is not None}
    main = min(
        eligible,
        key=lambda seed: (-selections[seed]["checkpoints"][eligible[seed]]["candidate_correct"], eligible[seed], seed),
    ) if eligible else None
    return {"main_seed": main, "by_seed": selections}


def input_gate(questions, control, candidate):
    if Counter(row["kind"] for row in questions) != {"scan": 120, "table": 60, "missing": 60}:
        raise ValueError("input acceptance requires the complete 240-item sealed cohort")
    result = infer(paired_outcomes(questions, control, candidate))
    return {
        **result,
        "input_gate_passed": (result["net"] >= 12 and max(result["error_deltas"].values()) <= 0
                              and result["missing_unsupported"] <= 1),
        "zero_missing_unsupported": result["missing_unsupported"] == 0,
    }


def training_gate(questions, control, by_seed, development, *, old_image_delta, text_delta):
    if Counter(row["kind"] for row in questions) != {"scan": 120, "table": 60, "missing": 60}:
        raise ValueError("training acceptance requires the complete 240-item sealed cohort")
    selections = development["by_seed"]
    main_seed = development["main_seed"]
    if len(by_seed) != 3 or by_seed.keys() != selections.keys() or main_seed not in selections:
        raise ValueError("sealed evaluation requires three registered seeds and a selected main candidate")
    if selections[main_seed]["selected_step"] is None:
        raise ValueError("main candidate must have passed development selection")
    reports = {seed: infer(paired_outcomes(questions, control, answers)) for seed, answers in by_seed.items()}
    main = reports[main_seed]
    positive = sum(result["net"] > 0 and selections[seed]["selected_step"] is not None
                   for seed, result in reports.items())
    checks = {
        "main_positive": main["net"] > 0,
        "at_least_two_seeds_positive": positive >= 2,
        "no_error_increase": max(main["error_deltas"].values()) <= 0,
        "old_image_no_decline": old_image_delta >= 0,
        "text_no_decline": text_delta >= 0,
    }
    directional = main["net"] > 0 and main["delta_ci95_pp"][0] <= 0 <= main["delta_ci95_pp"][1]
    return {
        "main_seed": main_seed, "per_seed": reports, "positive_seeds": positive,
        "checks": checks, "release_retest_eligible": all(checks.values()),
        "directional_only": directional, "retain_control": directional or not all(checks.values()),
        "missing_release_gate_passed": main["missing_unsupported"] == 0,
    }
