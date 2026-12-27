from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from dagoberd.config import ImportProfileConfig
from dagoberd.ledger.classification import ClassificationService
from dagoberd.ledger.classification_matches import history_matcher
from dagoberd.ledger.classifier_scope import Settings
from dagoberd.ledger.database import LedgerDatabase
from dagoberd.ledger.models import ImportCategoryAnnotation, NormalizedTransaction
from dagoberd.ledger.organization import OrganizationService
from dagoberd.ledger.pipeline import PipelineConfig
from dagoberd.ledger.repository import LedgerRepository, VersionConflictError
from dagoberd.ledger.rule_filters import PREFIX, compile_pattern
from dagoberd.profiles import install_builtin_profiles
from dagoberd.services.classifier_simulation import Approval, Choice, Simulation, Spec
from dagoberd.services.classifier_workbench import Change, configure, overview
from dagoberd.services.import_service import ImportService


@pytest.fixture
def ledger(tmp_path: Path) -> LedgerRepository:
    repo = LedgerRepository(LedgerDatabase(tmp_path / "ledger.db"))
    install_builtin_profiles(repo)
    return repo


def booking(
    repo: LedgerRepository,
    key: str,
    purpose: str,
    *,
    account: str = "A",
    category: str | None = None,
    amount: str = "-15.25",
    party: str | None = None,
) -> dict:
    service = OrganizationService(repo)
    identifier = service.create_manual_account(
        account, account_kind="cash", idempotency_key=f"account-{account}"
    )["id"]
    return service.create_manual_transaction(
        identifier,
        booking_date=date(2026, 1, 1),
        amount=Decimal(amount),
        purpose=purpose,
        idempotency_key=f"booking-{key}",
        counterparty=party,
        category_profile="household" if category else None,
        category_code=category,
    )


def grouped_pattern() -> str:
    return PREFIX + json.dumps(
        {
            "op": "and",
            "children": [
                {
                    "op": "or",
                    "children": [
                        {"field": "purpose", "op": "wildcard", "value": "*Cafe ?2*"},
                        {"field": "counterparty", "op": "contains", "value": "market"},
                    ],
                },
                {"field": "amount", "op": "lt", "value": "0,00"},
                {
                    "op": "or",
                    "not": True,
                    "children": [
                        {"field": "purpose", "op": "contains", "value": "cancel"},
                        {"field": "currency", "op": "eq", "value": "GBP"},
                    ],
                },
            ],
        }
    )


def test_grouped_rules_are_shared_by_import_explanation_and_test(
    ledger: LedgerRepository, tmp_path: Path
) -> None:
    provider = ledger.ensure_provider("file", "Test")
    account, _ = ledger.ensure_account(provider, "TEST", "Test account", "EUR")
    ledger.add_rule("household", "Dining", grouped_pattern(), "expense.food", account_id=account)
    service = ImportService(
        ledger, profiles={"table": ImportProfileConfig(source="tabular", delimiter=";")}
    )
    path = tmp_path / "export.csv"
    header = "Datum;Betrag;Verwendungszweck;external_id\n"
    old = "2026-01-01;-10;CAFE 12;one\n"
    path.write_text(header + old)
    disabled = service.preview("tabular", path, account, "table", auto_classify=False)
    assert not disabled.auto_classify
    assert service.execute(disabled.preview_id).automatically_classified == 0
    path.write_text(
        header + old + "2026-01-02;-10;Cafe 32;two\n2026-01-03;-10;cancel Cafe 42;three\n"
    )
    preview = service.preview("tabular", path, account, "table")
    assert preview.auto_classify
    assert ledger.list_classifications() == []
    result = service.execute(preview.preview_id)
    assert (result.imported, result.skipped, result.automatically_classified) == (2, 1, 1)
    (applied,) = ledger.list_classifications()
    assert applied["purpose"] == "Cafe 32"
    assert applied["source"] == "rule"
    engine = ClassificationService(ledger)
    assert engine.explain(applied["transaction_id"], "household")[0]["status"] == "match"
    assert engine.test_rule_pattern(grouped_pattern(), profile_code="household")["match_count"] == 2
    assert not service.execute(
        service.preview("tabular", path, account, "table").preview_id
    ).automatically_classified


