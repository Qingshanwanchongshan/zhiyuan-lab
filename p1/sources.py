"""Check source isolation and summarize the five-source audited pilot."""
import argparse
from collections import Counter
import json
from pathlib import Path

from p1.evaluate import digest


def audit(rows, historical):
    by_hash = {}
    schools = {}
    for row in rows:
        partition = row["partition"]
        school = row["school_id"]
        if partition not in {"sealed", "dev", "train"} or not school or not row["url"]:
            raise ValueError("invalid source registration")
        fingerprint = digest(row["pdf"])
        if fingerprint in historical:
            raise ValueError(f"previously used PDF: {row['pdf']}")
        if fingerprint in by_hash:
            raise ValueError(f"duplicate PDF: {row['pdf']}")
        by_hash[fingerprint] = {**row, "pdf_sha256": fingerprint}
        schools.setdefault(school, set()).add(partition)
    if any("sealed" in splits and len(splits) > 1 for splits in schools.values()):
        raise ValueError("sealed school overlaps another partition")
    return list(by_hash.values())


def pilot(rows):
    cohort = [row for row in rows if "pilot" in row]
    if len(cohort) != 5:
        raise ValueError("pilot requires five distinct registered PDFs")
    totals = Counter()
    records = []
    for row in cohort:
        metrics = row["pilot"]
        if metrics["review_status"] != "approved":
            raise ValueError("pilot metrics need final-standard review")
        measured = {key: metrics[key] for key in (
            "scan_candidates", "scan_accepted", "table_candidates", "table_accepted",
            "missing_tested", "real_guesses", "annotation_minutes",
        )}
        if any(type(value) is not int or value < 0 for value in measured.values()):
            raise ValueError("pilot counts and minutes must be nonnegative integers")
        for accepted, tested in (("scan_accepted", "scan_candidates"),
                                 ("table_accepted", "table_candidates"),
                                 ("real_guesses", "missing_tested")):
            if measured[accepted] > measured[tested]:
                raise ValueError(f"{accepted} exceeds {tested}")
        if not metrics["review_record"]:
            raise ValueError("pilot review record is required")
        measured["download_bytes"] = Path(row["pdf"]).stat().st_size
        totals.update(measured)
        records.append({**row, "measured": measured})
    if not totals["scan_candidates"] or not totals["table_candidates"]:
        raise ValueError("pilot must cover scan and table")
    return {"sources": records, "totals": dict(totals)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", type=Path)
    parser.add_argument("--history", type=Path, action="append", required=True)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    history_paths = [path for root in args.history for path in root.rglob("*")
                     if path.is_file() and path.suffix.lower() == ".pdf"]
    if not history_paths:
        parser.error("history roots contain no PDFs")
    history = {digest(path) for path in history_paths}
    rows = [json.loads(line) for line in args.registry.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not rows:
        parser.error("registry contains no sources")
    audited = audit(rows, history)
    print(json.dumps(pilot(audited) if args.pilot else audited, ensure_ascii=False, indent=2))
