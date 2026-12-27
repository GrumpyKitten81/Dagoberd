"""Classify only newly inserted bookings, inside their existing write transaction."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from .classification_matches import StageResult, history_matcher, pattern_matches
from .classifier_scope import allowed_categories
from .pipeline import PipelineConfig

if TYPE_CHECKING:
    from .repository import LedgerRepository


class Pipeline:
    def __init__(
        self,
        connection: sqlite3.Connection,
        account: str,
        profile: str,
        excluded: set[str],
        *,
        explain: bool = False,
    ):
        self.stages = PipelineConfig._stages(connection, account)
        self.targets = allowed_categories(connection, account, profile)
        self.rules = pattern_matches(connection, account, profile, "rule")
        self.history = (
            history_matcher(connection, account, profile, excluded, explain=explain)
            if self.stages["history"]
            else None
        )
        self.hints = pattern_matches(connection, account, profile, "hint")

    def hits(self, entry: dict) -> Iterator[StageResult]:
        if self.stages["rule"]:
            yield from self.rules(entry)
        if self.history and (hit := self.history(entry)):
            yield hit
        if self.stages["hint"]:
            yield from self.hints(entry)


def classify_new(
    repository: LedgerRepository, connection: sqlite3.Connection, transaction_ids: list[str]
) -> int:
    if not transaction_ids:
        return 0
    by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    # A category supplied by the user or import takes precedence. Do not feed
    # other rows in this batch back into the historical evidence.
    for identifier in transaction_ids:
        row = connection.execute(
            """SELECT t.*, m.canonical_name AS merchant FROM ledger_transactions t
               LEFT JOIN ledger_merchants m ON m.id=t.merchant_id
               WHERE t.id=? AND t.state='active' AND t.booking_status IN ('booked','pending')
                 AND NOT EXISTS (SELECT 1 FROM ledger_classifications WHERE transaction_id=t.id)""",
            (identifier,),
        ).fetchone()
        if row:
            by_account[row["account_id"]].append(dict(row))
    excluded = set(transaction_ids)
    count = 0
    for account, entries in by_account.items():
        profiles = PipelineConfig._account_profiles(connection, account)
        codes = [p["code"] for p in profiles] or [
            p["code"] for p in connection.execute("SELECT code FROM ledger_profiles ORDER BY code")
        ]
        # Write the primary profile last so the booking grid displays it first.
        for profile in reversed(codes):
            pipeline = Pipeline(connection, account, profile, excluded)
            for entry in entries:
                result = next(
                    (hit for hit in pipeline.hits(entry) if hit.category_code in pipeline.targets),
                    None,
                )
                if result is None:
                    continue
                code = result.category_code
                profile_id, category_id = pipeline.targets[code]
                repository._record_classification(
                    connection,
                    entry["id"],
                    profile_id,
                    category_id,
                    code,
                    result.stage,
                    result.confidence,
                    result.rationale,
                    "applied",
                    entry["version"],
                    metadata={"source_id": result.source_id, "automatic": True, **result.detail},
                )
                entry["version"] += 1
                count += 1
    return count
