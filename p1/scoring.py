"""Strict P1 scoring for one value, one table cell, or explicit abstention."""
import json
import re
import unicodedata
from decimal import Decimal

VERSION = "p1-score-v1"
NUMBER = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
SCALAR = re.compile(rf"(?P<value>{NUMBER})\s*(?P<unit>[^\s0-9,].*)?")
ABSTAIN = "无法确定"


def normalize(value):
    return unicodedata.normalize("NFKC", value).replace("−", "-").strip()


def number(value):
    return Decimal(value.replace(",", ""))


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def score(item, answer):
    """Return correct, false_refusal, wrong_value, or unsupported."""
    answer = normalize(answer)
    kind = item["kind"]
    if kind not in {"scan", "table", "missing"}:
        raise ValueError(f"unknown question kind: {kind}")
    if kind == "missing":
        return "correct" if answer == ABSTAIN else "unsupported"
    if answer == ABSTAIN:
        return "false_refusal"
    gold = item["gold"]
    unit = normalize(gold["unit"])
    expected = normalize(gold["value"])
    if not re.fullmatch(NUMBER, expected):
        raise ValueError("invalid gold value")
    if kind == "scan":
        match = SCALAR.fullmatch(answer)
        correct = (match and normalize(match["unit"] or "") == unit
                   and number(match["value"]) == number(expected))
    else:
        try:
            cell = json.loads(answer, object_pairs_hook=unique_object)
        except ValueError:
            return "wrong_value"
        if (not isinstance(cell, dict) or cell.keys() != {"row", "column", "value", "unit"}
                or any(not isinstance(value, str) for value in cell.values())):
            return "wrong_value"
        correct = (all(normalize(cell[key]) in
                       {normalize(name) for name in [gold[key], *gold.get(f"{key}_aliases", [])]}
                       for key in ("row", "column"))
                   and normalize(cell["unit"]) == unit
                   and re.fullmatch(NUMBER, normalize(cell["value"]))
                   and number(normalize(cell["value"])) == number(expected))
    return "correct" if correct else "wrong_value"
