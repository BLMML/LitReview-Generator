"""Use frozen dispute classifications and preserve quantitative contrasts from source tables."""

from __future__ import annotations

import re
from collections import Counter

from pypdfium2 import PdfiumError

from apps.analysis.models import DISPUTE_POSSIBLE_CONFLICT, REVIEW_STATUS_CONFIRMED, REVIEW_STATUS_REJECTED
from apps.parsing.locations import locate_quote, quotable_passages
from apps.parsing.models import EvidenceChunk
from apps.reviews.schemas import MAX_EVIDENCE_PER_BLOCK

INSUFFICIENT_DISPUTES = "争议证据不足：本轮支持的学术争议少于两项。"
_CONFLICT_WORDING = re.compile(
    r"争议[一二三四五六七八九十\d]|学术(?:争议|冲突)|"
    r"存在(?:真实|直接|明显|实质)?(?:争议|冲突)|结论(?:相互|彼此)(?:冲突|矛盾)"
)
_PAIRED_HEADER = re.compile(
    r"^Dataset # Questions (?P<a>[\w.-]+) Correct (?P<b>[\w.-]+) Correct "
    r"(?P=a) Only (?P=b) Only (?P=a) Better (?P=b) Better$"
)
_INTEGER = r"\d[\d,]*"
_BENCHMARK_ROW = re.compile(rf"^(.+?) ({_INTEGER}(?: {_INTEGER}){{6}})$")
_LOOSE_F1 = re.compile(r"standard\s*\([^)]*F\s*1 Scores\)", re.I)


def freeze_disputes(run):
    counts = Counter()
    eligible, excluded = [], []
    for item in run.disputes.order_by("created_at", "id").values(
        "id", "left_paper_id", "right_paper_id", "left_claim", "right_claim", "conditions",
        "classification", "review_status",
    ):
        counts[item["classification"]] += 1
        item = {key: str(value) if key in ("id", "left_paper_id", "right_paper_id") else value
                for key, value in item.items()}
        if item["classification"] != DISPUTE_POSSIBLE_CONFLICT:
            excluded.append({"id": item["id"], "reason": "classification_ineligible"})
        elif item["review_status"] == REVIEW_STATUS_REJECTED:
            excluded.append({"id": item["id"], "reason": "review_rejected"})
        else:
            eligible.append(item)
    eligible.sort(key=lambda item: item["review_status"] != REVIEW_STATUS_CONFIRMED)
    excluded.extend({"id": item["id"], "reason": "candidate_limit"} for item in eligible[20:])
    return {"counts": dict(counts), "eligible": eligible[:20], "excluded": excluded}


def dispute_issue(block, candidates):
    number = block.get("controversy_number")
    if number is None:
        if block["kind"] == "claim" and _CONFLICT_WORDING.search(block["text"]):
            return "正文使用了未经结构化证据绑定的学术争议表述。"
        return None
    if type(number) is not int or not 1 <= number <= len(candidates):
        return "该编号没有可用于正文的结构化争议证据。"
    candidate = candidates[number - 1]
    ids = set(block["evidence_ids"])
    if any(not ids.intersection(candidate[side]["evidence_ids"]) for side in ("left_claim", "right_claim")):
        return "争议正文须同时引用对应候选的两侧原文。"
    required = {
        eid for side in ("left_claim", "right_claim") if "verified_fragments" in candidate[side]
        for eid in candidate[side]["evidence_ids"]
    }
    if not required <= ids:
        return "争议正文须保留联合核验所用的全部原文引用。"
    return None


def _result_rows(text):
    lines = [" ".join(line.split()) for line in text.splitlines()]
    for index, header in enumerate(lines):
        if not (columns := _PAIRED_HEADER.fullmatch(header)):
            continue
        for line in lines[index + 1 :]:
            if not (row := _BENCHMARK_ROW.fullmatch(line)):
                break
            dataset, numbers = row.groups()
            size, correct_a, correct_b, only_a, only_b, better_a, better_b = (
                int(number.replace(",", "")) for number in numbers.split()
            )
            if (
                dataset.casefold() == "overall"
                or max(correct_a, correct_b, better_a, better_b) > size
                or only_a > correct_a
                or only_b > correct_b
                or (correct_a - correct_b) * (better_a - better_b) >= 0
            ):
                continue
            yield {
                "dataset": dataset,
                "methods": [columns["a"], columns["b"]],
                "sample": size,
                "correct": [correct_a, correct_b],
                "better": [better_a, better_b],
                "table_quotes": [header, line],
            }


def _verified_excerpt(asset, chunk, quote):
    try:
        source, _ = locate_quote(asset, chunk.page_number, quote, require_complete=False)
    except (ValueError, IndexError, OSError, PdfiumError):
        return None
    return source


def _joint_excerpts(claim, paper_id, chunks, papers):
    """Verify each selected span against its immutable chunk and the original PDF."""
    expected = set(claim["evidence_ids"])
    result = {}
    for fragment in claim["verified_fragments"]:
        eid = fragment["evidence_id"]
        chunk = chunks.get(eid)
        if eid not in expected or chunk is None:
            return {}
        paper = papers[chunk.parsed_document_id]
        start, end, text = (fragment[key] for key in ("start", "end", "text"))
        if (
            str(paper.paper_id) != paper_id or chunk.page_number != fragment["page"]
            or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(chunk.text)
            or chunk.text[start:end] != text or not _verified_excerpt(paper.file_asset, chunk, text)
        ):
            return {}
        result.setdefault(eid, []).append(text)
    return result if result.keys() == expected else {}


