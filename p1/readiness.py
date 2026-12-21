"""Collect the signed-off P0/P1 artifacts that permit a P2 launch."""
import argparse
import json
from pathlib import Path

from p1.evaluate import digest
from p1.validate_delivery import validate

ROOT = Path(__file__).resolve().parent
PILOT_ROOT = ROOT.parent / "training-runs" / "p1-v1.1"
REQUIRED = ("train.jsonl", "dev.jsonl", "sealed.jsonl", "review-summary.json", "preregistration.md")
SEEDS = (42, 43, 44)
CHECKPOINTS = {420: (25, 50, 75, 100), 300: (21, 42, 64, 85)}


def load_object(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def valid_review(review):
    kappa = review.get("kappa")
    return (review.get("questions") == 60 and type(kappa) in (int, float)
            and 0.70 <= kappa <= 1 and review.get("gate_passed") is True)


def delivery_hashes(data_dir):
    return {
        **{name: digest(data_dir / name) for name in REQUIRED},
        "p1/scoring.py": digest(ROOT / "scoring.py"),
        "p1/test_scoring.py": digest(ROOT / "test_scoring.py"),
    }


def readiness(data_dir, p0_report, smoke_status, scan_pairs):
    blockers = []

    def read(path):
        try:
            return load_object(path)
        except (OSError, ValueError) as exc:
            blockers.append(f"{path.name}: {exc}")
            return {}

    p0 = read(p0_report)
    if p0.get("independent_input_gates_met") is not True:
        blockers.append("P0 independent input quality and resource gates are not verified")
    if not (data_dir / "input-config.json").is_file():
        blockers.append("missing frozen input-config.json")
    elif p0.get("input_config_sha256") != digest(data_dir / "input-config.json"):
        blockers.append("frozen input-config.json is not bound to the P0 acceptance report")
    smoke = read(smoke_status)
    if smoke.get("state") != "complete":
        blockers.append("ordinary train-path gradient preflight is incomplete")
    missing = [name for name in (*REQUIRED, "seal.json") if not (data_dir / name).is_file()]
    if missing:
        blockers.append(f"missing P1 artifacts: {', '.join(missing)}")
    else:
        try:
            validate(data_dir, scan_pairs)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            blockers.append(str(exc))
        seal = read(data_dir / "seal.json")
        review = read(data_dir / "review-summary.json")
        if not valid_review(review):
            blockers.append("sealed review did not verify 60 items and kappa at least 0.70")
        score_hashes = delivery_hashes(data_dir)
        hashes = seal.get("sha256")
        if not isinstance(hashes, dict) or any(hashes.get(name) != value for name, value in score_hashes.items()):
            blockers.append("seal does not match the delivery artifacts and scorer")
    steps = CHECKPOINTS[scan_pairs]
    return {
        "ready": not blockers,
        "blockers": blockers,
        "proposed_run": {
            "scan_pairs": scan_pairs, "total_pairs": scan_pairs + 380, "seeds": SEEDS,
            "steps_per_seed": steps[-1], "checkpoints": steps, "batch": 8,
            "pure_training_seconds_estimate": len(SEEDS) * steps[-1] * 32,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("--p0-report", type=Path, required=True)
    parser.add_argument("--smoke-status", type=Path, default=PILOT_ROOT / "train-preflight-status.json")
    parser.add_argument("--scan-pairs", type=int, choices=(300, 420), required=True)
    args = parser.parse_args()
    result = readiness(args.data_dir, args.p0_report, args.smoke_status, args.scan_pairs)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["ready"] else 1)
