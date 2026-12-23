"""Round-three comparison on frozen inputs with offline response replay."""

from __future__ import annotations

import argparse
import csv
import json
import uuid
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from itertools import combinations
from pathlib import Path

try:
    from . import dispute_experiment as v2
    from .score_disputes import score
except ImportError:  # Direct CLI invocation.
    import dispute_experiment as v2
    from score_disputes import score

from apps.analysis.claim_disputes import (  # noqa: E402
    RELATIONS,
    SIDES,
    assess_support,
    decide,
    locate_claims,
    review_claim,
)

VERSION = "dispute-comparison-v3.0.2"
SMALL_GROUP_LIMIT = 5
SYSTEM = v2.SYSTEM
PROMPTS = {
    "B_all": v2.PROMPTS["B"],
    "split": (
        "分别从同侧材料提出围绕一个共同命题的最小主张。每条只写一个结论、必要限定或附加细节。"
        "对象、比较口径、范围和数值如果决定命题强度，标为 core 或 required_qualifier。"
        "只有删去后不改变核心命题的内容才标为 detail。可拆成较弱但独立可检验的核心结论。"
        "每侧 1～6 条，至少含一条 core。每条最多给四个同侧 evidence_id 与逐字连续 quote，保持数值和限定。"
        "核心主张围绕当前问题，避免把下游任务和旁支机制混入。"
        "公式或表格有乱码时优先引用 layout- 开头的同页来源。"
        "只写原文确认的数值和单位。表内无明确单位时可记表内数值，不自行补百分号或把误差率当作准确率。"
        "返回 proposition、proposed_type、left 和 right。每侧数组项含 text、role、anchors；"
        "anchors 为 {evidence_id, quote} 数组。proposed_type 可为 empirical_conflict、"
        "theoretical_disagreement、methodological_critique、condition_difference、"
        "complementary 或 undetermined。"
    ),
    "support": (
        "逐项、逐侧核对原文。允许本条下多个有定位的同侧片段联合证明一条主张。所有片段必须对应同一实验、"
        "同一对象或同一被讨论命题。禁止用别的设置或别的主张的片段填补空缺。缺少数值、范围或必要条件就标不支持。"
        "返回 left 和 right。每侧含 verdicts（按 claim id 映射到 "
        "{supported, same_setting, fragment_ids, reason}）、"
        "required_same_setting（布尔值，判断该侧核心结论及必要限定是否属于同一设置或同一命题）。"
        "判定不支持时不能把缺证部分改写成新主张。"
        "表内数字应对应同一表格的行、列及表头单位，区别百分比与百分点。"
        "numeric_context 只说明该表内所列数字的单位。"
    ),
    "compare": (
        "question 是待比较的中性问题。只依据 claims 中的核心主张、必要限定和已核实原文判断关系。"
        "同一个研究问题并不保证两侧主张属于同一命题。实证矛盾须在决定结果的条件下对齐；"
        "解释分歧须对同一现象提出相斥解释；方法学质疑须指出同一个判据、保证或测量前提受到何种质疑。"
        "把无关设置差异记为 incidental，材料无法判断其影响则记为 unknown。"
        "metric_aggregation 先核对主张依赖的主要指标和汇总口径。以训练损失比较的资源配置命题，"
        "不因无关的下游评测缺失而不可比；若据此比较最优分配且主要损失或协议未确认，保留 unknown。"
        "探针目标或表征定义变化可能直接改变可比较的结论；核对两侧目标、层、模型与准确率或误差率。"
        "如果主要发现来自不同目标且差异有依据，应判为 condition_difference。"
        "即使都使用百分比，也不能把准确率和错误率混同。缺关键条件的比较继续标 unknown。"
        "返回 relation、same_proposition（布尔值）、link、axes 和 reason（字符串）。"
        f"relation 只能为 {', '.join(sorted(RELATIONS))}。"
        "link 可为 opposite_outcome、opposed_explanation、direct_critique 或 none。"
        "axes 必须含 task_data、model_scope、intervention、baseline、metric_aggregation，"
        "每项含 status（aligned、different、unknown、not_applicable），relevance（decisive、incidental、"
        "unknown、not_applicable）和非空 reason。"
    ),
}


