"""对引用编号、词面重叠与向量相似度逐句核验。"""

import re

from .interfaces import Verdict

CITATION = re.compile(r"\[(\d+)\]")
LABELED_CITATION = re.compile(r"(?:\[|［|【)[ \t]*(?:(?:资料|编号|来源)[ \t]*[:：]?[ \t]*)?"
                              r"([0-9０-９]{1,6})[ \t]*(?:\]|］|】)")
CITATION_SEPARATOR = re.compile(r"(?<=\d\])[ \t]*[、,，;；][ \t]*(?=\[\d+\])")
CITATION_FOOTER = re.compile(r"(?:(?:参考资料|引用资料|引用|来源)[：:]\s*)?(\[\d+\](?:\s*\[\d+\])*)[。.]?")
SENTENCES = re.compile(r"[^。！？!?\n]+(?:[。！？!?]+[ \t]*(?:\[\d+\][ \t]*)*)?")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
LIST_MARKER = re.compile(r"(?m)^[ \t]*(?:\d{1,3}[.)]|[-+*])[ \t]+")
TRAILING_CITATIONS = re.compile(r"(?:\s*\[\d+\])+\s*[。！？!?]?\s*$")
MARKDOWN_DECOR = re.compile(r"(?:^|\n)[ \t]*#{1,6}[ \t]+|\*\*|__|~~|`+|[✅❌⚠️📌🔍📋•▪]")
CITE_WRAPPER = re.compile(r"[（(][ \t]*(?:详见|参见|见|来源|出处)?[ \t]*[)）]")
MD_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+\S")
MD_HR = re.compile(r"^[ \t]*(?:---+|\*\*\*+|___+)[ \t]*$")
MD_TABLE_SEP = re.compile(r"^[ \t]*\|?(?:[ \t]*:?-{2,}:?[ \t]*\|)+[ \t]*:?-{2,}:?[ \t]*\|?[ \t]*$")
MD_TABLE_ROW = re.compile(r"^[ \t]*\|.+\|[ \t]*$")
REFUSAL_STATEMENT = re.compile(
    r"(?:资料|原文|文档|材料|文中|片段|内容|目前).{0,24}"
    r"(?:未(?:提供|说明|提到|提及|列出|包含|给出|明确|涉及|记载)|"
    r"没(?:有)?(?:提供|说明|提到|提及|列出|包含|给出|具体|找到)|不足|无法确定)"
    r"|^未(?:提供|说明|提到|提及|列出|给出|找到)"
)


def strip_markdown_decor(text: str) -> str:
    cleaned = MARKDOWN_DECOR.sub("", text)
    cleaned = cleaned.replace("|", " ")
    cleaned = CITE_WRAPPER.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def clean_dangling_citations(text: str) -> str:
    """Remove empty citation wrappers like '（见 ）' and balance stray '**'."""
    text = CITE_WRAPPER.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    if text.count("**") % 2 == 1:
        idx = text.rfind("**")
        text = text[:idx] + text[idx + 2:]
    return text.strip()


def _norm_number(token: str) -> str:
    cleaned = token.replace(",", "")
    if "." in cleaned:
        left, right = cleaned.split(".", 1)
        left = left.lstrip("0") or "0"
        right = right.rstrip("0")
        return f"{left}.{right}" if right else left
    return cleaned.lstrip("0") or "0"


def normalize_citations(text):
    text = LABELED_CITATION.sub(lambda match: f"[{int(match[1])}]", text)
    return CITATION_SEPARATOR.sub("", text)


def citation_paragraphs(answer):
    paragraphs = []
    for line in normalize_citations(answer).splitlines():
        part = line.strip()
        if not part:
            continue
        footer = CITATION_FOOTER.fullmatch(part)
        if footer:
            for index in range(len(paragraphs) - 1, -1, -1):
                if CITATION.search(paragraphs[index]):
                    break
                if paragraphs[index].endswith(("：", ":")):
                    break
                paragraphs[index] += footer[1]
        else:
            paragraphs.append(part)
    return paragraphs


