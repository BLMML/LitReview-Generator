from apps.parsing.quote_text import evidence_options, find_quote


def test_unwrap_only_at_source_line_break_and_keep_source_offsets():
    source = "Effects are unchanged. Changing the la-\nbels does not improve accuracy."
    match = find_quote(source, "Changing the labels does not improve accuracy.")
    assert match.method == "line_wrap"
    assert source[match.start:match.end] == "Changing the la-\nbels does not improve accuracy."
    assert find_quote("It uses end-to-end learning.", "It uses endtoend learning.") is None


def test_long_anchor_offers_complete_short_spans_without_editing_source():
    first = "Accuracy depends on the benchmark under the shared protocol. "
    second = (
        "The authors report the measurements with the paired baseline "
        "and preserve the observed negative effect. "
    )
    third = "The result applies to the provided instruments and the original evaluation sets."
    source = first + second + third
    anchor, choices = evidence_options("same-side-id", 4, source, source)
    assert anchor is not None and anchor.start == 0 and anchor.end == len(source)
    assert len(choices) > 1
    assert all(c["text"] == source[c["start"]:c["end"]] and c["page"] == 4 for c in choices)
    assert any(second.strip() == c["text"] for c in choices)
    _, other_choices = evidence_options("another-evidence-id", 4, source, source)
    assert {c["option_id"] for c in choices}.isdisjoint(c["option_id"] for c in other_choices)
