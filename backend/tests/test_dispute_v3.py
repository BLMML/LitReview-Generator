import json
from copy import deepcopy
from itertools import combinations

import pytest

from apps.analysis.claim_disputes import AXES, assess_support, decide, locate_claims
from apps.analysis.claim_numbers import missing_numbers, table_percent_context
from scripts.dispute_experiment_v3 import evaluate_case, small_group_cases

BENCHMARK = "All experiments used the same small-sample benchmark and recurrent baseline."
LEFT = "Attention improves accuracy by 2 percentage points."
RIGHT = "Attention decreases accuracy by 2 percentage points."
CASE = {
    "case_id": "test-1",
    "question": "Does attention change accuracy?",
    "left": "L",
    "right": "R",
    "selection": {"shared_topic": None},
}


def source(eid, text, page):
    return {eid: {"text": text, "page": page}}


def sides():
    return {
        "L": {"sources": {**source("lm", BENCHMARK, 3), **source("lr", LEFT, 4)}},
        "R": {"sources": {**source("rm", BENCHMARK, 3), **source("rr", RIGHT, 4)}},
    }


def comparison(kind="empirical_conflict", **adjustments):
    link = {
        "empirical_conflict": "opposite_outcome",
        "theoretical_disagreement": "opposed_explanation",
        "methodological_critique": "direct_critique",
    }
    return {
        "relation": kind,
        "same_proposition": True,
        "link": link.get(kind, "none"),
        "reason": "fixture compares the stated benchmark and direction",
        "axes": {
            axis: {"status": "aligned", "relevance": "decisive", "reason": "same controlled setup"}
            for axis in AXES
        },
        **adjustments,
    }


def judgment(located, *, supported=True, same_setting=True):
    return {
        row["id"]: {
            "fragment_ids": list(row["fragments"]),
            "supported": supported,
            "same_setting": same_setting,
            "reason": "fixture assessment",
        }
        for row in located
    }


def test_joint_support_preserves_core_with_both_sources_and_drops_unsupported_detail():
    draft_proposition = "UNVERIFIED_DRAFT_ARGUMENT"
    rejected_note = "REJECTED_DETAIL_REVIEW_NOTE"

    def model(task, case, material):
        assert "labels" not in material
        if task == "B_all":
            return {"classification": "possible_conflict"}
        if task == "split":
            return {
                "proposition": draft_proposition,
                "proposed_type": "empirical_conflict",
                **{
                    side: [
                        {
                            "text": f"{text} The benchmark is small-sample.",
                            "role": "core",
                            "anchors": [
                                {"evidence_id": f"{short}r", "quote": text},
                                {"evidence_id": f"{short}m", "quote": BENCHMARK},
                            ],
                        },
                        {
                            "text": "The paper reports 5 runs.",
                            "role": "detail",
                            "anchors": [{"evidence_id": f"{short}r", "quote": text}],
                        },
                    ]
                    for side, short, text in (("left", "l", LEFT), ("right", "r", RIGHT))
                },
            }
        if task == "support":
            answers = {
                side: {
                    "verdicts": judgment(claims),
                    "required_same_setting": True,
                }
                for side, claims in material["claims"].items()
            }
            for answer in answers.values():
                answer["verdicts"][next(key for key in answer["verdicts"] if key.endswith("-2"))][
                    "reason"
                ] = rejected_note
            return answers
        assert task == "compare"
        assert set(material) == {"question", "claims"} and material["question"] == CASE["question"]
        assert all(len(claims) == 1 for claims in material["claims"].values())
        serialized = json.dumps(material, ensure_ascii=False)
        assert all(value not in serialized for value in (draft_proposition, rejected_note, "5 runs"))
        return comparison()

    result = evaluate_case(CASE, sides(), model)
    assert result["classification"] == "possible_conflict" and result["dispute_type"] == "empirical_conflict"
    assert result["review_claims"]["left_claim"]["evidence_ids"] == ["lr", "lm"]
    assert {f["page"] for f in result["review_claims"]["left_claim"]["verified_fragments"]} == {3, 4}
    assert "5 runs" not in result["review_claims"]["left_claim"]["value"]
    assert all(not reason["blocking"] for reason in result["observations"])
    assert result["split"]["proposition"] == draft_proposition
    assert result["support_assessment"]["left"]["verdicts"]["left-2"]["reason"] == rejected_note


