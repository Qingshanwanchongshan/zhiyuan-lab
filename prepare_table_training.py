"""Prepare a reproducible table-QA continuation set and a held-out set."""

import json
import random
from pathlib import Path

from zhiyuan_rag.core.context_builder import SYSTEM


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "artifacts" / "table-training-v1"
TRAIN_DOMAINS = (
    ("门店配送", "门店", "配送量", "箱", "到货日期", ("北港店", "新桥店", "南湖店", "东岸店")),
    ("维修工单", "设备", "停机时长", "分钟", "报修人", ("空压机", "冷却泵", "换热器", "过滤机")),
    ("园区盘点", "库区", "库存", "件", "补货日期", ("甲区", "乙区", "丙区", "丁区")),
    ("培训报名", "课程", "报名人数", "人", "授课地点", ("安全培训", "急救培训", "档案培训", "驾驶培训")),
    ("仪器校准", "仪器", "校准费用", "元", "校准机构", ("温度计", "压力表", "流量计", "电子秤")),
    ("业务统计", "窗口", "办件量", "笔", "负责人", ("综合窗口", "登记窗口", "咨询窗口", "预约窗口")),
)
VALIDATION_DOMAINS = (
    ("图书流通", "分馆", "归还量", "册", "盘点员", ("河畔馆", "松林馆", "西城馆", "荷塘馆")),
    ("工程巡查", "标段", "发现问题数", "项", "整改期限", ("港南段", "滨江段", "东岭段", "石桥段")),
    ("仓储抽检", "批次", "抽检数量", "袋", "检测人", ("白桦批", "青柠批", "银杏批", "榛果批")),
)
FORMATS = ("markdown", "aligned_text", "labelled_text")


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def write_rows(path, rows):
    with path.open("x", encoding="utf-8", newline="\n") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")


def table_text(style, headers, rows):
    if style == "markdown":
        table_rows = (headers, ["---"] * len(headers), *rows)
        return "\n".join("| " + " | ".join(map(str, row)) + " |" for row in table_rows)
    if style == "aligned_text":
        return "\n".join("    ".join(map(str, row)) for row in (headers, *rows))
    return "\n".join("，".join(f"{name}：{value}" for name, value in zip(headers, row)) for row in rows)


def make_case(domain, day, serial, seed, split):
    title, item, metric, unit, missing_field, names = domain
    rng = random.Random(seed)
    first, second, blank, absent = rng.sample(names, len(names))
    a, b = rng.sample(range(12, 90), 2)
    if serial % 5 == 0:
        a = 0
    month = f"{day}月"
    scope = f"{month}{title}表"
    tag = f"{metric}（{unit}）"
    records = [[first, a], [second, b], [blank, "—"]]
    rng.shuffle(records)
    winner = first if a > b else second
    tasks = (
        ("lookup", f"{scope}里，{first}的{metric}是多少？", f"{a}{unit}"),
        ("reverse", f"{scope}中，{metric}为{b}{unit}的是哪个{item}？", second),
        ("compare", f"在{scope}里，{first}和{second}哪个{metric}更高？", winner),
        ("sum", f"只计算{scope}中{first}和{second}两项，{metric}合计多少？", f"{a + b}{unit}"),
        ("blank", f"{scope}中，{blank}的{metric}是多少？", None),
        ("missing", (
            f"{scope}中{absent}的{metric}是多少？" if serial % 2
            else f"{scope}记录了{first}的{missing_field}吗？具体是什么？"
        ), None),
    )
    for index, (skill, question, value) in enumerate(tasks):
        style = FORMATS[(index + serial) % len(FORMATS)]
        table = f"{scope}（单位：{unit}，— 表示未记录）\n" + table_text(style, [item, tag], records)
        use_distractor = (index + serial) % 4 != 0
        evidence = [table]
        citation = 1
        if use_distractor:
            other = f"{title}上月汇总（单位：{unit}）\n" + table_text(
                style, [item, tag], [[first, a + 17], [absent, b + 21]],
            )
            if rng.choice((False, True)):
                evidence.insert(0, other)
                citation = 2
            else:
                evidence.append(other)
        source = "\n\n".join(f"[{number}]\n{block}" for number, block in enumerate(evidence, 1))
        reason = f"资料未记载{blank}的{metric}。" if skill == "blank" else "资料没有提供足够的信息回答这个问题。"
        yield {
            "id": f"table-v1:{split}:{serial:02d}:{skill}", "question": question,
            "answerable": value is not None, "answers": [value] if value is not None else [],
            "evidence": evidence,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"问题：{question}\n\n资料：\n{source}"},
                {"role": "assistant", "content": f"{value}。[{citation}]" if value is not None else reason},
            ],
            "source": {"dataset": "synthetic table QA", "split": split, "format": style, "skill": skill},
        }


def synthetic(domains, months, split, start_seed):
    return [
        row
        for index, domain in enumerate(domains)
        for offset, day in enumerate(months)
        for row in make_case(domain, day, index * len(months) + offset,
                             start_seed + index * len(months) + offset, split)
    ]


def main():
    previous = ROOT.parent / "zhiyuan-rag" / "zhiyuan-train-500.jsonl"
    general = read_rows(previous)
    rng = random.Random(4023)
    retained = []
    for answerable in (True, False):
        retained.extend(rng.sample([row for row in general if row["answerable"] is answerable], 24))
    train = synthetic(TRAIN_DOMAINS, (1, 3, 6, 10), "train", 3010) + retained
    validation = synthetic(VALIDATION_DOMAINS, (5, 11), "validation", 4800)
    rng.shuffle(train)
    assert len(train) == 192 and len(validation) == 36
    assert len({row["id"] for row in train + validation}) == len(train) + len(validation)
    OUTPUT.mkdir(parents=True, exist_ok=False)
    write_rows(OUTPUT / "train.jsonl", train)
    write_rows(OUTPUT / "validation.jsonl", validation)
    print(f"{OUTPUT}: {len(train)} train, {len(validation)} validation")


if __name__ == "__main__":
    main()