def test_manual_priority_idempotence_and_scope(ledger: LedgerRepository) -> None:
    ledger.add_rule("household", "Dining", grouped_pattern(), "expense.food")
    row = booking(ledger, "one", "Purchase", party="SUPERmarket")
    assert row["version"] == 2
    assert not booking(ledger, "one", "Purchase", party="SUPERmarket")["created"]
    booking(ledger, "two", "Cafe 12", category="expense.other")
    booking(ledger, "three", "Cafe 12", amount="2")
    config = PipelineConfig(ledger)
    config.set_stage(row["account_id"], "rule", False)
    booking(ledger, "four", "Cafe 72")
    config.set_stage(row["account_id"], "rule", True)
    config.set_account_profiles(row["account_id"], ["rental"])
    booking(ledger, "five", "Cafe 82")
    config.set_account_profiles(row["account_id"], ["household"])
    OrganizationService(ledger).set_account_field_options(
        row["account_id"], "category", ["household:expense.other"]
    )
    booking(ledger, "six", "Cafe 92")
    assert sorted(x["source"] for x in ledger.list_classifications()) == ["manual", "rule"]


def test_history_requires_consensus_and_does_not_train_itself(ledger: LedgerRepository) -> None:
    first = booking(ledger, "one", "North Bakery 123", category="expense.food")
    booking(ledger, "repeat", "North Bakery 123")
    booking(ledger, "single", "North Bakery 124")
    booking(ledger, "two", "North Bakery 125", category="expense.food")
    booking(ledger, "variable", "North Bakery 126")
    booking(ledger, "different-account", "North Bakery 123", account="B")
    booking(ledger, "opposite", "North Bakery 123", amount="1")
    engine = ClassificationService(ledger)

    def learn() -> str | None:
        return engine.test_rule_pattern(
            "Bakery", profile_code="household", account_id=first["account_id"]
        )["learned_category"]

    assert learn() == "expense.food"
    booking(ledger, "conflict", "North Bakery 127", category="expense.other")
    assert learn() is None
    booking(ledger, "ambiguous", "North Bakery 128")
    booking(ledger, "bad-repeat", "North Bakery 123", category="expense.other")
    booking(ledger, "ambiguous-exact", "North Bakery 123")
    assert sorted(
        r["purpose"] for r in ledger.list_classifications() if r["source"] == "history"
    ) == ["North Bakery 123", "North Bakery 126"]


def test_history_can_match_without_purpose_overlap(ledger: LedgerRepository) -> None:
    for key in ["bread", "cake"]:
        booking(ledger, key, key, party="Test Bakery", category="expense.food")
    booking(ledger, "third", "Purchase", party="Test Bakery")
    assert any(
        r["source"] == "history" and r["purpose"] == "Purchase"
        for r in ledger.list_classifications()
    )


@pytest.mark.parametrize(
    "node",
    [
        {},
        {"op": "and", "children": []},
        {"field": "missing", "op": "eq", "value": "x"},
        {"field": "amount", "op": "lt", "value": "NaN"},
        {"op": "or", "not": "false", "children": []},
    ],
)
def test_bad_filters_fail_closed(node: dict) -> None:
    with pytest.raises(ValueError):
        compile_pattern(PREFIX + json.dumps(node))


def test_import_annotation_wins_over_automation(ledger: LedgerRepository) -> None:
    ledger.add_rule("household", "Dining", "Cafe", "expense.food")
    transaction = NormalizedTransaction(
        external_id="sample",
        account_external_id="external",
        booking_date=date(2026, 1, 1),
        amount=Decimal("-1"),
        currency="EUR",
        purpose="Cafe",
    )
    result = ledger.import_transactions(
        "file",
        "Example",
        [transaction],
        category_annotations=[
            ImportCategoryAnnotation("sample", "external", "household", "expense.other", "Other")
        ],
    )
    assert result.automatically_classified == 0
    (classification,) = ledger.list_classifications()
    assert classification["category_code"] == "expense.other"