def prepare_research_evidence(run, dispute_snapshot, *, limit):
    """Read only the immutable cited run documents. Keep exact excerpts for later grounding."""
    papers = {
        paper.parsed_document_id: paper
        for paper in run.run_papers.exclude(parsed_document_id=None).select_related("file_asset")
    }
    source_chunks = EvidenceChunk.objects.filter(parsed_document_id__in=papers, verification="text_matched")
    disputes, excerpts, comparisons = [], {}, []
    audit = {row["id"]: row["reason"] for row in dispute_snapshot.get("excluded", [])}
    candidate_ids = {
        eid for item in dispute_snapshot["eligible"] for side in ("left_claim", "right_claim")
        for eid in item[side]["evidence_ids"]
    }
    chunks = {str(chunk.id): chunk for chunk in source_chunks.filter(id__in=candidate_ids)}
    passage_cache = {}
    for item in dispute_snapshot["eligible"]:
        sides, candidate_excerpts = {}, {}
        for key in ("left_claim", "right_claim"):
            source = item[key]
            side = key.removesuffix("_claim")
            if "verified_fragments" in source:
                exact = _joint_excerpts(source, item[f"{side}_paper_id"], chunks, papers)
                sides[key] = {**source, "evidence_ids": list(exact)}
                candidate_excerpts.update(exact)
                continue
            ids = []
            for eid in source["evidence_ids"]:
                if (chunk := chunks.get(eid)) is None:
                    continue
                paper = papers[chunk.parsed_document_id]
                if str(paper.paper_id) != item[f"{side}_paper_id"]:
                    continue
                if eid not in passage_cache:
                    try:
                        passage_cache[eid] = quotable_passages(
                            paper.file_asset, chunk.page_number, chunk.text, maximum=360
                        )[:5]
                    except (ValueError, IndexError, OSError, PdfiumError):
                        passage_cache[eid] = []
                if passage_cache[eid]:
                    candidate_excerpts[eid] = passage_cache[eid]
                    ids.append(eid)
                if len(ids) == 2:
                    break
            sides[key] = {**source, "evidence_ids": ids}
        missing = [key.removesuffix("_claim") for key, side in sides.items() if not side["evidence_ids"]]
        if missing:
            audit[item["id"]] = "missing_" + "_and_".join(missing) + "_source"
        elif len(candidate_excerpts) > MAX_EVIDENCE_PER_BLOCK:
            audit[item["id"]] = "candidate_exceeds_review_citation_limit"
        else:
            required = [
                eid for side in sides.values() if "verified_fragments" in side for eid in side["evidence_ids"]
            ]
            candidate = {**item, **sides}
            if required:
                candidate["required_evidence_ids"] = required
            disputes.append(candidate)
            for eid, passages in candidate_excerpts.items():
                excerpts[eid] = list(dict.fromkeys([*excerpts.get(eid, []), *passages]))
            audit[item["id"]] = "source_bound"
    table_chunks = source_chunks.filter(text__icontains=" correct ").order_by(
        "parsed_document_id", "page_number", "ordinal"
    )
    for chunk in table_chunks:
        for result in _result_rows(chunk.text):
            asset = papers[chunk.parsed_document_id].file_asset
            quotes = [_verified_excerpt(asset, chunk, quote) for quote in result.pop("table_quotes")]
            if not all(quotes):
                continue
            eid = str(chunk.id)
            excerpts.setdefault(eid, []).extend(quotes)
            ids = [eid]
            score_name = "宽松口径下得分更高"
            for neighbor in source_chunks.filter(
                parsed_document_id=chunk.parsed_document_id, page_number=chunk.page_number
            ):
                metric = _LOOSE_F1.search(neighbor.text)
                if (
                    metric and "strict evaluation" in neighbor.text
                    and (quote := _verified_excerpt(asset, neighbor, metric[0]))
                ):
                    metric_id = str(neighbor.id)
                    excerpts.setdefault(metric_id, []).append(quote)
                    if metric_id != eid:
                        ids.append(metric_id)
                    score_name = "宽松判定 F1 更高"
                    break
            comparisons.append({**result, "better_label": score_name, "evidence_ids": ids})
            if len(comparisons) >= limit:
                return disputes, excerpts, comparisons, audit
    return disputes, excerpts, comparisons, audit


def result_blocks(comparisons):
    for result in comparisons:
        a, b = result["methods"]
        a_correct, b_correct = result["correct"]
        a_better, b_better = result["better"]
        yield {
            "kind": "claim",
            "analysis_role": "achievement",
            "evidence_ids": result["evidence_ids"],
            "text": (
                f"在 {result['dataset']} 的 {result['sample']} 道评测题中，"
                f"{'严格判定' if 'F1' in result['better_label'] else ''}正确题数为 "
                f"{a} {a_correct} 题、{b} {b_correct} 题，{a if a_correct > b_correct else b} 占优。"
                f"按{result['better_label']}的题数比较，{a} {a_better} 题、{b} {b_better} 题，"
                f"{a if a_better > b_better else b} 占优。两种评价口径下的优势方向相反。"
            ),
        }
