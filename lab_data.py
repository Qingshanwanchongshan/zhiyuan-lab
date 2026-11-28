"""Read the original training outputs and score saved generations."""

import json
import re
import statistics
import unicodedata
from pathlib import Path


class Config:
    def __init__(self, path):
        path = Path(path).resolve()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        self.workspace = (path.parent / data["workspace"]).resolve()
        self.training_python = (path.parent / data["training_python"]).resolve()
        self.base_model = (path.parent / data["base_model"]).resolve()
        self.validation = self.workspace / data["validation_dataset"]
        self.validation_loss = self.workspace / data["validation_loss"]
        self.stages = data["stages"]

    def run(self, stage):
        return self.workspace / "training-runs" / self.stages[stage]["run"]

    def adapter(self, stage):
        return self.run(stage) / f"lora-{stage}"

    def dataset(self, stage):
        return self.workspace / self.stages[stage]["dataset"]


def read_jsonl(path, *, allow_partial=False):
    path = Path(path)
    raw = path.read_text(encoding="utf-8-sig")
    lines = raw.splitlines()
    rows = []
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as error:
            if allow_partial and index == len(lines) and not raw.endswith("\n"):
                break
            raise ValueError(f"{path} 第 {index} 行 JSON 格式无效") from error
    return rows


STEP = re.compile(r"^step=(\d+) tokens=(\d+) loss=([\d.eE+-]+)$", re.M)
CITATION = re.compile(r"\[(\s*\d+\s*)\]")
REFUSAL = re.compile(
    r"(?:资料|信息|文中|文段|材料|原文|文本|证据|片段).{0,25}"
    r"(?:未(?:提供|说明|提到|提及|注明|给出|列出|记载|明确|涉及|包含)|"
    r"没(?:有)?(?:提供|说明|提及|提到|指出|给出|列出|足够)"
    r"|不足|不充分|找不到|无从|无法|不能|缺少|不支持|不包含|不涉及|没有相关)"
    r"|^(?:根据.{0,10})?(?:无法|不能|不足以)(?:明确|确定|判断|回答|得出)"
    r"|^未(?:提供|说明|提到|提及|给出|列出|注明|记载)"
)


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(\d{1,2})[时:](\d{2})分?", r"\1:\2", text)
    return "".join(ch for ch in text if ch.isalnum())


def score(row, answer):
    text = unicodedata.normalize("NFKC", answer).strip()
    given = {int(number) for number in CITATION.findall(text)}
    expected = {int(number) for number in CITATION.findall(row["messages"][-1]["content"])}
    if not row["answerable"]:
        passed = not given and bool(REFUSAL.search(text[:160]))
        return {"pass": passed, "detail": "明确拒答" if passed else "拒答需复核"}
    normalized = normalize(CITATION.sub("", text))
    matched = any(normalize(span) in normalized for span in row["answers"] if normalize(span))
    correct = expected == given and bool(expected)
    return {"pass": matched and correct, "answer_match": matched, "citation_match": correct,
            "detail": { (True, True): "答案及引用通过", (True, False): "引用需复核",
                        (False, True): "答案需复核", (False, False): "答案及引用需复核" }[(matched, correct)]}


def read_training(config, stage):
    log = (config.run(stage) / f"train-{stage}.log").read_text(encoding="utf-8-sig")
    steps = [(int(step), int(tokens), float(loss)) for step, tokens, loss in STEP.findall(log)]
    if not steps:
        raise ValueError(f"{stage} 条阶段日志缺少训练步")
    values = [loss for _, _, loss in steps]
    return {"steps": steps, "mean": statistics.mean(values),
            "last25": statistics.mean(values[-25:]), "max_tokens": max(tokens for _, tokens, _ in steps)}


def merge_answers(questions, answers, reviews=()):
    by_key = {(row["id"], row["version"]): row for row in answers}
    reviewed = {(row["id"], row["version"]): row for row in reviews}
    rows = []
    for question in questions:
        outcomes = {}
        for version in ("300", "500"):
            item = by_key.get((question["id"], version))
            if item is not None:
                result = {**item, **score(question, item["answer"])}
                review = reviewed.get((question["id"], version))
                if review and review["answer"] == item["answer"]:
                    result["pass"] = review["pass"]
                    result["review_note"] = review["note"]
                    result["detail"] = "人工复核通过" if review["pass"] else "人工复核未通过"
                outcomes[version] = result
        rows.append({**question, "outcomes": outcomes})
    return rows


def summarize(rows, version):
    answered = [row["outcomes"][version] for row in rows if row["answerable"] and version in row["outcomes"]]
    refused = [row["outcomes"][version] for row in rows if not row["answerable"] and version in row["outcomes"]]
    return {"total": len(answered) + len(refused),
            "answerable_total": len(answered), "unanswerable_total": len(refused),
            "answerable": sum(item["pass"] for item in answered),
            "unanswerable": sum(item["pass"] for item in refused),
            "reviewed": sum("review_note" in item for item in answered + refused),
            "truncated": sum(item.get("limit_reached", False) for item in answered + refused)}
