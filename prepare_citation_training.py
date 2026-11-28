"""Prepare a continuation set for citation-aware QLoRA."""

import argparse
from collections import Counter
import hashlib
from itertools import combinations
import json
from pathlib import Path
import random
import re
import sys
import unicodedata

from transformers import AutoTokenizer

from zhiyuan_rag.core.context_builder import SYSTEM
from zhiyuan_rag.core.verifier import ngrams
from zhiyuan_rag.optimizer.train_lora import encode_example, load_examples


ROOT = Path(__file__).resolve().parent
LICENSE = 'https://creativecommons.org/licenses/by-sa/4.0/'
CMRC = 'https://github.com/ymcui/cmrc2018/blob/master/squad-style-data/'
SQUAD = 'https://huggingface.co/datasets/real-jiakai/chinese-squadv2'
BAD_TEXT = re.compile(r'[（(](?:学名|越|英语|英文|日语)?[：:，,\s]*[)）]|如下图|见下图|\[需要引用\]')
REVIEWED_SQUAD = {
    '5a1f590a54a786001a36b277': '资料有没有说明 MP 使用哪种音频编解码器？',
    '5a8c7b39fd22b3001a8d88de': '资料里提到的莎士比亚作品中，哪一部最早有汇校版本？',
    '5a35d139788daf001a5f868c': '地面冰碛的平均厚度是多少？',
    '5acd528a07355d001abf3d36': '研究中每名新生儿口服了多少毫升糖液？',
    '5acee48532bba1001ae4b8c9': '这颗 OB 恒星到原行星盘的距离是多少？',
    '5ad11cee645df0001a2d0de8': '晶质铀矿最早在哪里被发现？',
    '5ad3a829604f3c001a3feaeb': '资料有没有给出美国药品代表的平均薪资？',
    '5a74cf4342eae6001a389aca': '文中提到的绿色壁炉原木是谁发明的？',
    '5a6bb40d4eec6b001a80a4fc': '资料有没有给出所提饮食建议的发布日期？',
    '5ad16b34645df0001a2d1a88': '文中所述打印机的步进电机每转有多少步？',
    '5ad3ebd0604f3c001a3ff73b': '加拿大北部的前方作战点一共有多少个？',
    '5a0cfbf2f5590b0018dab6e5': '哪个慈善组织最早把西方国家捐赠的旧衣服送到其他国家？',
    '5a8c95adfd22b3001a8d8b92': '资料有没有说明这届足总杯的决赛举办城市？',
    '5acec34832bba1001ae4b318': '资料有没有给出南部邦联军队的总人数？',
    '5acd469e07355d001abf3bba': '阿多·格伦茨坦是哪一年出生的？',
    '5ad2b0d3d7d075001a429f47': '资料有没有给出 2000 年人口普查代码列表的总条目数？',
    '5a29799103c0e7001a3e1794': '资料提到基金在 1987 年更名，更名的原因是什么？',
    '5a847ff97cf838001a46a893': '谁向莫宁顿伯爵号签发了捕拿许可证？',
    '5ad5fa5f5b96ef001a10af83': '资料有没有说明这种德国学校的标准学制是几年？',
    '5acd775807355d001abf4391': '资料有没有说明第一所特殊教育学校在哪座城市成立？',
}
ASSIGNMENTS = (
    ('温室监控', '采集节点', '控制网关', '采集土壤湿度', '上报电池电量', '维护灌溉记录'),
    ('场馆预约', '预约组', '现场组', '校验预约时间', '发送确认短信', '登记入场人数'),
    ('仓库盘点', '扫描终端', '库存服务', '读取货架条码', '上传盘点批次', '汇总库存差异'),
    ('道路巡检', '巡查组', '工程组', '记录路面破损', '提交定位照片', '安排施工窗口'),
    ('医院访客', '登记台', '接待组', '核对访客名单', '打印访客证件', '引导访客到诊区'),
    ('文物展览', '展陈组', '宣传组', '布置展柜', '记录展品状态', '制作展览海报'),
    ('河道观测', '测量站', '值班室', '采集水位', '回传运行状态', '发布值班简报'),
    ('社区维修', '调度台', '维修组', '接收故障工单', '分配维修时段', '排查线路故障'),
    ('校园借阅', '借阅终端', '编目组', '读取借书证', '登记归还时间', '更新图书分类'),
    ('食堂配送', '收货台', '备餐组', '核对送货数量', '记录到货时间', '处理食材预订'),
    ('赛事志愿服务', '签到组', '赛务组', '核对人员名单', '发放工作证', '登记比赛成绩'),
    ('园区照明', '灯控节点', '平台服务', '切换照明档位', '回传灯具状态', '保存历史日志'),
    ('海岸预警', '潮位终端', '气象平台', '记录潮位变化', '上传采样时间', '制作气象简报'),
    ('音乐节搭建', '设备组', '票务组', '安装演出音箱', '联调舞台回路', '核对订单'),
    ('轮渡运行', '船务台', '客服组', '登记开船时间', '核对载货清单', '处理乘客咨询'),
    ('观星活动', '器材组', '讲解组', '校准望远镜', '登记设备归还', '讲解星座分布'),
)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def canonical(value):
    return ''.join(c for c in unicodedata.normalize('NFKC', value).casefold() if c.isalnum())


