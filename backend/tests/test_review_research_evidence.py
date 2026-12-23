from apps.reviews.research_evidence import _result_rows, dispute_issue, result_blocks


def test_table_result_keeps_correct_only_and_better_columns_distinct():
    table = """Dataset # Questions LC Correct RAG Correct LC Only RAG Only LC Better RAG Better
SameDirection 200 90 50 68 28 83 51
MultiDoc2Dial 158 14 38 5 29 65 58
Overall 358 104 88 73 57 148 109
Table 4: Performance across test sets."""
    rows = list(_result_rows(table))
    assert len(rows) == 1
    assert rows[0]["correct"] == [14, 38]
    assert rows[0]["better"] == [65, 58]
    block = next(result_blocks([{**rows[0], "evidence_ids": ["table"], "better_label": "宽松判定 F1 更高"}]))
    assert "严格判定正确题数为 LC 14 题、RAG 38 题，RAG 占优" in block["text"]
    assert "LC 65 题、RAG 58 题，LC 占优" in block["text"]


def test_dispute_must_bind_to_both_sides_of_the_same_candidate():
    disputes = [{"left_claim": {"evidence_ids": ["L"]}, "right_claim": {"evidence_ids": ["R"]}}]
    block = {"kind": "claim", "text": "可能分歧", "controversy_number": 1, "evidence_ids": ["L", "other"]}
    assert dispute_issue(block, disputes)
    assert dispute_issue({**block, "evidence_ids": ["L", "R"]}, disputes) is None
    assert dispute_issue({**block, "evidence_ids": ["L", "R"]}, [])
