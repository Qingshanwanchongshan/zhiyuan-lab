"""Seal an independently reviewed P1 delivery after running the scorer tests."""
import argparse
import json
from pathlib import Path
import sys
import unittest

from p1.readiness import delivery_hashes, load_object, valid_review
from p1.validate_delivery import read_split, validate


def seal(directory, scan_pairs):
    data = validate(directory, scan_pairs)
    if not valid_review(load_object(directory / "review-summary.json")):
        raise ValueError("independent review of 60 items must pass Cohen's kappa gate")
    for row in read_split(directory, "train"):
        if row.get("review_state") != "approved" or not row.get("reviewer"):
            raise ValueError(f"{row['id']}: training pair has no approval")
    if not (directory / "preregistration.md").read_text(encoding="utf-8-sig").strip():
        raise ValueError("preregistration is empty")
    suite = unittest.defaultTestLoader.loadTestsFromName("p1.test_scoring")
    if not unittest.TextTestRunner(stream=sys.stderr).run(suite).wasSuccessful():
        raise ValueError("scorer tests did not pass")
    manifest = {"scan_pairs": scan_pairs, "inventory": data, "sha256": delivery_hashes(directory)}
    with (directory / "seal.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scan-pairs", required=True, choices=(300, 420), type=int)
    args = parser.parse_args()
    try:
        seal(args.directory, args.scan_pairs)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"P1 seal stopped: {exc}\n")
