"""Build a blinded 60-question independent-review packet from pre-seal material."""
import argparse
import json
from pathlib import Path
import random
import shutil

from p1.review_agreement import QUOTAS


def keyed(path):
    keyed_rows = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            key = row["id"]
            if not isinstance(key, str) or not key or key in keyed_rows:
                raise ValueError(f"{path.name}: expected unique nonempty question IDs")
            keyed_rows[key] = row
    return keyed_rows


def build(questions_path, answers_path, output, seed, exclude):
    questions = keyed(questions_path)
    answers = keyed(answers_path)
    groups = {kind: [] for kind in QUOTAS}
    for id in sorted(questions):
        question = questions[id]
        if id not in exclude:
            groups[question["kind"]].append(id)
    rng = random.Random(seed)
    sample = []
    for kind, quota in QUOTAS.items():
        if len(groups[kind]) < quota:
            raise ValueError(f"only {len(groups[kind])} eligible {kind} questions, need {quota}")
        sample.extend(rng.sample(groups[kind], quota))
    rng.shuffle(sample)
    private = []
    packet = []
    attachments = []
    for position, id in enumerate(sample, 1):
        question = questions[id]
        answer = answers.get(id, {}).get("answer")
        if not isinstance(answer, str) or answers[id].get("error"):
            raise ValueError(f"missing completed anonymous answer for {id}")
        alias = f"Q{position:02d}"
        paths = [(questions_path.parent / path).resolve(strict=True) for path in question["images"]]
        if not paths or not all(path.is_file() for path in paths):
            raise ValueError(f"missing review image for {id}")
        blind_paths = [f"images/{alias}-{index}{path.suffix.lower()}" for index, path in enumerate(paths, 1)]
        attachments.extend(zip(paths, blind_paths))
        private.append(dict(id=alias, question_id=id, kind=question["kind"]))
        packet.append(dict(id=alias, question=question["question"], images=blind_paths, anonymous_answer=answer,
                           evidence=None, standard_answer=None, correct=None, error_type=None))
    output.mkdir(parents=True, exist_ok=False)
    (output / "images").mkdir()
    for source, name in attachments:
        shutil.copyfile(source, output / name)
    for file, rows in (("review-packet.jsonl", packet), ("private-id-map.jsonl", private)):
        (output / file).write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
        )
    (output / "sample.json").write_text(json.dumps(dict(seed=seed, quotas=QUOTAS), indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("questions", "answers", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--exclude-map", type=Path, help="private ID map from the previous round, if any")
    args = parser.parse_args()
    try:
        exclude = ({row["question_id"] for row in keyed(args.exclude_map).values()}
                   if args.exclude_map else set())
        build(args.questions, args.answers, args.output, args.seed, exclude)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.exit(1, f"P1 review packet: {exc}\n")
