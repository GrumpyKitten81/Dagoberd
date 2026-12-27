"""Shared matchers for interactive diagnostics and atomic ingestion."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .classifier_scope import allowed_categories, scope_condition, settings
from .rule_filters import Record, compile_pattern


@dataclass(frozen=True, slots=True)
class StageResult:
    stage: str
    category_code: str
    confidence: float
    rationale: str
    source_id: str
    detail: dict[str, Any]


Matcher = Callable[[Record], StageResult | None]


def pattern_matches(
    connection: sqlite3.Connection, account: str, profile: str
) -> Callable[[Record], Iterable[StageResult]]:
    # Keep old pattern IDs and regex semantics while ranking them as static rules.
    patterns = [
        (r, compile_pattern(r["pattern"], hint=bool(r["legacy"])))
        for r in connection.execute(
            f"""WITH definitions AS (
                 SELECT id,name,pattern,priority,created_at,profile_id,category_id,account_id,scope_json,0 legacy
                 FROM ledger_rules WHERE active=1
                 UNION ALL
                 SELECT id,text,pattern,priority,created_at,profile_id,category_id,account_id,scope_json,1
                 FROM ledger_hints WHERE active=1 AND pattern IS NOT NULL AND category_id IS NOT NULL)
               SELECT r.*, c.code AS category_code FROM definitions r
               JOIN ledger_profiles p ON p.id=r.profile_id JOIN ledger_categories c ON c.id=r.category_id
               WHERE p.code=? AND {scope_condition("r")}
               ORDER BY r.priority,r.legacy,r.created_at,r.id""",
            (profile, account),
        )
    ]

    def match(transaction: Record) -> Iterable[StageResult]:
        for rule, predicate in patterns:
            if predicate(transaction):
                yield StageResult(
                    "rule",
                    rule["category_code"],
                    1.0,
                    f"Regel: {rule['name']}",
                    rule["id"],
                    {"pattern": rule["pattern"], "priority": rule["priority"]},
                )

    return match


def pattern_matcher(connection: sqlite3.Connection, account: str, profile: str) -> Matcher:
    matches = pattern_matches(connection, account, profile)
    allowed = allowed_categories(connection, account, profile)
    return lambda row: next((hit for hit in matches(row) if hit.category_code in allowed), None)


def _keys(row: Record) -> Iterable[tuple[str, bool, str, str]]:
    def normal(field: str) -> str:
        return re.sub(r"\W+", "", str(row.get(field) or "")).casefold()

    direction = row["amount_minor"] > 0
    currency = row["currency"]
    party, purpose = normal("counterparty"), normal("purpose")
    exact = f"{party}|{purpose}" if purpose else normal("reference")
    if exact:
        yield currency, direction, "exact", exact
    # Require substantial stable text around variable dates and invoice numbers.
    template = re.sub(r"\d+", "#", purpose)
    if "#" in template and len(template.replace("#", "")) >= 6:
        yield currency, direction, "template", f"{party}|{template}"
    if row.get("merchant_id"):
        yield currency, direction, "merchant", row["merchant_id"]
    if party:
        yield currency, direction, "counterparty", party


def history_matcher(
    connection: sqlite3.Connection,
    account: str,
    profile: str,
    exclude: set[str],
    catalogue: list[dict] | None = None,
    only: set[str] | None = None,
    explain: bool = False,
) -> Matcher:
    # Latest applied decision per booking. Never learn recursively from automatic history.
    rows = connection.execute(
        """SELECT t.id, t.purpose, t.counterparty, t.reference, t.merchant_id, t.currency,
                  t.amount_minor, (SELECT canonical_name FROM ledger_merchants WHERE id=t.merchant_id) AS merchant, cl.id AS source_id, c.code, cl.metadata_json
           FROM ledger_transactions t JOIN ledger_classifications cl ON cl.transaction_id=t.id
           JOIN ledger_categories c ON c.id=cl.category_id JOIN ledger_profiles p ON p.id=cl.profile_id
           WHERE t.account_id=? AND p.code=? AND t.booking_status='booked' AND t.state='active'
             AND cl.source IN ('manual','historical_transfer','llm')
             AND cl.rowid=(SELECT x.rowid FROM ledger_classifications x
                           WHERE x.transaction_id=t.id AND x.profile_id=p.id AND x.status='applied'
                           ORDER BY x.created_at DESC,x.rowid DESC LIMIT 1)
           ORDER BY cl.created_at DESC,cl.rowid DESC""",
        (account, profile),
    )
    index: dict[tuple[str, bool, str, str], list[dict[str, Any]]] = defaultdict(list)
    by_id = {}
    for result in rows:
        if result["id"] in exclude:
            continue
        row = dict(result)
        by_id[row["id"]] = row
        for key in _keys(row):
            index[key].append(row)

    config = settings(connection, account)
    buckets = {}
    for key, examples in index.items():
        identifier = hashlib.sha256(json.dumps([account, profile, *key]).encode()).hexdigest()
        counts = Counter(item["code"] for item in examples)
        excluded = identifier in config.excluded
        enabled = getattr(config, key[2]) and not excluded
        minimum = 1 if key[2] == "exact" else config.minimum
        if catalogue is not None and (len(examples) >= minimum or excluded):
            catalogue.append(
                {
                    "id": identifier,
                    "kind": key[2],
                    "count": len(examples),
                    "categories": dict(counts),
                    "excluded": excluded,
                    "enabled": enabled,
                    "value": key[3] if key[2] != "merchant" else examples[0]["merchant"],
                    "currency": key[0],
                    "positive": key[1],
                    "counterparty": examples[0]["counterparty"],
                    "examples": [item["purpose"] for item in examples[:5]],
                }
            )
        if enabled and (only is None or identifier in only):
            buckets[key] = (identifier, counts, examples, minimum)

    def match(transaction: Record) -> StageResult | None:
        for key in _keys(transaction):
            if key not in buckets:
                continue
            identifier, counts, examples, minimum = buckets[key]
            # Leave the simulated transaction out of its own training examples.
            own = by_id.get(transaction["id"])
            self_match = own is not None and key in _keys(own)
            size = len(examples) - int(self_match)
            if size < minimum:
                continue
            distinct = len(counts) - int(
                self_match and own is not None and counts[own["code"]] == 1
            )
            if distinct != 1:
                return None
            first = examples[int(examples[0]["id"] == transaction["id"])]
            detail: dict[str, Any] = {"match": key[2], "examples": size, "pattern_id": identifier}
            if explain:
                detail["samples"] = [
                    r["purpose"] for r in examples[:4] if r["id"] != transaction["id"]
                ][:3]
            if key[2] == "exact":
                person = json.loads(first["metadata_json"] or "{}").get("person_id")
                if person:
                    detail["person_id"] = person
            return StageResult(
                "history",
                first["code"],
                0.95 if key[2] == "exact" else 0.85,
                f"Consistent account history ({key[2]}, {size})",
                first["source_id"],
                detail,
            )
        return None

    return match