def test_primary_profile_display_and_disabled_history(ledger: LedgerRepository) -> None:
    seed = booking(ledger, "seed", "Example", category="expense.children")
    pipeline = PipelineConfig(ledger)
    pipeline.set_stage(seed["account_id"], "history", False)
    pipeline.set_account_profiles(seed["account_id"], ["household", "rental"])
    booking(ledger, "unclassified", "Example")
    assert len(ledger.list_classifications()) == 1
    ledger.add_rule("rental", "Specific", "Grouped", "expense.property")
    ledger.add_rule("household", "Specific", "Grouped", "expense.food")
    row = booking(ledger, "grouped", "Grouped")
    assert row["version"] == 3
    assert (
        OrganizationService(ledger).transaction_search_record(row["id"])["category_code"]
        == "expense.food"
    )


def test_dynamic_scope_conflict_and_stale_preview(ledger: LedgerRepository) -> None:
    first = booking(ledger, "a", "Coffee")
    second = booking(ledger, "b", "Coffee", account="B")
    a, b = first["account_id"], second["account_id"]
    group = ledger.create_account_group("Test", [a])
    rule = ledger.add_rule("household", "Shop", "Coffee", "expense.food", scope={"group": group})
    hint = ledger.add_hint(
        "household",
        "Fallback",
        pattern="Coffee",
        category_code="expense.other",
        scope={"accounts": [a, b]},
    )
    service = Simulation(ledger, {})
    spec = Spec(accounts=[a, b], profiles=["household"])
    with ledger.database.connect() as db:
        result = service.simulate(db, spec)
        assert not db.total_changes
        assert result["summary"] == {"conflict": 1, "new": 1}
        assert result["counts"] == {rule: 1, hint: 2}
        spec.classifiers = [hint]
        subset = service.simulate(db, spec)
        row = subset["rows"][0]
        assert row["normal"] == "expense.food" and row["category"] == "expense.other"
        assert not row["default"]
    approval = Approval(
        spec=spec,
        fingerprint=subset["fingerprint"],
        choices=[
            Choice(transaction=t["id"], profile="household", category="expense.other")
            for t in (first, second)
        ],
    )
    with pytest.raises(ValueError, match="Explicit"):
        service.prepare(approval)
    approval.choices[0].explicit = True
    preview = service.prepare(approval)
    ledger.update_account_group_members(group, [b], expected_version=1)
    with pytest.raises(VersionConflictError):
        service.run(preview["id"], preview["fingerprint"])
    assert not ledger.list_classifications()
    assert rule not in {r["id"] for r in ledger.list_rules(account_id=a)}
    assert rule in {r["id"] for r in ledger.list_rules(account_id=b)}


def test_atomic_multi_profile_selection(ledger: LedgerRepository) -> None:
    item = booking(ledger, "a", "Coffee")
    account = item["account_id"]
    ledger.add_rule("household", "Shop", "Coffee", "expense.food")
    PipelineConfig(ledger).set_account_profiles(account, ["household", "rental"])
    ledger.add_rule("rental", "Property", "Coffee", "expense.property")
    service = Simulation(ledger, {})
    spec = Spec(accounts=[account], profiles=["household", "rental"])
    with ledger.database.connect() as db:
        result = service.simulate(db, spec)
    approval = Approval(
        spec=spec,
        fingerprint=result["fingerprint"],
        choices=[
            Choice(transaction=item["id"], profile=r["profile"], category=r["category"])
            for r in result["rows"]
        ],
    )
    preview = service.prepare(approval)
    assert not ledger.list_classifications()
    assert service.run(preview["id"], preview["fingerprint"])["applied"] == 2
    with pytest.raises(VersionConflictError):
        service.run(preview["id"], preview["fingerprint"])
    with ledger.database.connect() as db:
        assert not service.simulate(db, spec)["rows"]
        spec.include_existing = True
        result = service.simulate(db, spec)
        assert result["summary"] == {"unchanged": 2}
        assert all(not r["default"] for r in result["rows"])


