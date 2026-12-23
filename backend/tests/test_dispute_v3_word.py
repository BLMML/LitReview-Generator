import json
from types import SimpleNamespace

import pytest
from docx import Document
from tests import test_m10_reviews as m10
from tests import test_m11_reviews as m11
from tests.test_dispute_v3 import BENCHMARK, LEFT, RIGHT, comparison, judgment

from apps.analysis.claim_disputes import review_claim
from apps.analysis.models import Dispute
from apps.common.storage import open_asset
from apps.parsing.models import EvidenceChunk
from apps.reviews.research_evidence import INSUFFICIENT_DISPUTES, dispute_issue
from scripts.dispute_experiment_v3 import evaluate_case

OTHER_BENCHMARK = "All experiments used a different large-sample benchmark and wide recurrent baseline."


@pytest.fixture
def review_paper_pages(request):
    right_setup = OTHER_BENCHMARK if request.param else BENCHMARK
    return {
        name: [*m10.REVIEW_PAGES[:2], f"3. Method\n{setup}", f"4. Results\n{result}", m10.REVIEW_PAGES[4]]
        for name, setup, result in (("alpha", BENCHMARK, LEFT), ("beta", right_setup, RIGHT))
    }


@pytest.fixture
def run_ready(client_a, project_a, monkeypatch, review_paper_pages):
    return m10.make_review_run(client_a, project_a, monkeypatch, review_paper_pages)


def _compared(run, condition_only):
    papers = {
        paper.file_asset.original_filename.split(".")[0]: paper
        for paper in run.run_papers.select_related("file_asset")
    }
    ids = {side: str(papers[name].paper_id) for side, name in (("left", "alpha"), ("right", "beta"))}
    originals, source = {}, {}
    for side, name in (("left", "alpha"), ("right", "beta")):
        paragraphs = EvidenceChunk.objects.filter(parsed_document_id=papers[name].parsed_document_id)
        originals[side] = {str(row.id): {"page": row.page_number, "text": row.text} for row in paragraphs}
        result = LEFT if side == "left" else RIGHT
        setup = OTHER_BENCHMARK if side == "right" and condition_only else BENCHMARK
        anchors = [
            {
                "evidence_id": next(eid for eid, item in originals[side].items() if quote in item["text"]),
                "quote": quote,
            }
            for quote in (setup, result)
        ]
        source[side] = [{"text": f"{result} {setup}", "role": "core", "anchors": anchors}]

    def response(task, _case, material):
        relation = "condition_difference" if condition_only else "empirical_conflict"
        if task == "B_all":
            return {"classification": "different_conditions" if condition_only else "possible_conflict"}
        if task == "split":
            return {
                "proposition": "Accuracy with attention on the benchmark",
                "proposed_type": relation,
                **source,
            }
        if task == "support":
            return {
                side: {"required_same_setting": True, "verdicts": judgment(claims)}
                for side, claims in material["claims"].items()
            }
        final = comparison(relation)
        if condition_only:
            final["axes"]["task_data"].update(status="different")
        return final

    case = {"case_id": "offline-word", "question": run.research_question, "selection": {}, **ids}
    return ids, evaluate_case(
        case, {ids[side]: {"sources": rows} for side, rows in originals.items()}, response
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "review_paper_pages", [False, True], indirect=True, ids=["conflict", "condition_difference"]
)
def test_offline_v3_word_acceptance(client_a, run_ready, review_paper_pages, monkeypatch, tmp_path):
    condition_only = OTHER_BENCHMARK in review_paper_pages["beta"][2]
    ids, compared = _compared(run_ready, condition_only)
    assert compared["classification"] == ("different_conditions" if condition_only else "possible_conflict")
    claims = compared["review_claims"] or {
        f"{side}_claim": review_claim(rows) for side, rows in compared["claims"].items()
    }
    Dispute.objects.create(
        run=run_ready,
        left_paper_id=ids["left"],
        right_paper_id=ids["right"],
        classification=compared["classification"],
        reason=compared["comparison"]["reason"],
        conditions={"dispute_type": compared["assessed_type"]},
        **claims,
    )
    evidence_ids = [eid for claim in claims.values() for eid in claim["evidence_ids"]]
    assert len(evidence_ids) == 4
    comparison_text = "同一小样本基准和循环基线上，两篇论文分别报告准确率上升和下降两个百分点。"
    limitation_calls = []

    def write(request, allowed):
        key = request.payload["section_key"]
        payload = m10._section_payload(key, allowed)
        if key != "limitations":
            return payload
        limitation_calls.append(key)
        (candidate,) = json.loads(request.payload["dispute_context"])["allowed"]
        assert candidate["required_evidence_ids"] == evidence_ids
        assert dispute_issue(
            {
                "kind": "claim",
                "text": comparison_text,
                "controversy_number": 1,
                "evidence_ids": evidence_ids[1:],
            },
            [candidate],
        )
        payload["blocks"] = [
            {**payload["blocks"][0], "evidence_ids": evidence_ids, "text": comparison_text},
            {
                **payload["blocks"][1],
                "evidence_ids": evidence_ids,
                "text": "该分歧限于文中共同报告的基准及基线，现有证据不足以归因。",
            },
        ]
        return payload

    m10._patch_sections(monkeypatch, override=write)
    accepted = m10._create_review(client_a, run_ready).json()["data"]
    review, revision = m10._generate(client_a, accepted["resource_id"], accepted["job_id"])
    section = next(row for row in revision.sections if row["section_key"] == "limitations")
    assert section["blocks"][0]["text"] == INSUFFICIENT_DISPUTES
    assert bool(limitation_calls) != condition_only
    generated = SimpleNamespace(review=review, revision=revision, run=run_ready)
    generated.report, _ = m11.finish_validation(client_a, generated, monkeypatch)
    export, _ = m11.finish_export(client_a, generated)
    filename = "条件差异_离线验收.docx" if condition_only else "双侧联合证据_离线验收.docx"
    path = tmp_path / filename
    with open_asset(export.file_asset) as stream:
        path.write_bytes(stream.read())
    paragraphs = [paragraph.text for paragraph in Document(path).paragraphs]
    assert INSUFFICIENT_DISPUTES in paragraphs
    if condition_only:
        assert all(comparison_text not in paragraph for paragraph in paragraphs)
        assert not any(block.get("controversy_number") for block in section["blocks"])
    else:
        [word_block] = [paragraph for paragraph in paragraphs if paragraph.startswith(comparison_text)]
        for paper in ("alpha.pdf", "beta.pdf"):
            for page in (3, 4):
                assert f"《{paper}》第{page}页，第" in word_block
        assert word_block.count("段，第") >= 4
