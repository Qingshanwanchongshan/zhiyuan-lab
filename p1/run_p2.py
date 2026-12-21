"""Prepare the gated P2 feature and training workers from a sealed P1 delivery."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from p1.evaluate import INSTRUCTIONS, PROMPT_VERSION, digest
from p1.readiness import CHECKPOINTS, PILOT_ROOT, SEEDS, load_object, readiness
from p1.validate_delivery import read_split

REPO = Path(__file__).resolve().parents[1]
WORKER = REPO / "training-runs" / "dpo-vision-hard-20261207" / "run_vision.py"


@contextmanager
def exclusive_run(output):
    with (output / "launch.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def verified_inputs(data, p0, scan_pairs):
    report = readiness(data, p0, PILOT_ROOT / "train-preflight-status.json", scan_pairs)
    if not report["ready"]:
        raise ValueError("\n".join(report["blockers"]))
    spec = load_object(data / "input-config.json")["training"]
    budget, context = spec["image_tokens"], spec["context"]
    if type(budget) is not int or type(context) is not int or not 20 <= budget < context:
        raise ValueError("invalid frozen training image token budget or context")
    rows = read_split(data, "train")
    weights_hash = spec.get("token_weights_sha256")
    token_weights = {}
    if weights_hash is not None:
        weights_path = data / "token-weights.json"
        if digest(weights_path) != weights_hash:
            raise ValueError("token-weights.json differs from the frozen configuration")
        token_weights = load_object(weights_path)
        if set(token_weights) != {row["id"] for row in rows}:
            raise ValueError("token weights must cover every training ID exactly once")
    for row in rows:
        if row.get("review_state") != "approved" or not row.get("reviewer"):
            raise ValueError(f"{row['id']}: training pair lacks approval")
        if (len(row["images"]) != 1 or not isinstance(row["chosen"], str) or not row["chosen"].strip()
                or not isinstance(row["rejected"], str) or not row["rejected"].strip()
                or row["chosen"] == row["rejected"]):
            raise ValueError(f"{row['id']}: expected one image and distinct nonempty responses")
        image = (data / row["images"][0]).resolve(strict=True)
        if digest(image) != row["image_sha256"]:
            raise ValueError(f"{row['id']}: training image hash mismatch")
        fmt = row.get("response_format", "table" if row["bucket"] == "table" else "scan")
        row.update(image=str(image), split=row["bucket"], p2_prompt=f"{row['question']}\n{INSTRUCTIONS[fmt]}")
        if weights_hash is not None:
            entry = token_weights[row["id"]]
            row["external_token_weights"] = [entry[key] for key in ("chosen", "rejected")]
            if any(not isinstance(vector, list) or not vector or
                   any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in vector)
                   for vector in row["external_token_weights"]):
                raise ValueError(f"{row['id']}: invalid token weights")
    weights = WORKER.parent.parent / "dpo-20261207" / "01-pilot" / "adapter"
    base = REPO.parent / "models" / "Qwen3-VL-8B-Instruct-small-shards"
    adapter_identity = {name: digest(weights / name) for name in ("adapter_config.json", "adapter_model.safetensors")}
    if adapter_identity != spec["pilot_sha256"]:
        raise ValueError("local pilot adapter differs from frozen training configuration")
    base_identity = {str(path.relative_to(base)): digest(path) for path in sorted(base.glob("*.json"))}
    shards = load_object(base / "model.safetensors.index.json")["weight_map"]
    actual_shards = {name: digest(base / name) for name in sorted(set(shards.values()))}
    if actual_shards != spec["base_shards_sha256"]:
        raise ValueError("local model shards differ from frozen training inventory")
    identity_fields = {
        "worker_sha256": digest(WORKER),
        "launcher_sha256": digest(Path(__file__)),
        "data_sha256": digest(data / "train.jsonl"),
        "input_sha256": digest(data / "input-config.json"),
        "adapter_sha256": adapter_identity,
        "base_configs_sha256": base_identity,
        "base_shards_sha256": actual_shards,
        "seeds": list(SEEDS),
        "checkpoints": list(CHECKPOINTS[scan_pairs]),
        "batch": 8,
        "beta": 0.1,
        "lr": 1e-5,
        "image_tokens": budget,
        "context": context,
        "prompt_version": PROMPT_VERSION,
        "prompts": INSTRUCTIONS,
        "streamed_layers": 24,
        "token_weights_sha256": weights_hash,
    }
    identity = hashlib.sha256(json.dumps(identity_fields, sort_keys=True).encode()).hexdigest()
    return {"identity": identity, **identity_fields}, rows


def worker_inputs():
    output = Path(os.environ["ZHIYUAN_P2_OUTPUT"])
    spec, rows = verified_inputs(Path(os.environ["ZHIYUAN_P2_DATA"]), Path(os.environ["ZHIYUAN_P2_P0"]),
                                 int(os.environ["ZHIYUAN_P2_SCAN_PAIRS"]))
    if load_object(output / "training-spec.json") != spec:
        raise ValueError("P2 execution spec differs from the frozen launch spec")
    for row in rows:
        name = hashlib.sha256(row["id"].encode()).hexdigest() + ".pt"
        row["feature_path"] = str(output / "features" / name)
    return output, spec, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--p0-report", required=True, type=Path)
    parser.add_argument("--scan-pairs", type=int, choices=(300, 420), required=True)
    parser.add_argument("--rewards-only", action="store_true", help="extract Cat-PO rewards without updating weights")
    args = parser.parse_args()
    try:
        spec, _ = verified_inputs(args.data, args.p0_report, args.scan_pairs)
        output = args.output.resolve()
        if args.rewards_only and output == args.data.resolve():
            raise ValueError("reward extraction requires a separate output directory")
        output.mkdir(parents=True, exist_ok=True)
        environment = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(filter(None, [str(REPO), os.environ.get("PYTHONPATH")])),
            "ZHIYUAN_P2_DATA": str(args.data.resolve()),
            "ZHIYUAN_P2_P0": str(args.p0_report.resolve()),
            "ZHIYUAN_P2_SCAN_PAIRS": str(args.scan_pairs),
            "ZHIYUAN_P2_OUTPUT": str(output),
            "ZHIYUAN_STREAMED_LAYERS": "24",
        }
        with exclusive_run(output):
            path = output / "training-spec.json"
            if path.exists():
                if load_object(path) != spec:
                    raise ValueError("output directory is already bound to a different training run")
            else:
                with path.open("x", encoding="utf-8") as stream:
                    json.dump(spec, stream, indent=2)
            for phase in ("p2-features", "p2-rewards" if args.rewards_only else "p2-train"):
                subprocess.run([sys.executable, str(WORKER), phase], check=True, env=environment, cwd=REPO)
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"P2 launch stopped: {exc}\n")


if __name__ == "__main__":
    main()