def test_simulation_full_dataset_and_provenance(ledger: LedgerRepository) -> None:
    transactions = [
        NormalizedTransaction(
            str(i),
            date(2026, 1, 1),
            Decimal("-1"),
            "EUR",
            "Shop",
            "sample",
            raw={"Label": "Coffee"},
        )
        for i in range(10000)
    ]
    ledger.import_transactions(
        "file", "Example", transactions, auto_classify=False, import_profile="test"
    )
    account = ledger.list_accounts()[0]["id"]
    imports = {
        "test": ImportProfileConfig.model_validate(
            {
                "annotations": {
                    "category_profile": "household",
                    "category_column": "Label",
                    "category_aliases": {"Coffee": "expense.food"},
                }
            }
        )
    }
    service = Simulation(ledger, imports)
    spec = Spec(accounts=[account], profiles=["household"])
    with ledger.database.connect() as db:
        result = service.simulate(db, spec)
        assert result["summary"] == {"new": 10000}
        assert result["counts"] == {"import:test": 10000}
        assert db.total_changes == 0
        token = overview(db, imports)["accounts"][0]["token"]
    change = Change(versions={account: token}, settings=Settings(import_enabled=False))
    configure(ledger, imports, change)
    with pytest.raises(VersionConflictError):
        configure(ledger, imports, change)
    with ledger.database.connect() as db:
        assert service.simulate(db, spec)["summary"] == {"open": 10000}


def test_workspace_mapping_override_invalidates_import_preview(
    ledger: LedgerRepository, tmp_path: Path
) -> None:
    provider = ledger.ensure_provider("file", "Example")
    account, _ = ledger.ensure_account(provider, "Example", "Example", "EUR")
    imports = {"table": ImportProfileConfig(source="tabular", delimiter=";")}
    service = ImportService(ledger, profiles=imports)
    path = tmp_path / "test.csv"
    path.write_text(
        "Datum;Betrag;Verwendungszweck;external_id;Label\n2026-01-01;-10;Coffee;one;Cafe\n"
    )
    preview = service.preview("tabular", path, account, "table")
    with ledger.database.connect() as db:
        token = overview(db, imports)["accounts"][0]["token"]
    configure(
        ledger,
        imports,
        Change.model_validate(
            {
                "versions": {account: token},
                "settings": {
                    "imports": {
                        "table": {
                            "category_column": "Label",
                            "category_profile": "household",
                            "category_aliases": {"Cafe": "expense.food"},
                        }
                    }
                },
            }
        ),
    )
    with pytest.raises(ValueError, match="mappings changed"):
        service.execute(preview.preview_id)
    assert not ledger.list_transactions()
    service.execute(service.preview("tabular", path, account, "table").preview_id)
    assert ledger.list_classifications()[0]["category_code"] == "expense.food"


def test_history_subset_compares_specificity_and_excludes_self(ledger: LedgerRepository) -> None:
    first = booking(ledger, "a", "Coffee order 101", category="expense.food", party="Cafe")
    booking(ledger, "b", "Coffee order 101", category="expense.food", party="Cafe")
    target = booking(ledger, "c", "Coffee order 101", category="expense.food", party="Cafe")
    account = first["account_id"]
    patterns = []
    with ledger.database.connect() as db:
        history_matcher(db, account, "household", set(), patterns)
        pattern = next(p for p in patterns if p["kind"] == "template")
        spec = Spec(
            accounts=[account],
            profiles=["household"],
            stages=["history"],
            classifiers=[pattern["id"]],
            include_existing=True,
        )
        result = Simulation(ledger, {}).simulate(db, spec)
        row = next(r for r in result["rows"] if r["id"] == target["id"])
        assert row["matches"][row["normal_index"]]["detail"]["match"] == "exact"
        detail = row["matches"][row["winner"]]["detail"]
        assert detail["match"] == "template" and detail["examples"] == 2


def test_builtin_edits_survive_reopening(ledger: LedgerRepository) -> None:
    rule = next(r for r in ledger.list_rules() if r["name"] == "Software")
    ledger.update_rule(rule["id"], expected_version=rule["version"], name="Custom")
    install_builtin_profiles(ledger)
    assert "Software" not in {r["name"] for r in ledger.list_rules()}


