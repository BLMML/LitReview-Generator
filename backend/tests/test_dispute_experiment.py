import json
from copy import deepcopy

import pytest

from scripts import dispute_experiment as experiment
from scripts.score_disputes import score

LEFT = "In the trials, the revised method scores higher than the paired baseline."
RIGHT = "In the trials, the revised method scores lower than the paired baseline."


def source(text, eid):
    return {
        "fields": {key: [text] if key == "conclusions" else [] for key in experiment.PAPER_FIELDS},
        "sources": {eid: {"page": 4, "text": text}},
        "file_sha256": eid * 64,
    }


def claim(eid, text):
    return {"evidence_id": eid, "quote": text, "claim": text}


def run_inputs():
    papers = {
        "left": source(LEFT.replace("baseline", "base-\nline"), "l"),
        "right": source(RIGHT, "r"),
    }
    data = {
        "schema": "dispute-input-v2",
        "papers": papers,
        "cases": [
            {
                "case_id": "01",
                "stratum": "natural",
                "group": "N1",
                "left": "left",
                "right": "right",
                "question": "Compare results.",
                "selection": {"direct_response": {"paper": "left", "evidence_id": "l"}},
            }
        ],
    }
    gold = {
        "status": "human_locked",
        "dataset_sha256": experiment.digest(data),
        "labels": {"01": "different_conditions"},
    }
    return data, gold


def stub(task, _case, material):
    reply = {"classification": "possible_conflict", "reason": "comparison fixture"}
    if task == "align":
        reply.update(
            proposition="Performance on a task",
            conditions="Verify direct comparison.",
            left=claim("l", LEFT),
            right=claim("r", RIGHT),
        )
    if task == "old_verify":
        reply.update(left_supported=True, right_supported=True)
    if task == "new_verify":
        reply.update(
            comparison_kind="empirical",
            same_proposition=True,
            opposite=True,
            axes=dict.fromkeys(experiment.AXES, "aligned"),
        )
        reply["axes"]["intervention"] = "different"
        for side in ("left", "right"):
            reply[side] = {
                "option_id": material["options"][side][0]["option_id"],
                "reason": "fixture",
                "supported": True,
            }
    return reply


def test_both_versions_use_same_run_without_reusing_old_predictions(tmp_path):
    data, gold = run_inputs()
    calls = []

    def model(task, case, material):
        calls.append(task)
        assert "labels" not in material and "truth" not in material
        return stub(task, case, material)

    result = tmp_path / "fresh"
    experiment.launch(data, gold, {}, result, model)
    saved = json.loads((result / "predictions.json").read_text(encoding="utf-8"))
    assert saved[0]["predictions"] == {
        "A": "possible_conflict",
        "B_old": "not_detected",
        "B_new": "possible_conflict",
        "C_old": "insufficient_evidence",
        "C_new": "different_conditions",
    }
    assert calls == ["A", "B", "align", "old_verify", "new_verify"]
    with pytest.raises(FileExistsError):
        experiment.launch(data, gold, {}, result, model)
    assert len(calls) == 5
    complete = json.loads((result / "complete.json").read_text(encoding="utf-8"))
    assert complete["predictions_sha256"] == experiment.digest(saved)
    counts = score([{**saved[0], "truth": "different_conditions"}], methods=tuple(saved[0]["predictions"]))
    assert counts["methods"]["C_new"]["condition_difference_false_positive_rate"] == 0


def test_adjacent_unrelated_sentence_cannot_replace_overlong_original():
    long = "The original result depends on " + "an extremely limited observation " * 9 + "."
    unrelated = " The optimizer runs for a fixed number of epochs."
    proposal = claim("l", long)
    binding = experiment.bind_side(proposal, source(long + unrelated, "l"))
    assert binding["status"] == "no_overlapping_span" and not binding["options"]
    assert experiment.bind_side(proposal, source(long, "r"))["status"] == "missing_or_wrong_side_source"


def test_multiple_model_evidence_ids_require_one_located_source_on_the_cited_side():
    paper = source(LEFT, "l")
    paper["sources"]["neighbor"] = {
        "page": 5,
        "text": "A neighboring paragraph describes the training budget.",
    }
    proposal = claim(["neighbor", "another-paper", "l", "l"], LEFT)
    binding = experiment.bind_side(proposal, paper)
    assert binding["status"] == "original_preserved"
    assert binding["options"][0]["evidence_id"] == "l"
    assert experiment.legacy_bind(proposal, paper)["evidence_id"] == "l"

    paper["sources"]["neighbor"]["text"] = LEFT
    assert experiment.bind_side(proposal, paper)["status"] == "ambiguous_original_source"
    assert experiment.legacy_bind(proposal, paper) is None


def test_verifier_cannot_select_other_papers_source():
    a, b = (experiment.bind_side(claim(e, t), source(t, e)) for e, t in (("l", LEFT), ("r", RIGHT)))
    request = {"options": {"left": a["options"], "right": b["options"]}}
    reply = stub("new_verify", None, request)
    reply["left"]["option_id"] = b["options"][0]["option_id"]
    with pytest.raises(ValueError, match="cross-side"):
        experiment.evaluate_new(reply, {"left": a, "right": b}, "possible_conflict")


def test_call_failure_and_wrong_label_lock_do_not_publish_predictions(tmp_path):
    data, gold = run_inputs()
    wrong = deepcopy(gold)
    wrong["dataset_sha256"] = "not-the-current-corpus"

    def fail(*_args):
        raise TimeoutError("provider timeout")

    with pytest.raises(ValueError, match="human labels"):
        experiment.launch(data, wrong, {}, tmp_path / "wrong", fail)
    assert not (tmp_path / "wrong").exists()
    target = tmp_path / "attempted"
    with pytest.raises(TimeoutError):
        experiment.launch(data, gold, {}, target, fail)
    assert (target / "failure.json").exists()
    assert not (target / "predictions.json").exists() and not (target / "complete.json").exists()


def test_labels_lock_before_extraction_and_bind_only_to_reviewed_papers(tmp_path):
    data, _ = run_inputs()
    corpus = {
        "cases": [{key: value for key, value in data["cases"][0].items() if key != "selection"}],
        "papers": {key: {"sha256": value["file_sha256"]} for key, value in data["papers"].items()},
    }
    csv = tmp_path / "labels.csv"
    source = "case_id,group,stratum,left,right,question,最终标签\n01,N1,natural,left,right,Compare results.,"
    csv.write_text(source + "\n", encoding="utf-8-sig")
    with pytest.raises(ValueError, match="valid human label"):
        experiment.lock_reference(corpus, csv)
    csv.write_text(source + "条件不同\n", encoding="utf-8-sig")
    reference = experiment.lock_reference(corpus, csv)
    assert reference["status"] == "human_locked_corpus"
    bound = experiment.bind_reference(corpus, data, reference)
    assert bound["dataset_sha256"] == experiment.digest(data)
    data["papers"]["left"]["file_sha256"] = "different"
    with pytest.raises(ValueError, match="corpus differs"):
        experiment.bind_reference(corpus, data, reference)