def record(identifier, question, evidence, facts, missing, source):
    answers = [text for text, _ in facts]
    prefix = len(facts) > 1
    lines = [f'{f"{i}. " if prefix else ""}{text.rstrip("。！？!?；;")}。[{number}]'
             for i, (text, number) in enumerate(facts, 1)]
    if missing:
        lines.append(missing)
    user = '\n\n'.join(f'[{i}]\n{fragment}' for i, fragment in enumerate(evidence, 1))
    return {'id': identifier, 'question': question, 'answerable': bool(facts), 'answers': answers,
            'evidence': evidence, 'source': source, 'messages': [
                {'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': f'问题：{question}\n\n资料：\n{user}'},
                {'role': 'assistant', 'content': '\n'.join(lines)},
            ]}


def article_facts(article):
    for paragraph in article['paragraphs']:
        context = paragraph['context']
        spans = list(re.finditer(r'[^。！？\n]+[。！？]?', context))
        passages = [m.group().strip() for m in spans if 12 <= len(m.group().strip()) <= 77
                    and not BAD_TEXT.search(m.group())]
        candidates = []
        for qa in paragraph['qas']:
            question = qa['question'].strip()
            if (not 7 <= len(question) <= 52 or not qa['answers'] or BAD_TEXT.search(question)
                    or re.search(r'[\r\n\[\]]', question)):
                continue
            answer = qa['answers'][0]['text'].strip()
            start = qa['answers'][0]['answer_start']
            if not 2 <= len(answer) <= 29 or re.search(r'[。！？；\r\n\[\]]', answer):
                continue
            if context[start:start + len(answer)] != answer:
                continue
            for m in spans:
                text = m.group().strip()
                if m.start() <= start and start + len(answer) <= m.end() and text in passages:
                    candidates.append((qa['id'], question.rstrip('？?。') + '？', answer, text))
                    break
        yield candidates, passages


def cmrc_records(path, split, quotas, blocked, old_questions, old_passages, tokenizer, rng):
    articles = json.loads(path.read_text(encoding='utf-8-sig'))['data']
    rng.shuffle(articles)
    rows = []
    for kind, count in quotas.items():
        for article in articles:
            if count == 0:
                break
            title = article['title']
            key = canonical(title)
            if key in blocked:
                continue
            found = None
            for facts, passages in article_facts(article):
                facts = [f for f in facts if canonical(f[1]) not in old_questions and canonical(f[3]) not in old_passages]
                pairs = ((f,) for f in facts) if kind == 'single' else combinations(facts, 2)
                for group in pairs:
                    if len(group) == 2 and (group[0][3] == group[1][3]
                            or group[0][2] in group[1][3] or group[1][2] in group[0][3]
                            or canonical(group[0][1]) == canonical(group[1][1])):
                        continue
                    order = list(group)
                    rng.shuffle(order)
                    missing_index = rng.randrange(2) if kind == 'partial' else None
                    kept = [fact for i, fact in enumerate(order) if i != missing_index]
                    evidence = [f[3] for f in kept]
                    distractors = [text for text in passages if text not in evidence and all(f[2] not in text for f in group)
                                   and canonical(text) not in old_passages]
                    if distractors and rng.randrange(4) != 0:
                        evidence.append(rng.choice(distractors))
                    if missing_index is not None:
                        withheld = ngrams(order[missing_index][2])
                        if any(len(withheld & ngrams(piece)) > len(withheld) / 3 for piece in evidence):
                            continue
                    rng.shuffle(evidence)
                    question = order[0][1] if len(order) == 1 else '\n'.join(
                        f'{n}. {fact[1]}' for n, fact in enumerate(order, 1))
                    source = {'dataset': 'CMRC 2018', 'split': split, 'title': title, 'skill': kind,
                              'ids': [f[0] for f in order], 'url': f'{CMRC}cmrc2018_{split}.json',
                              'attribution': 'Yiming Cui et al.; original Chinese Wikipedia contributors',
                              'license': 'CC BY-SA 4.0', 'license_url': LICENSE,
                              'changes': '按答案位置截取原句，重组问题、打乱证据顺序并标注引用。'}
                    facts_to_answer = [(f[2], evidence.index(f[3]) + 1) for f in kept]
                    if missing_index is not None:
                        facts_to_answer = [(f'第{2 - missing_index}问：{facts_to_answer[0][0]}', facts_to_answer[0][1])]
                    row = record(f'cmrc-v2:{split}:' + ':'.join(source['ids']), question, evidence, facts_to_answer,
                                 f'资料未提供第{missing_index + 1}问的答案。' if missing_index is not None else '', source)
                    row['answers'] = [f[2] for f in kept]
                    if fits(tokenizer, row):
                        found = row
                        break
                if found:
                    break
            if found:
                rows.append(found)
                blocked.add(key)
                count -= 1
        if count:
            raise ValueError(f'CMRC {split}/{kind} 缺少 {count} 条可用样本')
    return rows