def test_context_is_dated_scoped_and_never_a_rule(ledger: LedgerRepository) -> None:
    tx = booking(ledger, "lease", "Unit B")
    account = tx["account_id"]
    other = booking(ledger, "other", "Unit B", account="B")
    service = ClassificationService(ledger)
    key = ledger.add_hint(
        None, "Unit B", account_id=account, valid_from="2026-01-01", valid_to="2026-01-01"
    )
    ledger.add_hint("household", "Old", valid_to="2025-12-31")
    ledger.add_hint("household", "Later", valid_from="2026-01-02")
    ledger.add_hint("household", "Off", active=False)
    ledger.add_hint("rental", "Different profile")
    assert service.classify_deterministic(tx["id"], "household") is None
    ledger.add_hint("household", "Legacy pattern", pattern="Unit B", category_code="expense.food")
    assert service.build_llm_input(tx["id"], "household").hints == ("Unit B",)
    assert service.build_llm_input(other["id"], "household").hints == ()
    assert service.context_for("household", account, "2026-01-02") == ["Later"]
    with pytest.raises(ValueError):
        ledger.update_hint(key, expected_version=1, valid_from="2026-02-01")
    ledger.update_hint(key, expected_version=1, valid_to=None)
    assert "Unit B" in service.context_for("household", account, "2026-02-01")
    PipelineConfig(ledger).set_stage(account, "hint", False)
    assert service.build_llm_input(tx["id"], "household").hints == ()
    assert service.find_rule(tx, "household").stage == "rule"
    PipelineConfig(ledger).set_account_profiles(account, ["rental"])
    assert service.build_llm_input(tx["id"], "household") is None


def test_three_context_scopes_and_explicit_profiles(ledger: LedgerRepository) -> None:
    a = booking(ledger, "first", "Coffee")["account_id"]
    b = booking(ledger, "second", "Tea", account="B")["account_id"]
    pipeline = PipelineConfig(ledger)
    assert [r["code"] for r in pipeline.account_profiles(a)] == ["household"]
    pipeline.set_account_profiles(a, ["household", "rental"])
    ledger.add_hint(None, "General")
    key = ledger.add_hint(None, "Account", account_id=a, title="Local")
    ledger.add_hint("rental", "Profile")
    with pytest.raises(ValueError):
        ledger.add_hint("rental", "Combined", account_id=a)
    with pytest.raises(ValueError):
        ledger.add_hint(None, "Multi", scope={"accounts": [a, b]})
    with pytest.raises(ValueError):
        ledger.update_hint(key, expected_version=1, account_id=None)
    service = ClassificationService(ledger)
    assert service.context_for("household", a, "2026-01-01") == ["General", "Account"]
    assert service.context_for("household", b, "2026-01-01") == ["General"]
    assert service.context_for("rental", a, "2026-01-01") == ["General", "Account", "Profile"]
    assert service.context_for("rental", b, "2026-01-01") is None
    pipeline.set_account_profiles(a, [])
    ledger.add_rule("household", "No automatic effect", "Fruit", "expense.food")
    booking(ledger, "last", "Fruit")
    assert ledger.list_classifications() == []
    assert service.context_for("household", a, "2026-01-01") is None
    with ledger.database.connect() as db:
        assert not Simulation(ledger, {}).simulate(db, Spec(accounts=[a]))["rows"]


def test_context_migration_keeps_restrictions_and_freezes_profiles(
    ledger: LedgerRepository,
) -> None:
    a = booking(ledger, "a", "Coffee")["account_id"]
    b = booking(ledger, "b", "Tea", account="B")["account_id"]
    key = ledger.add_hint("household", "Restricted")
    with ledger.database.connect() as db:
        db.execute("DELETE FROM schema_migrations WHERE version=24")
        db.execute("DROP TRIGGER ledger_default_account_profile")
        db.execute("ALTER TABLE ledger_hints DROP COLUMN title")
        db.execute("UPDATE ledger_hints SET account_id=? WHERE id=?", (a, key))
        db.execute("DELETE FROM ledger_account_profiles WHERE account_id=?", (a,))
        codes = [r[0] for r in db.execute("SELECT code FROM ledger_profiles ORDER BY code")]
    ledger.database.initialize()
    ledger.ensure_profile("later", "Later")
    pipeline = PipelineConfig(ledger)
    assert [r["code"] for r in pipeline.account_profiles(a)] == codes
    assert [r["code"] for r in pipeline.account_profiles(b)] == ["household"]
    service = ClassificationService(ledger)
    assert service.context_for("household", a, "2026-01-01") == ["Restricted"]
    assert service.context_for("rental", a, "2026-01-01") == []
    assert service.context_for("household", b, "2026-01-01") == []
