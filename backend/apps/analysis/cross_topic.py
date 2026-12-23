"""Select cross-topic pairs only when a frozen paper explicitly responds to another."""

import re
import unicodedata
from collections import Counter
from itertools import combinations

from apps.parsing.models import EvidenceChunk

DIRECT_RESPONSE_POLICY = "direct-scholarly-response-v1"
_RESPONSE = re.compile(
    r"\b(?:in response to|repl(?:y|ies|ied) to|rebut(?:tal|s)?|counter(?:example|argument)|"
    r"we (?:argue|contend|challenge|reexamine|re-examine|replicate|revisit|reassess|disagree)|"
    r"failed to replicate|do not advance (?:their|the) thesis|re-evaluat(?:e|es|ing|ion))\b"
    r"|回应|反驳|质疑|重新检验|复现实验",
    re.IGNORECASE,
)
_BIBLIOGRAPHY = re.compile(r"^(?:\d+\s+)?(?:references|bibliography|参考文献)\s*$", re.I | re.M)


def _text(value):
    return " ".join(unicodedata.normalize("NFKC", value).replace("’", "'").casefold().split())


def _author(paper):
    return _text(paper.authors[0]).split()[-1] if paper.authors and paper.authors[0].split() else ""


def _markers(paper, authors):
    title = _text(paper.title).rstrip("?! .")
    distinct_title = len(title.split()) >= 4 or re.search(r"[\u3400-\u9fff]{8}", title)
    patterns = [re.escape(title)] if distinct_title else []
    author = _author(paper)
    if author and authors[author] == 1 and paper.year:
        patterns.append(
            rf"{re.escape(author)}(?:\s+(?:et\s+al\.?|and\s+[\w-]+|&\s+[\w-]+))?"
            rf"\s*[,\[(]?\s*{paper.year}[a-z]?"
        )
    return re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)") if patterns else None


def pair_coverage(run, topics, allowed_papers):
    """Describe the selection decision for each ready pair in this immutable run."""
    ids = sorted(str(pid) for pid in allowed_papers)
    allowed = set(ids)
    pairs = {pair: {"paper_ids": list(pair), "reason": "no_shared_topic_or_direct_response"}
             for pair in combinations(ids, 2)}
    for topic in topics:
        for pair in combinations(sorted({str(pid) for pid in topic.paper_ids} & allowed), 2):
            pairs[pair]["reason"] = "shared_topic"

    papers = list(run.run_papers.filter(paper_id__in=ids, parsed_document_id__isnull=False))
    authors = Counter(_author(paper) for paper in papers)
    markers = {str(paper.paper_id): _markers(paper, authors) for paper in papers}
    document_papers = {paper.parsed_document_id: str(paper.paper_id) for paper in papers}
    chunks = EvidenceChunk.objects.filter(parsed_document_id__in=document_papers, verification="text_matched")
    for chunk in chunks.order_by("parsed_document_id", "page_number", "ordinal"):
        if _BIBLIOGRAPHY.search(chunk.section or ""):
            continue
        words = _text(_BIBLIOGRAPHY.split(chunk.text, maxsplit=1)[0])
        if not _RESPONSE.search(words):
            continue
        source = document_papers[chunk.parsed_document_id]
        for target, pattern in markers.items():
            if source == target or pattern is None:
                continue
            pair = tuple(sorted((source, target)))
            decision = pairs[pair]
            if decision["reason"] != "no_shared_topic_or_direct_response":
                continue
            for hit in pattern.finditer(words):
                context = words[max(0, hit.start() - 120):hit.end() + 140]
                if _RESPONSE.search(context):
                    decision.update(
                        reason="direct_response", response_paper_id=source, evidence_id=str(chunk.id)
                    )
                    break
    return list(pairs.values())