def squad_records(path, deps, blocked, old_questions, tokenizer):
    if deps:
        sys.path.insert(0, str(deps))
    import duckdb

    with duckdb.connect() as connection:
        rows = connection.execute('''SELECT id, title, title_en, context, question FROM read_parquet(?)
            WHERE is_impossible AND array_length(answers.text) = 0
            AND length(context) BETWEEN 40 AND 172 AND length(question) BETWEEN 8 AND 55
            ORDER BY hash(id)''', [str(path)]).fetchall()
    result = []
    for key, pages_title, english_title, context, question in rows:
        if key not in REVIEWED_SQUAD:
            continue
        titles = {canonical(pages_title), canonical(english_title)} - {''}
        if titles & blocked or canonical(question) in old_questions or not question.strip().endswith(('？', '?')):
            continue
        context = context.replace('[需要引用]', '').strip()
        row = record(f'squad-v2:{key}', REVIEWED_SQUAD[key], [context], [],
                     '资料没有提供足够的信息回答这个问题。', {
                         'dataset': '中文版 SQuAD 2.0', 'split': 'train', 'id': key, 'title': pages_title,
                         'title_en': english_title, 'skill': 'unanswerable', 'url': SQUAD,
                         'attribution': 'real-jiakai; junzeng-pluto/ChineseSquad; Pranav Rajpurkar et al.; Wikipedia contributors',
                         'license': 'CC BY-SA 4.0', 'license_url': LICENSE,
                         'original_question': question,
                         'changes': '根据原段落人工校订或改写缺失字段问题；编号并转换为对话。'})
        if fits(tokenizer, row):
            result.append(row)
            blocked.update(titles)
        if len(result) == 20:
            return result
    raise ValueError('符合要求的 SQuAD 无答案样本不足 20 条')


def assignment_records(domains, split, rng):
    for index, (title, target, other, a, b, distracting) in enumerate(domains, 1):
        for partial in (False, True):
            style = '表格行' if index % 2 else '简报段落'
            if style == '表格行':
                evidence = [f'{title}｜负责方：{target}｜职责：{a}', f'{title}｜负责方：{other}｜职责：{distracting}']
                second = f'{title}｜负责方：{target}｜新增职责：{b}'
            else:
                evidence = [f'{title}交接记录：{target}负责{a}。', f'{title}排班说明：{other}负责{distracting}。']
                second = f'{title}补充记录：{target}同时负责{b}。'
            first = evidence[0]
            if not partial:
                evidence.append(second)
            rng.shuffle(evidence)
            facts = [(f'{target}负责{a}', evidence.index(first) + 1)]
            if not partial:
                facts.append((f'{target}负责{b}', evidence.index(second) + 1))
            question = f'{title}项目中，{target}负责哪些工作？按条列出。' if not partial else (
                f'{title}项目中，{target}负责哪些工作？资料里是否还说明了完成时限？')
            yield record(f'assignment-v2:{split}:{index}:{int(partial)}', question, evidence,
                         facts, '资料未说明完成时限。' if partial else '',
                         {'dataset': '合成项目分工', 'split': split, 'title': title, 'format': style,
                          'skill': 'assignment_partial' if partial else 'assignment_multi'})