def freeze_protocol(model="deepseek-flash", thinking="disabled", maximum=4096):
    if maximum <= 0:
        raise ValueError("invalid maximum output tokens")
    names = (
        "scripts/dispute_experiment_v3.py",
        "scripts/dispute_experiment.py",
        "scripts/score_disputes.py",
        "backend/apps/analysis/claim_disputes.py",
        "backend/apps/analysis/claim_numbers.py",
        "scripts/prepare_dispute_layout_sources.py",
        "backend/apps/parsing/quote_text.py",
        "backend/apps/reviews/research_evidence.py",
        "backend/apps/llm/client.py",
        "backend/apps/llm/pricing.py",
        "backend/apps/llm/schemas.py",
    )
    return {
        "version": VERSION,
        "system": SYSTEM,
        "prompts": PROMPTS,
        "small_group_limit": SMALL_GROUP_LIMIT,
        "model": model,
        "thinking": thinking,
        "maximum": maximum,
        "temperature": 0,
        "code": {name: sha256((v2.ROOT / name).read_bytes()).hexdigest() for name in names},
    }


def small_group_cases(data):
    groups = defaultdict(list)
    for case in data["cases"]:
        groups[case["group"]].append(case)
    if set(data["papers"]) != {case[side] for case in data["cases"] for side in SIDES}:
        raise ValueError("input snapshot contains papers missing from the case manifest")
    for group, rows in groups.items():
        ids = sorted({case[side] for case in rows for side in SIDES})
        if len(ids) > SMALL_GROUP_LIMIT:
            continue
        pairs = {tuple(sorted((row["left"], row["right"]))) for row in rows}
        if pairs != set(combinations(ids, 2)):
            raise ValueError(f"{group}: small-group manifest omits at least one pair")
        yield from rows


def evaluate_case(case, papers, call):
    material = {"question": case["question"], "papers": {side: papers[case[side]] for side in SIDES}}
    shared, direct = v2.selection(case, papers)
    b = v2.category(call("B_all", case, {**material, "shared_topic": shared, "direct_response": direct}))
    proposal = call("split", case, material)
    if (
        proposal["proposed_type"] not in RELATIONS
        or not isinstance(proposal["proposition"], str)
        or not proposal["proposition"].strip()
    ):
        raise ValueError("invalid split proposition")
    found = locate_claims(proposal, material["papers"])
    response = call("support", case, {"proposition": proposal["proposition"], "claims": found})
    coherent = {side: response[side]["required_same_setting"] for side in SIDES}
    if not all(type(value) is bool for value in coherent.values()):
        raise ValueError("invalid cross-claim setting assessment")
    verified = {side: assess_support(found[side], response[side]["verdicts"]) for side in SIDES}
    comparison_material = {
        "question": case["question"],
        "claims": {
            side: [
                {"text": claim["text"], "role": claim["role"], "fragments": claim["selected_fragments"]}
                for claim in verified[side]
                if claim["accepted"] and claim["role"] != "detail"
            ]
            for side in SIDES
        },
    }
    comparison = call("compare", case, comparison_material)
    result = decide(proposal["proposed_type"], verified, comparison, coherent)
    return {
        **case,
        "compared": True,
        "comparison_reason": "all_pairs_small_group",
        "predictions": {"B_all": b, "C_v3": result["classification"]},
        "proposition": proposal["proposition"],
        "split": proposal,
        "support_assessment": response,
        "claims": verified,
        "comparison_input": comparison_material,
        "comparison": comparison,
        **result,
        "review_claims": (
            {f"{side}_claim": review_claim(verified[side]) for side in SIDES}
            if result["eligible_for_commentary"]
            else None
        ),
    }


