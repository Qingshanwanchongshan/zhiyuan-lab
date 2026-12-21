"""Validate P1 delivery counts and provenance before independent review and sealing."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

QUOTAS = {
    "sealed": {"scan": 120, "table": 60, "missing": 60},
    "dev": {"scan": 60, "table": 30, "missing": 30},
    "train": {"scan": 420, "table": 260, "replay": 64, "hard": 56},
}
SHA256 = re.compile(r"[0-9a-f]{64}")


def read_split(root, split):
    path = root / f"{split}.jsonl"
    with path.open(encoding="utf-8-sig") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate(root, scan_pairs):
    school_splits = {}
    document_splits = {}
    image_splits = {}
    all_ids = set()
    report = {}
    missing_hard = 0
    for split, target in QUOTAS.items():
        target = dict(target)
        if split == "train":
            target["scan"] = scan_pairs
        items = read_split(root, split)
        key = "bucket" if split == "train" else "kind"
        by_kind = Counter(item[key] for item in items)
        require(by_kind == target, f"{split} quota mismatch: {dict(by_kind)}; expected {target}")
        schools = Counter()
        documents = Counter()
        for item in items:
            item_id = item["id"]
            require(isinstance(item_id, str) and item_id and item_id not in all_ids,
                    f"invalid or duplicate id: {item_id}")
            all_ids.add(item_id)
            school, document, image = (item[name] for name in ("school_id", "pdf_sha256", "image_sha256"))
            require(school and item["url"] and isinstance(item["pdf_page"], int) and item["pdf_page"] > 0,
                    f"{item_id}: missing source metadata")
            require(SHA256.fullmatch(document) and SHA256.fullmatch(image), f"{item_id}: invalid hash")
            schools[school] += 1
            documents[document] += 1
            school_splits.setdefault(school, set()).add(split)
            for fingerprint, assignments, label in (
                (document, document_splits, "PDF"), (image, image_splits, "image")
            ):
                require(assignments.setdefault(fingerprint, split) == split,
                        f"{item_id}: {label} crosses splits")
            if split == "train" and item["bucket"] == "hard":
                error = item["error_type"]
                require(error in {"unsupported", "false_refusal"}, f"{item_id}: invalid hard example")
                require(all(item[field] for field in ("raw_output", "chosen", "evidence", "review_record")),
                        f"{item_id}: missing hard-example review evidence")
                if error == "unsupported":
                    require(item["reference_run"] and item["real_guess"] is True,
                            f"{item_id}: missing verified reference guess")
                    missing_hard += 1
        if split == "sealed":
            require(len(schools) >= 9 and len(documents) >= 25 and max(schools.values()) <= 30,
                    "sealed source or school limit failed")
        if split == "train":
            require(len(documents) >= 35 and max(documents.values()) <= 20 and max(schools.values()) <= 80,
                    "train source or school limit failed")
        report[split] = dict(count=len(items), kinds=dict(by_kind), schools=len(schools), pdfs=len(documents))
    require(all("sealed" not in splits or len(splits) == 1 for splits in school_splits.values()),
            "sealed school overlaps development or training")
    require(missing_hard <= 40, "hard bucket exceeds the missing-field cap")
    report["missing_hard_pairs"] = missing_hard
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scan-pairs", type=int, choices=(300, 420), required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(args.directory, args.scan_pairs), ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.exit(1, f"P1 delivery check: {exc}\n")
