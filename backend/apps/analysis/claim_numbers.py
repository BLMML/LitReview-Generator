"""Conservative numeric comparison for quotations and verified PDF table excerpts."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

_VALUE = r"[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_NUMBER = re.compile(rf"(?<![a-zA-Z0-9.])(?P<value>{_VALUE})(?P<percent>\s*%)?")
_GLUED_PERCENT = re.compile(rf"\b(?:below|above|over|under|of|by|at|than)\s*(?P<value>{_VALUE})\s*%")
_INLINE_POWER = re.compile(r"[∝∼~]\s*(?:\([A-Za-z][A-Za-z_]*\)|[A-Za-z])\s*(?P<value>[+-]?\d+\.\d+)")
_SUPER = re.compile(r"(?<=[A-Za-z)])([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+(?:[.·][⁰¹²³⁴⁵⁶⁷⁸⁹]+)?)")
_SUPERSCRIPT_CHARS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻·", "0123456789+-.")
_CAPTION = re.compile(r"(?mi)^\s*Table\s+\d+\s*[:|].*")
_PERCENT_UNIT = re.compile(r"\b(?:accuracy|error rates?|precision|recall|proportion)\s*\(%\)", re.I)
_OTHER_UNIT = re.compile(r"\((?:ms|s|sec|seconds|mb|gb|flops|tokens|bits|points|pp)\)", re.I)
_TABLE_ROW = re.compile(rf"^\s*\S.*? {{2,}}(?P<cells>{_VALUE}(?: {{2,}}{_VALUE})+)\s*$")


def _normalize(text):
    with_powers = _SUPER.sub(lambda match: "^" + match[1].translate(_SUPERSCRIPT_CHARS), text)
    return unicodedata.normalize("NFKC", with_powers).replace("−", "-")


def _value(text):
    return Decimal(text.replace(",", ""))


def _numbers(text):
    normalized = _normalize(text)
    numbers = {(_value(match["value"]), bool(match["percent"])) for match in _NUMBER.finditer(normalized)}
    numbers.update((_value(match["value"]), True) for match in _GLUED_PERCENT.finditer(normalized))
    numbers.update((_value(match["value"]), False) for match in _INLINE_POWER.finditer(normalized))
    return numbers


def table_percent_context(evidence_id, text, start, end):
    """Inherit a rate unit only for completely quoted cells in one vetted PDF table."""
    if not evidence_id.startswith("layout-table-"):
        return None
    headers = list(_CAPTION.finditer(text))
    if len(headers) != 1:
        return None
    caption = headers[0]
    if not _PERCENT_UNIT.search(caption[0]) or _OTHER_UNIT.search(caption[0]):
        return None
    position, attached = 0, []
    for line in text.splitlines(keepends=True):
        row = _TABLE_ROW.fullmatch(line.rstrip("\r\n"))
        if row:
            for cell in _NUMBER.finditer(row["cells"]):
                left = position + row.start("cells") + cell.start()
                right = position + row.start("cells") + cell.end()
                if start <= left < right <= end:
                    attached.append(cell["value"])
        position += len(line)
    if not attached:
        return None
    return {
        "evidence_id": evidence_id,
        "start": caption.start(),
        "end": caption.end(),
        "text": caption[0].strip(),
        "unit": "%",
        "cells": attached,
    }


def missing_numbers(text, fragments):
    supported = set().union(*(_numbers(fragment["text"]) for fragment in fragments))
    for fragment in fragments:
        context = fragment.get("numeric_context")
        if context:
            supported.update((_value(cell), True) for cell in context["cells"])
    return sorted(f"{value}{'%' if percent else ''}" for value, percent in _numbers(text) - supported)