def live_provider(protocol, directory, budget):
    v2._load_django()
    from django.conf import settings

    from apps.llm.client import _provider_call
    from apps.llm.pricing import cost, pricing_snapshot
    from apps.llm.schemas import ModelUsage, normalize_usage

    if (
        settings.LLM_MODE != "real"
        or settings.DEEPSEEK_MODEL != protocol["model"]
        or settings.DEEPSEEK_THINKING_MODE != protocol["thinking"]
    ):
        raise ValueError("model settings differ from the round-three protocol")
    used = Decimal(0)

    def call(task, case, material):
        nonlocal used
        body = {
            "model": protocol["model"],
            "thinking": {"type": protocol["thinking"]},
            "max_tokens": protocol["maximum"],
            "temperature": protocol["temperature"],
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": protocol["system"] + "\n" + protocol["prompts"][task]},
                {"role": "user", "content": json.dumps(material, ensure_ascii=False)},
            ],
        }
        rates = pricing_snapshot(mock=False)
        maximum = ModelUsage(
            input_tokens=len(json.dumps(body, ensure_ascii=False).encode()) + 128,
            output_tokens=protocol["maximum"],
        )
        reserve = cost(maximum, rates, reserve=True)
        if reserve is None or used + reserve > budget:
            raise ValueError("round-three budget exceeded")
        record = {
            "case_id": case["case_id"],
            "task": task,
            "request_sha256": v2.digest(body),
            "received": False,
        }
        charge = None
        try:
            raw = _provider_call(body)
            usage = normalize_usage(raw.get("usage"))
            charge = cost(usage, rates)
            record["usage"] = usage.raw
            choice = raw["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("model output did not terminate normally")
            result = json.loads(choice["message"]["content"])
            if not isinstance(result, dict):
                raise ValueError("expected a JSON object")
            record["received"] = True
            return result
        finally:
            used += reserve if charge is None else charge
            record.update(estimated_usd=str(charge) if charge is not None else None, reserve_usd=str(reserve))
            with (directory / "model-calls.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    return call


def run_comparisons(args, protocol, data, labels, cases):
    if not args.budget_usd.is_finite() or args.budget_usd <= 0:
        raise ValueError("the analysis budget must be positive")
    selected = [case for case in cases.values() if not args.group or case["group"] in args.group]
    if not selected or (args.group and {case["group"] for case in selected} != set(args.group)):
        raise ValueError("each selected group must exist in the small-group plan")
    provider = live_provider(protocol, args.output, args.budget_usd)
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "run_id": str(uuid.uuid4()),
        "protocol_sha256": v2.digest(protocol),
        "inputs_sha256": v2.digest(data),
        "labels_sha256": v2.digest(labels),
        "cases": [case["case_id"] for case in selected],
        "budget_usd": str(args.budget_usd),
    }
    v2.write_new(args.output / "manifest.json", manifest)
    results = []
    responses = {}

    def record_response(task, case, material):
        response = provider(task, case, material)
        case_id = case["case_id"]
        responses.setdefault(case_id, {})[task] = response
        with (args.output / "responses.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps({"case_id": case_id, "task": task, "response": response}, ensure_ascii=False)
                + "\n"
            )
        return response

    for case in selected:
        try:
            result = evaluate_case(case, data["papers"], record_response)
        except Exception as exc:
            v2.write_new(
                args.output / "failure.json",
                {
                    "case_id": case["case_id"],
                    "error": type(exc).__name__,
                    "completed_cases": len(results),
                },
            )
            raise
        results.append(result)
        with (args.output / "case-log.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
    v2.write_new(args.output / "responses.json", responses)
    v2.write_new(args.output / "predictions.json", results)
    v2.write_new(
        args.output / "complete.json",
        {
            "run_id": manifest["run_id"],
            "pairs": len(results),
            "predictions_sha256": v2.digest(results),
        },
    )


def score_live_result(directory, labels):
    manifest, complete, rows = (
        v2.read_json(directory / file) for file in ("manifest.json", "complete.json", "predictions.json")
    )
    if (
        manifest["run_id"] != complete["run_id"]
        or manifest["labels_sha256"] != v2.digest(labels)
        or complete["predictions_sha256"] != v2.digest(rows)
        or complete["pairs"] != len(rows)
        or manifest["cases"] != [row["case_id"] for row in rows]
        or len(set(manifest["cases"])) != len(rows)
    ):
        raise ValueError("prediction output, run manifest and locked labels do not agree")
    gold = labels["labels"]
    cohorts = defaultdict(list)
    for row in rows:
        cohorts[row["stratum"]].append({**row, "truth": gold[row["case_id"]]})
    return {
        "run_id": manifest["run_id"],
        "strata": {
            name: {
                **score(cohort, methods=("B_all", "C_v3")),
                "compared_pairs": sum(row["compared"] for row in cohort),
                "eligible_for_commentary": sum(row["eligible_for_commentary"] for row in cohort),
                "blocking_reasons": dict(
                    Counter(
                        reason["reason"]
                        for row in cohort
                        for reason in row["observations"]
                        if reason["blocking"]
                    )
                ),
            }
            for name, cohort in cohorts.items()
        },
    }


def audit_v2(root, review_csv=None):
    paths = {
        "inputs": "证据输入快照.json",
        "labels": "已绑定人工标签.json",
        "rows": "预测逐对快照.json",
        "protocol": "冻结模型与算法.json",
        "manifest": "运行清单.json",
        "complete": "完成清单.json",
    }
    files = {key: v2.read_json(root / name) for key, name in paths.items()}
    for key, manifest_key in (
        ("inputs", "dataset_sha256"),
        ("labels", "reference_sha256"),
        ("protocol", "protocol_sha256"),
    ):
        if v2.digest(files[key]) != files["manifest"][manifest_key]:
            raise ValueError(f"second-round {key} fingerprint mismatch")
    protocol = files["protocol"]
    matches = protocol == v2.freeze_protocol(protocol["model"], protocol["thinking"], protocol["maximum"])
    if (
        v2.digest(files["rows"]) != files["complete"]["predictions_sha256"]
        or len(files["rows"]) != files["complete"]["pairs"]
        or files["complete"]["run_id"] != files["manifest"]["run_id"]
    ):
        raise ValueError("second-round completion does not match predictions")
    v2.validate_inputs(files["inputs"], files["labels"])
    expected = v2.read_json(root / "scores.json")["strata"]
    gold = files["labels"]["labels"]
    rows = [{**row, "truth": gold[row["case_id"]]} for row in files["rows"]]
    for stratum in expected:
        cohort = [row for row in rows if row["stratum"] == stratum]
        reproduced = score(cohort, methods=("A", "B_old", "B_new", "C_old", "C_new"))
        if any(value != expected[stratum][key] for key, value in reproduced.items()):
            raise ValueError(f"second-round score mismatch: {stratum}")
    coverage = list(small_group_cases(files["inputs"]))
    by_group = Counter(row["group"] for row in coverage)
    missed = [
        r["case_id"]
        for r in rows
        if r["truth"] == "possible_conflict" and r["predictions"]["B_new"] == "not_detected"
    ]
    positives = [row for row in rows if row["truth"] == "possible_conflict"]
    after_support = Counter()
    for row in positives:
        reply = row["new_verification"]
        if reply:
            forced = {**reply, **{side: {**reply[side], "supported": True} for side in SIDES}}
            label, _, _ = v2.evaluate_new(forced, row["new_bindings"], row["alignment"]["classification"])
            after_support[label] += 1
    review_cases = []
    if review_csv is not None:
        with review_csv.open(encoding="utf-8-sig", newline="") as stream:
            review_ids = [row["编号"] for row in csv.DictReader(stream)]
        indexed = {row["case_id"]: row for row in rows}
        if not review_ids or len(review_ids) != len(set(review_ids)) or not set(review_ids) <= indexed.keys():
            raise ValueError("invalid or unknown cases in the review sheet")
        inputs = files["inputs"]["papers"]
        for case_id in review_ids:
            row = indexed[case_id]
            located = {}
            for side in SIDES:
                binding = v2.bind_side(row["alignment"][side], inputs[row[side]])
                if binding != row["new_bindings"][side]:
                    raise ValueError(f"{case_id}: saved evidence binding could not be reproduced")
                located[side] = {
                    "status": binding["status"],
                    "located_options": len(binding["options"]),
                    "positions": [
                        {key: option[key] for key in ("evidence_id", "page", "start", "end")}
                        for option in binding["options"]
                    ],
                }
            review_cases.append(
                {
                    "case_id": case_id,
                    "label": row["truth"],
                    "previous_disposition": row["new_disposition"],
                    "previous_bindings": located,
                }
            )
    return {
        "reproduced_v2_strata": expected,
        "v2_runtime_fingerprints_match_archive": matches,
        "evaluated_small_groups": dict(by_group),
        "planned_all_pair_count": len(coverage),
        "missed_positive_cases_now_in_comparison_plan": sorted(
            set(missed).intersection(row["case_id"] for row in coverage)
        ),
        "v2_after_support_forced_diagnostic": dict(after_support),
        "review_cases": review_cases,
        "model_calls": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    freeze = subparsers.add_parser("freeze")
    freeze.add_argument("output", type=Path)
    freeze.add_argument("--model", default="deepseek-flash")
    freeze.add_argument("--thinking", choices=("enabled", "disabled"), default="disabled")
    freeze.add_argument("--maximum", type=int, default=4096)
    audit = subparsers.add_parser("audit-v2")
    audit.add_argument("round_two", type=Path)
    audit.add_argument("output", type=Path)
    audit.add_argument("--review-csv", type=Path)
    replay = subparsers.add_parser("replay")
    run = subparsers.add_parser("run")
    for command in (replay, run):
        for field in ("protocol", "inputs", "labels", "output"):
            command.add_argument(field, type=Path)
    replay.add_argument("--responses", type=Path, required=True)
    run.add_argument("--budget-usd", type=Decimal, required=True)
    run.add_argument("--group", action="append")
    report = subparsers.add_parser("score")
    for field in ("result", "labels", "output"):
        report.add_argument(field, type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        v2.write_new(args.output, freeze_protocol(args.model, args.thinking, args.maximum))
    elif args.command == "audit-v2":
        v2.write_new(args.output, audit_v2(args.round_two, args.review_csv))
    elif args.command == "score":
        v2.write_new(args.output, score_live_result(args.result, v2.read_json(args.labels)))
    else:
        protocol, data, labels = map(v2.read_json, (args.protocol, args.inputs, args.labels))
        if protocol != freeze_protocol(protocol["model"], protocol["thinking"], protocol["maximum"]):
            raise ValueError("round-three protocol differs from current source")
        v2.validate_inputs(data, labels)
        cases = {row["case_id"]: row for row in small_group_cases(data)}
        if args.command == "run":
            run_comparisons(args, protocol, data, labels, cases)
            return
        transcripts = v2.read_json(args.responses)
        if not transcripts or not set(transcripts) <= cases.keys():
            raise ValueError("transcripts must identify planned cases from this snapshot")
        results = []
        for case_id in transcripts:
            results.append(
                evaluate_case(
                    cases[case_id],
                    data["papers"],
                    lambda task, case, _material: transcripts[case["case_id"]][task],
                )
            )
        v2.write_new(
            args.output,
            {
                "protocol_sha256": v2.digest(protocol),
                "inputs_sha256": v2.digest(data),
                "responses_sha256": v2.digest(transcripts),
                "results": results,
                "model_calls": 0,
            },
        )


if __name__ == "__main__":
    main()
