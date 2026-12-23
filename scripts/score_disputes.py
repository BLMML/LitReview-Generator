"""Score three dispute detectors on the same independently adjudicated paper pairs."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

METHODS = ("A", "B", "C")
CONFLICT = "possible_conflict"
DIFFERENT_CONDITIONS = "different_conditions"
EVIDENCE_INSUFFICIENT = "insufficient_evidence"
MISSED = "not_detected"
LABELS = {CONFLICT, DIFFERENT_CONDITIONS, "complementary", EVIDENCE_INSUFFICIENT}


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def score(
    rows: list[dict[str, Any]], *, methods: tuple[str, ...] = METHODS
) -> dict[str, Any]:
    """Expected input is one row per pair, with final adjudication and every method prediction."""
    if not isinstance(rows, list):
        raise ValueError("评测数据必须是数组")
    seen = set()
    exclusions = []
    condition_difference_cases = 0
    counts = {method: Counter() for method in methods}
    errors = {method: [] for method in methods}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("每个论文组合必须是对象")
        case_id = row.get("case_id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError("case_id 必须非空且唯一")
        seen.add(case_id)
        truth, predictions = row.get("truth"), row.get("predictions")
        if not isinstance(truth, str) or truth not in LABELS:
            raise ValueError(f"{case_id} 缺少有效的人工裁决")
        if not isinstance(predictions, dict) or set(predictions) != set(methods):
            raise ValueError(f"{case_id} 必须显式登记全部方法的预测")
        if any(not isinstance(p, str) or p not in LABELS | {MISSED} for p in predictions.values()):
            raise ValueError(f"{case_id} 存在无效预测")
        if truth == EVIDENCE_INSUFFICIENT:
            exclusions.append(case_id)
            continue
        if truth == DIFFERENT_CONDITIONS:
            condition_difference_cases += 1
        for method, prediction in predictions.items():
            if prediction == CONFLICT:
                error_type = "tp" if truth == CONFLICT else "fp"
            else:
                error_type = "fn" if truth == CONFLICT else "tn"
            counts[method][error_type] += 1
            if error_type in {"fn", "fp"}:
                errors[method].append({"case_id": case_id, "truth": truth, "prediction": prediction})
            if error_type == "fp" and truth == DIFFERENT_CONDITIONS:
                counts[method]["condition_difference_fp"] += 1

    results = {}
    for method, counter in counts.items():
        tp, fp, fn, tn = (counter[key] for key in ("tp", "fp", "fn", "tn"))
        results[method] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": _ratio(tp, tp + fp),
            "recall": _ratio(tp, tp + fn),
            "f1": _ratio(2 * tp, 2 * tp + fp + fn),
            "accuracy": _ratio(tp + tn, tp + fp + fn + tn),
            "false_positive_rate": _ratio(fp, fp + tn),
            "condition_difference_fp": counter["condition_difference_fp"],
            "condition_difference_false_positive_rate": _ratio(
                counter["condition_difference_fp"], condition_difference_cases
            ),
            "errors": errors[method],
        }
    return {
        "total_cases": len(rows),
        "scored_cases": len(rows) - len(exclusions),
        "condition_difference_cases": condition_difference_cases,
        "excluded_insufficient_evidence": exclusions,
        "methods": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="汇总争议识别 A/B/C 对照实验")
    parser.add_argument("adjudicated_json", type=Path, help="含裁决与预测的 JSON 数组")
    args = parser.parse_args()
    try:
        summary = score(json.loads(args.adjudicated_json.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
