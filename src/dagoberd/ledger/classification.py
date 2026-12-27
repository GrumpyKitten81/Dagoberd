"""Ordered, inspectable classification pipeline."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import asdict
from decimal import Decimal
from typing import Any

from dagoberd.accounts import AccountScope
from dagoberd.config import PrivacyConfig
from dagoberd.llm import LLMClassificationInput, LLMProvider
from dagoberd.llm.openai_compatible import LLMProviderError
from dagoberd.llm.redaction import redact_text

from .classification_matches import StageResult, history_matcher, pattern_matcher
from .classifier_scope import allowed_categories, scope_condition, settings
from .models import from_minor_units
from .pipeline import PipelineConfig
from .repository import LedgerRepository
from .rule_filters import compile_pattern


class ClassificationService:
    def __init__(
        self,
        repository: LedgerRepository,
        llm: LLMProvider | None = None,
        privacy: PrivacyConfig | None = None,
        llm_model: str | None = None,
    ) -> None:
        self.repository = repository
        self.llm = llm
        self.privacy = privacy or PrivacyConfig()
        self.llm_model = llm_model
        self.pipeline = PipelineConfig(repository)

    def classify(self, transaction_id: str, profile_code: str) -> str | None:
        deterministic = self.classify_deterministic(transaction_id, profile_code)
        if deterministic or not self.stage_enabled(transaction_id, "llm") or self.llm is None:
            return deterministic
        item = self.build_llm_input(transaction_id, profile_code)
        if item is None:
            return None
        transaction = self._transaction(transaction_id)
        try:
            suggestion = self.llm.classify(item)
        except LLMProviderError as error:
            with self.repository.database.connect() as connection:
                self.repository._audit(
                    connection,
                    "classification_run",
                    transaction_id,
                    "llm_failed",
                    None,
                    {"error": type(error).__name__, "profile": profile_code},
                )
            raise
        if suggestion is None:
            return None
        return self.repository.classify(
            transaction_id,
            profile_code,
            suggestion.category,
            "llm",
            suggestion.confidence,
            suggestion.rationale,
            "suggested",
            transaction["version"],
            model_version=f"{suggestion.provider}/{suggestion.model}",
            prompt_hash=suggestion.prompt_hash,
            metadata={
                "prompt_version": suggestion.prompt_version,
                "taxonomy_version": suggestion.taxonomy_version,
                "redaction_mode": "standard-no-document-content",
                "duration_ms": suggestion.duration_ms,
            },
        )

    def classify_deterministic(self, transaction_id: str, profile_code: str) -> str | None:
        transaction = self._transaction(transaction_id)
        if not self.profile_available(transaction["account_id"], profile_code):
            return None
        for stage, finder in (
            ("rule", self.find_rule),
            ("history", self.find_history),
        ):
            if not self.stage_enabled_for_account(transaction["account_id"], stage):
                continue
            result = finder(transaction, profile_code)
            if result:
                return self.repository.classify(
                    transaction_id,
                    profile_code,
                    result.category_code,
                    result.stage,
                    result.confidence,
                    result.rationale,
                    expected_version=transaction["version"],
                    metadata={"source_id": result.source_id, **result.detail},
                )
        return None

    def find_rule(self, transaction: Mapping[str, Any], profile_code: str) -> StageResult | None:
        with self.repository.database.connect() as connection:
            matcher = pattern_matcher(connection, transaction["account_id"], profile_code)
            if transaction.get("merchant_id"):
                merchant = connection.execute(
                    "SELECT canonical_name FROM ledger_merchants WHERE id=?",
                    (transaction["merchant_id"],),
                ).fetchone()
                transaction = {**transaction, "merchant": merchant[0] if merchant else None}
            return matcher(transaction)

    def find_history(self, transaction: Mapping[str, Any], profile_code: str) -> StageResult | None:
        with self.repository.database.connect() as connection:
            matcher = history_matcher(
                connection, transaction["account_id"], profile_code, {transaction["id"]}
            )
            match = matcher(transaction)
            if match and match.category_code in allowed_categories(
                connection, transaction["account_id"], profile_code
            ):
                return match
            return None

    def explain(self, transaction_id: str, profile_code: str) -> list[dict[str, Any]]:
        transaction = self._transaction(transaction_id)
        if not self.profile_available(transaction["account_id"], profile_code):
            profiles = self.pipeline.account_profiles(transaction["account_id"])
            return [
                {
                    "stage": stage,
                    "status": "profile_inactive",
                    "active_profiles": [profile["code"] for profile in profiles],
                }
                for stage in ("rule", "history", "llm")
            ]
        stages = self.pipeline.stages(transaction["account_id"])
        result: list[dict[str, Any]] = []
        decided = False
        for stage, finder in (
            ("rule", self.find_rule),
            ("history", self.find_history),
        ):
            if not stages[stage]:
                result.append({"stage": stage, "status": "disabled"})
            elif decided:
                result.append({"stage": stage, "status": "not_reached"})
            else:
                match = finder(transaction, profile_code)
                if match:
                    result.append({"status": "match", **asdict(match)})
                    decided = True
                else:
                    result.append({"stage": stage, "status": "no_match"})
        if not stages["llm"]:
            result.append({"stage": "llm", "status": "disabled"})
        elif decided:
            result.append({"stage": "llm", "status": "not_reached"})
        else:
            result.append(
                {
                    "stage": "llm",
                    "status": "would_suggest" if self.llm else "unavailable",
                    "model": self.llm_model,
                }
            )
        return result

    def test_rule_pattern(
        self,
        pattern: str,
        *,
        profile_code: str,
        account_id: str | None = None,
        limit: int = 1000,
        hint: bool = False,
    ) -> dict[str, Any]:
        predicate = compile_pattern(pattern, hint=hint)
        query = """SELECT t.*, m.canonical_name AS merchant, c.code AS confirmed_category
                   FROM ledger_transactions t
                   LEFT JOIN ledger_merchants m ON m.id=t.merchant_id
                   LEFT JOIN ledger_classifications cl ON cl.rowid=(
                       SELECT x.rowid FROM ledger_classifications x
                       WHERE x.transaction_id=t.id AND x.status='applied'
                         AND x.profile_id=(SELECT id FROM ledger_profiles WHERE code=?)
                       ORDER BY x.created_at DESC,x.rowid DESC LIMIT 1)
                   LEFT JOIN ledger_categories c ON c.id=cl.category_id
                       AND cl.source IN ('manual','historical_transfer','llm')
                       AND t.booking_status='booked'
                   WHERE t.state='active'"""
        values: list[object] = [profile_code]
        if account_id:
            query += " AND t.account_id=?"
            values.append(account_id)
        query += " ORDER BY t.booking_date DESC, t.id DESC LIMIT ?"
        values.append(limit)
        with self.repository.database.connect() as connection:
            rows = [dict(row) for row in connection.execute(query, values)]
        fields = ("id", "booking_date", "purpose", "account_id")
        matches = [row for row in rows if predicate(row)]
        confirmed = [row["confirmed_category"] for row in matches if row["confirmed_category"]]
        return {
            "profile_code": profile_code,
            "examined": len(rows),
            "match_count": len(matches),
            "matches": [{k: row[k] for k in fields} for row in matches[:20]],
            "confirmed_count": len(confirmed),
            "learned_category": confirmed[0]
            if account_id and len(confirmed) >= 2 and len(set(confirmed)) == 1
            else None,
        }

    def build_llm_input(
        self, transaction_id: str, profile_code: str
    ) -> LLMClassificationInput | None:
        transaction = self._transaction(transaction_id)
        categories, taxonomy_version = self._taxonomy(profile_code)
        with self.repository.database.connect() as connection:
            allowed = allowed_categories(connection, transaction["account_id"], profile_code)
            categories = [code for code in categories if code in allowed]
        if not categories:
            return None
        context = self.context_for(
            profile_code, transaction["account_id"], transaction["booking_date"]
        )
        if context is None:
            return None
        return LLMClassificationInput(
            transaction_id=transaction_id,
            booking_date=transaction["booking_date"],
            amount=str(Decimal(from_minor_units(transaction["amount_minor"]))),
            currency=transaction["currency"],
            purpose=redact_text(transaction["purpose"], self.privacy) or "",
            counterparty=redact_text(transaction["counterparty"], self.privacy),
            reference=redact_text(transaction["reference"], self.privacy),
            profile=profile_code,
            allowed_categories=tuple(categories),
            hints=tuple(context),
            taxonomy_version=taxonomy_version,
        )

    def classify_open(
        self, profile_code: str, *, limit: int = 100, account_scope: AccountScope | None = None
    ) -> list[dict]:
        results = []
        for transaction in self.repository.list_transactions(
            limit=None, profile_code=profile_code, account_scope=account_scope
        ):
            if transaction.get("category_code"):
                continue
            with self.repository.database.connect() as connection:
                pending = connection.execute(
                    """SELECT 1 FROM ledger_classifications cl JOIN ledger_profiles p ON p.id=cl.profile_id
                    WHERE cl.transaction_id=? AND p.code=? AND cl.status='suggested' LIMIT 1""",
                    (transaction["id"], profile_code),
                ).fetchone()
            if pending:
                continue
            results.append(
                {
                    "transaction_id": transaction["id"],
                    "classification_id": self.classify(transaction["id"], profile_code),
                }
            )
            if len(results) >= limit:
                break
        return results

    def _transaction(self, transaction_id: str) -> dict:
        return self.repository.get_transaction(transaction_id)

    def stage_enabled(self, transaction_id: str, stage: str) -> bool:
        return self.stage_enabled_for_account(
            self._transaction(transaction_id)["account_id"], stage
        )

    def stage_enabled_for_account(self, account_id: str, stage: str) -> bool:
        return self.pipeline.stages(account_id)[stage]

    def profile_available(self, account_id: str, profile_code: str) -> bool:
        profiles = self.pipeline.account_profiles(account_id)
        return any(profile["code"] == profile_code for profile in profiles)

    def context_for(
        self, profile_code: str, account_id: str, booking_date: str
    ) -> list[str] | None:
        """Return the redacted model context, or None when this scope cannot use AI."""
        with self.repository.database.connect() as connection:
            connection.execute("BEGIN")
            account = connection.execute(
                "SELECT enabled FROM ledger_accounts WHERE id=?", (account_id,)
            ).fetchone()
            stages = PipelineConfig._stages(connection, account_id)
            profiles = PipelineConfig._account_profiles(connection, account_id)
            if (
                not account
                or not account[0]
                or not stages["llm"]
                or not any(p["code"] == profile_code for p in profiles)
                or not allowed_categories(connection, account_id, profile_code)
            ):
                return None
            instruction = settings(connection, account_id).instruction
            texts = [redact_text(instruction, self.privacy) or ""] if instruction else []
            if not stages["hint"]:
                return texts
            return texts + [
                redact_text(row["text"], self.privacy) or ""
                for row in connection.execute(
                    f"""SELECT h.text FROM ledger_hints h LEFT JOIN ledger_profiles p ON p.id=h.profile_id
                   WHERE (h.profile_id IS NULL OR p.code=?) AND h.active=1 AND {scope_condition("h")}
                   AND h.pattern IS NULL AND h.category_id IS NULL
                   AND (h.valid_from IS NULL OR h.valid_from<=?)
                   AND (h.valid_to IS NULL OR h.valid_to>=?)
                   ORDER BY h.profile_id IS NOT NULL,h.account_id IS NOT NULL,h.priority, h.created_at, h.id""",
                    (profile_code, account_id, booking_date, booking_date),
                )
            ]

    def _taxonomy(self, profile_code: str) -> tuple[list[str], str]:
        with self.repository.database.connect() as connection:
            categories = [
                row["code"]
                for row in connection.execute(
                    """SELECT c.code FROM ledger_categories c JOIN ledger_profile_categories pc ON pc.category_id=c.id
                   JOIN ledger_profiles p ON p.id=pc.profile_id WHERE p.code=? ORDER BY c.code""",
                    (profile_code,),
                )
            ]
        return categories, hashlib.sha256("\n".join(categories).encode()).hexdigest()[:16]
