"""Verify atomic claims before deciding which disputes can be used in a review."""

from __future__ import annotations

from apps.analysis.claim_numbers import missing_numbers, table_percent_context
from apps.parsing.quote_text import find_quote, normalized_quote

SIDES = ("left", "right")
AXES = ("task_data", "model_scope", "intervention", "baseline", "metric_aggregation")
TYPES = {
    "empirical_conflict": "opposite_outcome",
    "theoretical_disagreement": "opposed_explanation",
    "methodological_critique": "direct_critique",
}
RELATIONS = {*TYPES, "condition_difference", "complementary", "undetermined"}
ROLES = {"core", "required_qualifier", "detail"}
MAX_CLAIMS = 6
MAX_FRAGMENTS = 4


def _required(claim):
    return claim["role"] != "detail"


def _numeric_context(eid, source, hit, sources):
    if eid.startswith("layout-table-"):
        return table_percent_context(eid, source["text"], hit.start, hit.end)
    quoted = source["text"][hit.start : hit.end]
    candidates = [
        (key, row, match)
        for key, row in sources.items()
        if key.startswith("layout-table-")
        and row["page"] == source["page"]
        and (match := find_quote(row["text"], quoted))
    ]
    if len(candidates) == 1:
        key, row, match = candidates[0]
        return table_percent_context(key, row["text"], match.start, match.end)
    return None


def locate_claims(proposal, papers):
    """Resolve proposed fragments to literal ranges in the cited side's frozen sources."""
    claims = {}
    for side in SIDES:
        rows = proposal[side]
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CLAIMS:
            raise ValueError("each side must propose one to six atomic claims")
        sources = papers[side]["sources"]
        claims[side] = []
        for i, row in enumerate(rows, start=1):
            value, role, anchors = row["text"], row["role"], row["anchors"]
            if (
                not isinstance(value, str)
                or not value.strip()
                or role not in ROLES
                or not isinstance(anchors, list)
                or len(anchors) > MAX_FRAGMENTS
            ):
                raise ValueError("invalid atomic claim")
            claim_id = f"{side}-{i}"
            fragments, errors, spans = {}, [], set()
            for j, anchor in enumerate(anchors, start=1):
                eid, quote = anchor.get("evidence_id"), anchor.get("quote")
                source = sources.get(eid) if isinstance(eid, str) else None
                if source is None:
                    errors.append({"anchor": j, "reason": "source_not_on_this_side"})
                    continue
                hit = (
                    find_quote(source["text"], quote)
                    if isinstance(quote, str) and 8 <= len(normalized_quote(quote)) <= 480
                    else None
                )
                if not hit:
                    errors.append({"anchor": j, "reason": "quotation_not_located"})
                    continue
                span = (eid, hit.start, hit.end)
                if span in spans:
                    continue
                spans.add(span)
                fragment = {
                    "evidence_id": eid,
                    "page": source["page"],
                    "start": hit.start,
                    "end": hit.end,
                    "text": source["text"][hit.start : hit.end],
                    "match": hit.method,
                }
                if context := _numeric_context(eid, source, hit, sources):
                    fragment["numeric_context"] = context
                fragments[f"{claim_id}-{j}"] = fragment
            claims[side].append(
                {
                    "id": claim_id,
                    "text": value.strip(),
                    "role": role,
                    "fragments": fragments,
                    "location_failures": errors,
                }
            )
        if not any(row["role"] == "core" for row in claims[side]):
            raise ValueError("each side requires a core claim")
    return claims


def assess_support(claims, verdicts):
    """Support requires owned, located fragments and a coherent experiment setting."""
    expected = {row["id"] for row in claims}
    if set(verdicts) != expected:
        raise ValueError("verification must cover each located claim exactly once")
    checked = []
    for claim in claims:
        verdict = verdicts[claim["id"]]
        picked = verdict["fragment_ids"]
        if (
            not isinstance(picked, list)
            or not all(isinstance(item, str) for item in picked)
            or len(set(picked)) != len(picked)
            or type(verdict["supported"]) is not bool
            or type(verdict["same_setting"]) is not bool
            or not isinstance(verdict["reason"], str)
        ):
            raise ValueError("invalid claim verification response")
        fragments = [claim["fragments"][item] for item in picked if item in claim["fragments"]]
        reasons = []
        if len(fragments) != len(picked):
            reasons.append("fragment_not_from_this_claim")
        if not fragments:
            reasons.append("no_verified_fragment")
        if not verdict["same_setting"]:
            reasons.append("incompatible_evidence_settings")
        if not verdict["supported"]:
            reasons.append("claim_not_supported")
        absent_numbers = missing_numbers(claim["text"], fragments)
        if absent_numbers:
            reasons.append("numeric_detail_not_supported")
        checked.append(
            {
                **claim,
                "accepted": not reasons,
                "selected_fragments": fragments,
                "failures": reasons,
                "missing_numbers": absent_numbers,
                "verification_reason": verdict["reason"],
            }
        )
    return checked