def fits(tokenizer, row):
    try:
        encode_example(tokenizer, row['messages'], 256)
    except ValueError:
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('cmrc-train', 'cmrc-dev', 'squad-train', 'model', 'output'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    parser.add_argument('--duckdb-deps', type=Path)
    args = parser.parse_args()
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    rng = random.Random(261126)
    previous = ROOT.parent / 'zhiyuan-rag'
    old_train = read_rows(previous / 'zhiyuan-train-500.jsonl')
    old_validation = read_rows(previous / 'zhiyuan-validation.jsonl')
    old = old_train + old_validation
    blocked = {canonical(row['source'].get(field, '')) for row in old for field in ('title', 'title_en')}
    old_questions = {canonical(row['question']) for row in old}
    old_passages = {canonical(p) for row in old for p in row['evidence']}
    train = squad_records(args.squad_train, args.duckdb_deps, blocked, old_questions, tokenizer)
    train += cmrc_records(args.cmrc_train, 'train', {'multi': 64, 'partial': 36, 'single': 24},
                          blocked, old_questions, old_passages, tokenizer, rng)
    train += list(assignment_records(ASSIGNMENTS[:12], 'train', rng))
    replay = read_rows(ROOT / 'artifacts' / 'table-training-v1' / 'train.jsonl')
    for skill in ('lookup', 'reverse', 'compare', 'sum', 'blank', 'missing'):
        candidates = [row for row in replay if row['source'].get('skill') == skill]
        train.extend({**row, 'source': {**row['source'], 'reuse': 'table-training-v1/train.jsonl'}}
                     for row in rng.sample(candidates, 4))
    validation = cmrc_records(args.cmrc_dev, 'dev', {'multi': 16, 'partial': 8, 'single': 8},
                              blocked, old_questions, old_passages, tokenizer, rng)
    validation += list(assignment_records(ASSIGNMENTS[12:], 'validation', rng))
    prior_negatives = [row for row in old_validation if row['source']['dataset'] == '中文版 SQuAD 2.0']
    validation.extend({**row, 'source': {**row['source'], 'reuse': 'zhiyuan-validation.jsonl', 'skill': 'unanswerable'}}
                      for row in rng.sample(prior_negatives, 8))
    rng.shuffle(train)
    rng.shuffle(validation)
    assert len(train) == 192 and len(validation) == 48
    for key in ('id', 'question'):
        assert not {canonical(r[key]) for r in train} & {canonical(r[key]) for r in validation}
    assert not {canonical(p) for row in train for p in row['evidence']} & {
        canonical(p) for row in validation for p in row['evidence']}
    assert not {canonical(r['source'].get(field, '')) for r in train for field in ('title', 'title_en')} & {
        canonical(r['source'].get(field, '')) for r in validation for field in ('title', 'title_en')} - {''}
    for row in train + validation:
        assert fits(tokenizer, row), row['id']
        refs = [int(i) for i in re.findall(r'\[(\d+)\]', row['messages'][-1]['content'])]
        assert all(1 <= n <= len(row['evidence']) for n in refs), row['id']
        assert bool(refs) == row['answerable'], row['id']
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = {
        'format': 'UTF-8 JSONL，system/user/assistant', 'max_length': 256,
        'tokenizer': args.model.name,
        'evaluation': '逐条检查完整性、答案与引用是否匹配、缺失字段是否被明确说明。',
        'validation_reuse': '8 条中文版 SQuAD 2.0 无答案题来自旧留出集，用于历史对照；其余 40 条新增。',
        'sources': [
            {'name': 'CMRC 2018', 'url': 'https://ymcui.com/cmrc2018/', 'license': LICENSE},
            {'name': '中文版 SQuAD 2.0', 'url': SQUAD, 'license': LICENSE},
            {'name': '合成项目分工', 'origin': '本次构造'},
            {'name': 'synthetic table QA', 'origin': 'table-training-v1/train.jsonl，复用 24 条'},
        ],
        'input_sha256': {},
        'splits': {},
    }
    for name in ('cmrc_train', 'cmrc_dev', 'squad_train'):
        with getattr(args, name).open('rb') as source:
            manifest['input_sha256'][name] = hashlib.file_digest(source, 'sha256').hexdigest()
    for group, records in [('train', train), ('validation', validation)]:
        path = args.output / f'{group}.jsonl'
        with path.open('x', encoding='utf-8', newline='\n') as file:
            file.writelines(json.dumps(row, ensure_ascii=False) + '\n' for row in records)
        lengths = [len(encode_example(tokenizer, item, 256)[0]) for item in load_examples(path)]
        manifest['splits'][group] = {'rows': len(lengths), 'min_tokens': min(lengths), 'max_tokens': max(lengths),
                                     'datasets': dict(Counter(r['source']['dataset'] for r in records)),
                                     'skills': dict(Counter(r['source']['skill'] for r in records))}
        print(group, len(lengths), f'{min(lengths)}–{max(lengths)} tokens',
              dict(Counter(r['source']['dataset'] for r in records)),
              dict(Counter(r['source']['skill'] for r in records)))
    (args.output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
