"""Source-text matching with reversible PDF line-wrap normalization."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from hashlib import sha256

_WRAP_HYPHEN = re.compile(r"(?<=[A-Za-z])[-\u00ad\ufffe](?=[ \t]*\r?\n[ \t]*[a-z])")
_DISCRETIONARY = re.compile(r"(?<=[A-Za-z])[\u00ad\ufffe](?=[a-z])")
_STOP = re.compile(r"[。！？!?]+[”’\"')）】]*|\.(?!\d)[”’\"')）】]*(?=\s|$)")
_ABBREVIATION = re.compile(
    r"\b(?:vs|v\.s|e\.g|i\.e|et al|fig|eq|sec|mr|dr|approx|cf)\.$|\b[A-Z]\.$",
    re.IGNORECASE,
)
_DEPENDENT_ENGLISH = re.compile(
    r"\b(?:this|these|that|those|such)\s+"
    r"(?:assumptions?|properties|premises?|findings?|observations?|results?|hypotheses|hypothesis)"
    r"\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QuoteMatch:
    start: int
    end: int
    method: str


def _normalized(text, *, repair_wrap=False):
    ignored = set()
    if repair_wrap:
        ignored = {m.start() for rule in (_WRAP_HYPHEN, _DISCRETIONARY) for m in rule.finditer(text)}
    chars, offsets = [], []
    for offset, char in enumerate(text):
        if offset in ignored or char.isspace():
            continue
        folded = unicodedata.normalize("NFKC", char)
        chars.extend(folded)
        offsets.extend([offset] * len(folded))
    return "".join(chars), offsets


def normalized_quote(text):
    return _normalized(text)[0]


def find_quote(source, quote):
    """Find a literal normalized occurrence, then allow only reversible line-wrap repairs."""
    for repair in (False, True):
        haystack, offsets = _normalized(source, repair_wrap=repair)
        needle, _ = _normalized(quote, repair_wrap=repair)
        index = haystack.find(needle) if needle else -1
        if index < 0:
            continue
        end = index + len(needle)
        # A match must not start or end inside the expansion of a ligature.
        if (index and offsets[index] == offsets[index - 1]) or (
            end < len(offsets) and offsets[end] == offsets[end - 1]
        ):
            continue
        return QuoteMatch(offsets[index], offsets[end - 1] + 1, "line_wrap" if repair else "literal")
    return None


def sentence_end_is_abbreviation(text):
    return bool(_ABBREVIATION.search(text.rstrip("”’\"')）】")))


def sentence_spans(text):
    """Return sentence offsets without treating decimals or ordinary abbreviations as boundaries."""
    start = 0
    for stop in _STOP.finditer(text):
        if sentence_end_is_abbreviation(text[:stop.end()]):
            continue
        raw = text[start:stop.end()]
        begin = start + len(raw) - len(raw.lstrip())
        yield begin, stop.end()
        start = stop.end()


def standalone_quote(text):
    """Rule out common PDF navigation, clause tails and isolated English references."""
    first = text.lstrip("“‘\"'([{（【").strip()
    if not first or first[0].isascii() and first[0].islower():
        return False
    if re.match(r"^(?:§|[•▪])|\bS(?:ection|ec\.)\s+\d+\s*[–-]\s*\d+\s*[•▪]", first):
        return False
    if re.search(r"[\u3400-\u9fff]", first):
        return True
    return len(re.findall(r"[A-Za-z]+", first)) >= 4 and not _DEPENDENT_ENGLISH.search(
        next((first[a:b] for a, b in sentence_spans(first)), first)
    )


def bounded_quotes(source, *, anchor=None, maximum=210, limit=5):
    """Offer intact spans around the cited wording. A short span still needs semantic verification."""
    windows = []
    spans = list(sentence_spans(source))
    candidates = spans + [(one[0], two[1]) for one, two in zip(spans[:-1], spans[1:], strict=True)]
    for start, stop in candidates:
        value = source[start:stop]
        if not standalone_quote(value) or not 16 <= len(normalized_quote(value)) <= maximum:
            continue
        overlaps = anchor is None or (start < anchor.end and stop > anchor.start)
        distance = 0 if anchor is None else max(anchor.start - stop, start - anchor.end, 0)
        windows.append((not overlaps, distance, start, stop))
    windows.sort()
    return [{"text": source[a:b], "start": a, "end": b} for _, _, a, b in windows[:limit]]


def evidence_options(evidence_id, page, source, quote):
    """Offer source-derived spans under an evidence ID known to belong to the cited paper."""
    anchor = find_quote(source, quote)
    identity = sha256(source.encode()).hexdigest()
    options = []
    for span in bounded_quotes(source, anchor=anchor):
        key = f"{evidence_id}:{identity}:{span['start']}:{span['end']}"
        options.append({
            **span, "option_id": sha256(key.encode()).hexdigest(), "evidence_id": evidence_id, "page": page
        })
    return anchor, options