def decide(proposed_type, sides, comparison, coherent):
    """Record both evidence and comparability failures without short-circuiting."""
    relation, axes = comparison["relation"], comparison["axes"]
    if relation not in RELATIONS or set(axes) != set(AXES):
        raise ValueError("invalid comparison type or axes")
    if type(comparison["same_proposition"]) is not bool or not isinstance(comparison["reason"], str):
        raise ValueError("invalid proposition assessment")
    observations = []
    for side in SIDES:
        if not coherent[side]:
            observations.append({"side": side, "reason": "required_claims_span_settings", "blocking": True})
        for claim in sides[side]:
            if not claim["accepted"]:
                observations.extend(
                    {
                        "side": side,
                        "claim_id": claim["id"],
                        "reason": reason,
                        "blocking": _required(claim),
                    }
                    for reason in claim["failures"]
                )
    relation_checks = relation in TYPES
    material_difference = False
    for axis, judgment in axes.items():
        status, relevance = judgment["status"], judgment["relevance"]
        if (
            status not in {"aligned", "different", "unknown", "not_applicable"}
            or relevance not in {"decisive", "incidental", "unknown", "not_applicable"}
            or (status == "not_applicable") != (relevance == "not_applicable")
            or not isinstance(judgment["reason"], str)
            or not judgment["reason"].strip()
        ):
            raise ValueError(f"invalid axis assessment: {axis}")
        if relevance == "decisive" and status == "different":
            material_difference = True
            if relation_checks or relation == "condition_difference":
                observations.append(
                    {"axis": axis, "reason": "material_condition_difference", "blocking": True}
                )
        elif relation_checks and (
            (status == "unknown" and relevance in {"decisive", "unknown"})
            or (status == "different" and relevance == "unknown")
        ):
            observations.append({"axis": axis, "reason": "material_comparability_unknown", "blocking": True})
    if relation_checks and not comparison["same_proposition"]:
        observations.append({"reason": "different_or_unverified_proposition", "blocking": True})
    if relation in TYPES and comparison.get("link") != TYPES[relation]:
        observations.append({"reason": "disagreement_link_not_supported", "blocking": True})
    if relation == "condition_difference" and not material_difference:
        observations.append({"reason": "condition_difference_not_established", "blocking": True})
    if relation == "empirical_conflict" and not any(
        j["status"] == "aligned" and j["relevance"] == "decisive" for j in axes.values()
    ):
        observations.append({"reason": "no_aligned_decisive_empirical_axis", "blocking": True})
    missing_required = not all(coherent.values()) or any(
        not claim["accepted"] and _required(claim) for rows in sides.values() for claim in rows
    )
    if missing_required:
        classification = "insufficient_evidence"
    elif material_difference and (relation_checks or relation == "condition_difference"):
        classification = "different_conditions"
    elif relation == "complementary":
        classification = "complementary"
    elif relation in TYPES and not any(row["blocking"] for row in observations):
        classification = "possible_conflict"
    else:
        classification = "insufficient_evidence"
    return {
        "classification": classification,
        "proposed_type": proposed_type,
        "assessed_type": relation,
        "dispute_type": relation if classification == "possible_conflict" else None,
        "eligible_for_commentary": classification == "possible_conflict",
        "observations": observations,
    }


def review_claim(rows):
    """Project accepted atomic claims to the existing Dispute claim storage shape."""
    accepted = [claim for claim in rows if claim["accepted"] and _required(claim)]
    fragments = {
        (fragment["evidence_id"], fragment["start"], fragment["end"]): fragment
        for claim in accepted
        for fragment in claim["selected_fragments"]
    }
    return {
        "value": "；".join(claim["text"] for claim in accepted),
        "evidence_ids": list(dict.fromkeys(eid for eid, _, _ in fragments)),
        "verified_fragments": list(fragments.values()),
    }