def cited_sentences(paragraph):
    sentences = [match.group().strip() for match in SENTENCES.finditer(paragraph) if match.group().strip()]
    trailing = TRAILING_CITATIONS.search(paragraph)
    if trailing and not CITATION.search(paragraph[:trailing.start()]):
        refs = "".join(f"[{n}]" for n in CITATION.findall(trailing.group()))
        sentences = [sentence if CITATION.search(sentence) else f"{sentence}{refs}" for sentence in sentences]
    return sentences


def ngrams(text):
    normalized = "".join(char.lower() for char in text if char.isalnum())
    return {normalized[i:i + 2] for i in range(max(1, len(normalized) - 1))} - {""}


class CitationVerifier:
    def __init__(self, embedder, overlap=0.30, similarity=0.45):
        self.embedder = embedder
        self.overlap = overlap
        self.similarity = similarity

    def verify(self, answer, citations, *, excerpts=None):
        is_table_row = bool(MD_TABLE_ROW.match(answer.strip()))
        answer_clean = LIST_MARKER.sub("", answer)
        if is_table_row:
            sentences = [answer_clean.strip()]
        else:
            sentences = [match.group() for match in SENTENCES.finditer(answer_clean) if match.group().strip()]
        bodies = [strip_markdown_decor(CITATION.sub("", sentence)) for sentence in sentences]
        if not bodies or not citations:
            return Verdict(False, reason="缺少可核验的陈述或引用")
        evidence = list(citations)
        sources = [[index] for index in range(len(citations))]
        for ref, passages in (excerpts or {}).items():
            for text in passages:
                sources[ref].append(len(evidence))
                evidence.append(text)
        vectors = self.embedder.encode([*bodies, *evidence])
        evidence_grams = [ngrams(strip_markdown_decor(text)) for text in evidence]
        evidence_numbers = [{_norm_number(n) for n in NUMBER.findall(text)} for text in evidence]
        failures = []
        reasons = []
        scores = []
        supported_citations = set()
        for index, (sentence, body) in enumerate(zip(sentences, bodies)):
            body_grams = ngrams(body)
            numbers = {_norm_number(n) for n in NUMBER.findall(body)}
            refs = [int(number) - 1 for number in CITATION.findall(sentence)]
            # Explicitly exempt honest "not provided in materials" refusal statements from false blocking
            if REFUSAL_STATEMENT.search(body) and not (refs and not all(0 <= ref < len(citations) for ref in refs)):
                scores.append(1.0)
                continue
            support = []
            if body_grams and refs and all(0 <= ref < len(citations) for ref in refs):
                combined_numbers: set[str] = set()
                combined_grams: set[str] = set()
                for ref in refs:
                    for passage in sources[ref]:
                        combined_numbers.update(evidence_numbers[passage])
                        combined_grams.update(evidence_grams[passage])
                        if numbers.issubset(evidence_numbers[passage]):
                            overlap = len(body_grams & evidence_grams[passage]) / len(body_grams)
                            similarity = float(vectors[index] @ vectors[len(bodies) + passage])
                            support.append((ref, overlap, similarity))
                if len(refs) > 1 and numbers.issubset(combined_numbers) and not any(
                    a >= self.overlap and b >= self.similarity for _, a, b in support
                ):
                    overlap = len(body_grams & combined_grams) / len(body_grams)
                    best_sim = max(
                        float(vectors[index] @ vectors[len(bodies) + passage])
                        for ref in refs for passage in sources[ref]
                    )
                    for ref in refs:
                        support.append((ref, overlap, best_sim))
            supporting = {
                ref + 1 for ref, a, b in support
                if (a >= self.overlap and b >= self.similarity)
                or (a >= max(self.overlap + 0.15, 0.50) and b >= max(0.20, self.similarity - 0.20))
                or (a >= 0.72 and b >= 0.12)
            }
            if supporting:
                supported_citations.update(supporting)
            else:
                failures.append(index)
                if not refs:
                    reasons.append("缺少引用编号")
                elif not all(0 <= ref < len(citations) for ref in refs):
                    reasons.append("引用编号不存在")
                elif not support and numbers:
                    reasons.append("引用中未匹配到答句的数字")
                else:
                    reasons.append("答句与所引原文的匹配分低于阈值")
            scores.append(max((min(a, b) for _, a, b in support), default=0.0))
        return Verdict(not failures, min(scores), "、".join(dict.fromkeys(reasons)), failures, supported_citations)