def test_missing_numeric_qualifier_foreign_evidence_and_setting_failure_are_logged_together():
    claim = {
        "id": "left-1",
        "text": "Accuracy rose 20% over the baseline",
        "role": "required_qualifier",
        "fragments": {"left-1-1": {"text": "Accuracy rose 20 points over the baseline."}},
    }
    verdicts = {
        "left-1": {
            "fragment_ids": ["left-1-1", "right-1-1"],
            "supported": False,
            "same_setting": False,
            "reason": "measure and setting are inconsistent",
        }
    }
    checked = assess_support([claim], verdicts)
    other = deepcopy(checked[0]) | {"accepted": True, "failures": []}
    final = comparison()
    final["axes"]["baseline"].update(status="different")
    final["axes"]["metric_aggregation"].update(status="unknown")
    final["same_proposition"] = False
    result = decide(
        "empirical_conflict", {"left": checked, "right": [other]}, final, {"left": False, "right": True}
    )
    assert result["classification"] == "insufficient_evidence"
    assert {
        "fragment_not_from_this_claim",
        "claim_not_supported",
        "incompatible_evidence_settings",
        "numeric_detail_not_supported",
        "required_claims_span_settings",
        "material_condition_difference",
        "material_comparability_unknown",
        "different_or_unverified_proposition",
    } <= {reason["reason"] for reason in result["observations"]}


@pytest.mark.parametrize("kind", ["theoretical_disagreement", "methodological_critique"])
def test_incidental_conditions_do_not_suppress_a_direct_explanation_or_method_disagreement(kind):
    side = [{"id": "1", "role": "core", "accepted": True}]
    final = comparison(kind)
    final["axes"]["task_data"].update(status="different", relevance="incidental")
    final["axes"]["metric_aggregation"].update(status="not_applicable", relevance="not_applicable")
    verified = {"left": side, "right": side}
    coherent = {"left": True, "right": True}
    assert decide(kind, verified, final, coherent)["dispute_type"] == kind
    final["link"] = "none"
    assert decide(kind, verified, final, coherent)["classification"] == "insufficient_evidence"
    final["axes"]["task_data"].update(relevance="decisive")
    assert decide(kind, verified, final, coherent)["classification"] == "different_conditions"


def test_five_papers_schedule_all_ten_cases_even_without_shared_topics():
    data = {
        "papers": dict.fromkeys("ABCDE"),
        "cases": [
            {"group": "N5", "left": left, "right": right, "selection": {"shared_topic": None}}
            for left, right in combinations("ABCDE", 2)
        ],
    }
    assert len(list(small_group_cases(data))) == 10
    data["cases"].pop(0)
    with pytest.raises(ValueError, match="omits at least one pair"):
        list(small_group_cases(data))


def test_decimal_equivalence_and_formula_exponents_do_not_capture_model_ids():
    evidence = [{"text": "N ∝ C0.73 and S ∝ C0.03. The separate fit was Q ∝ C⁰·⁵⁰. Checkpoint GPT0.12."}]
    assert missing_numbers("模型指数为 0.730，步数指数为 0.030，另一拟合指数为 .5。", evidence) == []
    assert missing_numbers("另一拟合指数为 0.12。", evidence) == ["0.12"]
    assert missing_numbers("错误率不到20%。", [{"text": "Error rates never dip below20%."}]) == []
    assert missing_numbers(
        "The difference is 20%.", [{"text": "The difference is 20 percentage points."}]
    ) == ["20%"]


def test_selected_cell_inherits_only_its_verified_table_unit():
    row = "Synthetic        11.3     1.700     4.6"
    table = row + "\n\nTable 2: Error rates (%) of nonlinear probes."
    eid = "layout-table-proof"
    parsed = {
        "left": {"sources": {"old": {"text": row, "page": 5}, eid: {"text": table, "page": 5}}},
        "right": {"sources": {"right": {"text": row, "page": 5}}},
    }
    proposed = {
        side: [
            {
                "text": "The error rate is 1.7%.",
                "role": "core",
                "anchors": [{"evidence_id": key, "quote": row}],
            }
        ]
        for side, key in (("left", "old"), ("right", "right"))
    }
    located = locate_claims(proposed, parsed)
    left = assess_support(located["left"], judgment(located["left"]))[0]
    right = assess_support(located["right"], judgment(located["right"]))[0]
    assert left["accepted"] and left["selected_fragments"][0]["numeric_context"]["evidence_id"] == eid
    assert right["missing_numbers"] == ["1.7%"]
    assert table_percent_context(eid, table + "\nTable 3: Latency (ms).", 0, len(row)) is None
    assert table_percent_context(eid, table.replace("(%)", ""), 0, len(row)) is None
    assert table_percent_context(eid, table, 0, row.index("1.700"))["cells"] == ["11.3"]


def test_comparability_uses_final_relation_and_primary_metric():
    side = [{"id": "1", "role": "core", "accepted": True}]
    verified = {"left": side, "right": side}
    coherent = {"left": True, "right": True}
    final = comparison()
    final["axes"]["metric_aggregation"].update(status="unknown", relevance="decisive")
    assert (
        decide("empirical_conflict", verified, final, coherent)["classification"] == "insufficient_evidence"
    )
    final["axes"]["metric_aggregation"].update(relevance="incidental")
    assert decide("empirical_conflict", verified, final, coherent)["classification"] == "possible_conflict"
    final["axes"]["intervention"].update(status="different", relevance="decisive")
    assert decide("empirical_conflict", verified, final, coherent)["classification"] == "different_conditions"
    final.update(relation="complementary", link="none")
    assert decide("empirical_conflict", verified, final, coherent)["classification"] == "complementary"
