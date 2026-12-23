"""Offline comparison of quote binding rules against a frozen dispute experiment."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from apps.parsing.quote_text import evidence_options, normalized_quote  # noqa: E402


def replay_pair(pair, inputs):
    sides = {}
    for side in ("left", "right"):
        proposal = pair["C_evidence"]["alignment"][side]
        eid = proposal["evidence_id"]
        source = inputs["papers"][pair[side]]["sources"].get(eid)
        if not source or not proposal["claim"].strip():
            sides[side] = {"original": False, "line_wrap": False, "options": [], "reason": "invalid_side"}
            continue
        text = source["text"]
        quote = normalized_quote(proposal["quote"])
        anchor, options = evidence_options(eid, source["page"], text, proposal["quote"])
        length_ok = 12 <= len(quote) <= 230
        sides[side] = {
            "original": length_ok and quote in normalized_quote(text),
            "line_wrap": length_ok and anchor is not None,
            "anchor": (
                None if anchor is None else {"start": anchor.start, "end": anchor.end, "mode": anchor.method}
            ),
            "options": options,
        }
    return {
        "case_id": pair["case_id"],
        "group": pair["group"],
        "truth": pair.get("truth"),
        "sides": sides,
    }


def compare(pairs_file, inputs_dir):
    pairs = json.loads(pairs_file.read_text(encoding="utf-8-sig"))
    inputs = {
        group: json.loads((inputs_dir / f"{group}-inputs.json").read_text(encoding="utf-8-sig"))
        for group in {pair["group"] for pair in pairs}
    }
    rows = [replay_pair(pair, inputs[pair["group"]]) for pair in pairs]
    counts = Counter()
    for pair in rows:
        if pair["group"] == "01":
            continue
        for category in ("all", "scored"):
            if category == "scored" and pair["truth"] in (None, "insufficient_evidence"):
                continue
            counts[(category, "pairs")] += 1
            for method in ("original", "line_wrap", "options"):
                counts[(category, method)] += all(side[method] for side in pair["sides"].values())
    return {
        "summary": {
            c: {k: counts[(c, k)] for k in ("pairs", "original", "line_wrap", "options")}
            for c in ("all", "scored")
        },
        "pairs": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path, help="Frozen per-pair predictions JSON")
    parser.add_argument("inputs", type=Path, help="Directory with the frozen group inputs")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.predictions, args.inputs)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
