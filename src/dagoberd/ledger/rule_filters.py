"""Compile attribute filters and legacy purpose regular expressions."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from fnmatch import translate
from typing import Any

# Invalid as a legacy regular expression, so stored rules remain unambiguous.
PREFIX = "(?filter)"
FIELDS = {
    "purpose",
    "counterparty",
    "reference",
    "merchant",
    "currency",
    "booking_date",
    "valuta_date",
    "booking_status",
    "note",
    "amount",
}
Record = Mapping[str, Any]
Predicate = Callable[[Record], bool]


def compile_pattern(pattern: str, *, hint: bool = False) -> Predicate:
    if not pattern.startswith(PREFIX):
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as error:
            raise ValueError(f"Invalid regular expression: {error}") from error

        def legacy(row: Record) -> bool:
            text = row["purpose"]
            if hint:
                text = " ".join(
                    str(row.get(k) or "") for k in ("purpose", "counterparty", "reference")
                )
            return bool(regex.search(text))

        return legacy
    if len(pattern) > 16000:
        raise ValueError("Filter too large")
    try:
        tree = json.loads(pattern[len(PREFIX) :])
    except (ValueError, RecursionError) as error:
        raise ValueError("Invalid classification filter") from error
    return _compile(tree, 0)


def _compile(node: Any, depth: int) -> Predicate:
    if depth > 8 or not isinstance(node, dict) or type(node.get("not", False)) is not bool:
        raise ValueError("Invalid filter or excessive nesting")
    op = node.get("op")
    if not isinstance(op, str):
        raise ValueError("Invalid operator")
    match: Predicate
    if op in ("and", "or"):
        children = node.get("children")
        if (
            not isinstance(children, list)
            or not children
            or node.keys() - {"op", "not", "children"}
        ):
            raise ValueError("A filter group must contain conditions")
        predicates = [_compile(child, depth + 1) for child in children]
        combine = all if op == "and" else any

        def group(row: Record) -> bool:
            return combine(predicate(row) for predicate in predicates)

        match = group

    else:
        field, value = node.get("field"), node.get("value")
        if (
            not isinstance(field, str)
            or field not in FIELDS
            or not isinstance(value, str)
            or not value.strip()
            or node.keys() - {"op", "not", "field", "value"}
        ):
            raise ValueError("Invalid filter field or empty value")
        match = _condition(field, op, value.strip())
    if node.get("not"):
        return lambda row: not match(row)
    return match


def _condition(field: str, op: str, value: str) -> Predicate:
    if field == "amount":
        try:
            amount = Decimal(value.replace(",", "."))
        except InvalidOperation as error:
            raise ValueError("Invalid filter amount") from error
        if not amount.is_finite() or amount.adjusted() > 18 or int(amount.as_tuple().exponent) < -2:
            raise ValueError("Invalid filter amount")
        minor = int(amount * 100)
        if op == "eq":
            return lambda row: row["amount_minor"] == minor
        if op == "lt":
            return lambda row: row["amount_minor"] < minor
        if op == "gt":
            return lambda row: row["amount_minor"] > minor
        raise ValueError("Invalid amount operator")
    needle = value.casefold()
    if op == "contains":
        return lambda row: needle in str(row.get(field) or "").casefold()
    if op == "eq":
        return lambda row: needle == str(row.get(field) or "").casefold()
    if op == "wildcard":
        # Only * and ? have special meaning. Brackets remain literal.
        glob = re.compile(translate(needle.replace("[", "[[]")))
        return lambda row: bool(row.get(field)) and bool(glob.fullmatch(str(row[field]).casefold()))
    raise ValueError("Invalid text operator")
