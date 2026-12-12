"""Compare retrieval strategies on a frozen analysis without changing the project."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import Any

MODEL = "BAAI/bge-small-en-v1.5"
TOP_K = 10
RRF_K = 60
WEIGHT_SCALE = 0.2


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def parse_signals(path: Path | None, paper_ids: set[str]) -> dict[str, dict[str, Any]]:
    """Percentiles must be computed against a fixed publication year and field cohort."""
    if path is None:
        return {}
    signals = read_json(path)
    if not isinstance(signals, dict) or not set(signals) <= paper_ids:
        raise ValueError("引用影响力数据包含分析快照之外的论文")
    for paper_id, signal in signals.items():
        if not isinstance(signal, dict) or set(signal) != {"percentile", "source", "cohort", "as_of"}:
            raise ValueError(f"{paper_id} 缺少百分位、来源、同期学科样本或采集日期")
        percentile = signal["percentile"]
        if type(percentile) not in (int, float) or not 0 <= percentile <= 1:
            raise ValueError(f"{paper_id} 的影响力百分位必须在 0–1 之间")
        fields = (signal[key] for key in ("cohort", "source", "as_of"))
        if not all(isinstance(value, str) and value.strip() for value in fields):
            raise ValueError(f"{paper_id} 的来源、同期学科样本或采集日期无效")
        date.fromisoformat(signal["as_of"])
    return signals


def load_queries(path: Path, allowed: set[str]) -> list[dict[str, Any]]:
    queries = read_json(path)
    if not isinstance(queries, list) or not queries:
        raise ValueError("请提供至少一个已标注的查询")
    for query in queries:
        term = query.get("query") if isinstance(query, dict) else None
        if not isinstance(term, str) or not term.strip():
            raise ValueError("每条查询必须包含非空 query")
        related = query.get("relevant_evidence_ids")
        if not isinstance(related, list) or not related or not all(
            isinstance(evidence, str) and evidence in allowed for evidence in related
        ):
            raise ValueError(f"{query['query']} 需要至少一条同一快照中的相关证据")
    return queries


def hybrid_scores(keyword: list[str], semantic: list[str]) -> dict[str, float]:
    scores: dict[str, float] = defaultdict(float)
    for ranking in (keyword, semantic):
        for rank, evidence in enumerate(ranking, start=1):
            scores[evidence] += 1 / (RRF_K + rank)
    return scores


def order_scores(scores: dict[str, float]) -> list[str]:
    return sorted(scores, key=lambda evidence: (-scores[evidence], evidence))


def weighted_scores(
    scores: dict[str, float], source: dict[str, tuple[str, int]], signals: dict[str, dict[str, Any]]
) -> dict[str, float]:
    weights = {paper: 1 + WEIGHT_SCALE * (signal["percentile"] - 0.5) for paper, signal in signals.items()}
    return {evidence: score * weights.get(source[evidence][0], 1.0) for evidence, score in scores.items()}


def measure(ranking: list[str], related: set[str], pages: dict[str, tuple[str, int]]) -> dict[str, Any]:
    found = ranking[:TOP_K]
    hits = sorted(related.intersection(found))
    return {
        "evidence_ids": found,
        "relevant_hits": hits,
        "recall_at_10": len(hits) / len(related),
        "source_page_hit": bool({pages[i] for i in found} & {pages[i] for i in related}),
    }


def compare(args: argparse.Namespace) -> dict[str, Any]:
    import django
    import numpy as np
    from fastembed import TextEmbedding

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    django.setup()

    from apps.analysis.models import AnalysisRun
    from apps.parsing.models import EvidenceChunk
    from apps.retrieval.index import recall, resolve_index
    from apps.retrieval.services import run_snapshot_for

    run = AnalysisRun.objects.get(pk=args.run_id, status="ready", project__deleted_at__isnull=True)
    snapshot = run_snapshot_for(run)
    papers = {rp.parsed_document_id: str(rp.paper_id) for rp in snapshot.run_papers}
    rows = list(
        EvidenceChunk.objects.filter(parsed_document_id__in=snapshot.parsed_document_ids)
        .order_by("id").values_list("id", "parsed_document_id", "page_number", "text")
    )
    sources = {str(i): (papers[document], page) for i, document, page, _ in rows}
    queries = load_queries(args.queries, set(sources))
    signals = parse_signals(args.citation_signals, set(papers.values()))
    index = resolve_index(run, snapshot, config=run.config_snapshot.get("index"))
    model = TextEmbedding(model_name=MODEL, cache_dir=str(args.model_cache), local_files_only=True, threads=2)
    started = time.monotonic()
    vectors = np.stack(list(model.passage_embed([row[3] for row in rows], batch_size=32)))
    vectorization_seconds = time.monotonic() - started
    ids = list(sources)
    paper_vectors = {}
    for paper in set(papers.values()):
        indexes = [n for n, evidence_id in enumerate(ids) if sources[evidence_id][0] == paper]
        if indexes:
            centroid = vectors[indexes].mean(axis=0)
            norm = float(np.linalg.norm(centroid))
            if norm:
                paper_vectors[paper] = centroid / norm
    similarities = [
        {"papers": [a, b], "cosine": float(paper_vectors[a] @ paper_vectors[b])}
        for a, b in combinations(sorted(paper_vectors), 2)
    ]
    results = []
    for query in queries:
        term = query["query"]
        related = set(query["relevant_evidence_ids"])
        started = time.monotonic()
        lexical = [str(x.evidence_id) for x in recall(index, [term], {"candidate_limit": 20})]
        lexical_seconds = time.monotonic() - started
        started = time.monotonic()
        vector = next(iter(model.query_embed(term)))
        semantic = order_scores(dict(zip(ids, map(float, vectors @ vector), strict=True)))[:20]
        semantic_seconds = time.monotonic() - started
        hybrid = hybrid_scores(lexical, semantic)
        weighted = weighted_scores(hybrid, sources, signals)
        rankings = {
            "keyword": lexical,
            "semantic": semantic,
            "hybrid": order_scores(hybrid),
            **({"hybrid_weighted": order_scores(weighted)} if signals else {}),
        }
        results.append({
            "query": term,
            "labeled_relevant_count": len(related),
            "seconds": {"keyword": lexical_seconds, "semantic": semantic_seconds},
            "methods": {name: measure(ranking, related, sources) for name, ranking in rankings.items()},
            "weight_effect": [
                {"evidence_id": i, "hybrid": hybrid[i], "weighted": weighted[i]}
                for i in order_scores(weighted)[:TOP_K]
                if math.isfinite(weighted[i]) and hybrid[i] != weighted[i]
            ],
        })
    names = results[0]["methods"]
    means = {
        name: {
            "mean_recall_at_10": sum(r["methods"][name]["recall_at_10"] for r in results) / len(results),
            "source_page_hit_rate": sum(
                r["methods"][name]["source_page_hit"] for r in results
            ) / len(results),
        }
        for name in names
    }
    return {
        "run_id": str(run.pk),
        "analysis_revision": run.analysis_revision,
        "index_source_digest": index.manifest["source_digest"],
        "model": MODEL,
        "vectorization_seconds": vectorization_seconds,
        "citation_signals": signals,
        "paper_similarity": similarities,
        "means": means,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="在已冻结分析快照离线对照关键词与语义检索")
    parser.add_argument("run_id")
    parser.add_argument("queries", type=Path)
    parser.add_argument("--model-cache", type=Path, required=True)
    parser.add_argument("--citation-signals", type=Path)
    args = parser.parse_args()
    try:
        report = compare(args)
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
