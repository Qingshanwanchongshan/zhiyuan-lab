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
        answer = LIST_MARKER.sub("", answer)
        sentences = [match.group() for match in SENTENCES.finditer(answer) if match.group().strip()]
        bodies = [CITATION.sub("", sentence).strip() for sentence in sentences]
        if not bodies or not citations:
            return Verdict(False, reason="缺少可核验的陈述或引用")
        evidence = list(citations)
        sources = [[index] for index in range(len(citations))]
        for ref, passages in (excerpts or {}).items():
            for text in passages:
                sources[ref].append(len(evidence))
                evidence.append(text)
        vectors = self.embedder.encode([*bodies, *evidence])
        evidence_grams = [ngrams(text) for text in evidence]
        evidence_numbers = [set(NUMBER.findall(text)) for text in evidence]
        failures = []
        reasons = []
        scores = []
        supported_citations = set()
        for index, (sentence, body) in enumerate(zip(sentences, bodies)):
            body_grams = ngrams(body)
            numbers = set(NUMBER.findall(body))
            refs = [int(number) - 1 for number in CITATION.findall(sentence)]
            support = []
            if body_grams and refs and all(0 <= ref < len(citations) for ref in refs):
                for ref in refs:
                    for passage in sources[ref]:
                        if numbers.issubset(evidence_numbers[passage]):
                            overlap = len(body_grams & evidence_grams[passage]) / len(body_grams)
                            similarity = float(vectors[index] @ vectors[len(bodies) + passage])
                            support.append((ref, overlap, similarity))
            supporting = {ref + 1 for ref, a, b in support if a >= self.overlap and b >= self.similarity}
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
