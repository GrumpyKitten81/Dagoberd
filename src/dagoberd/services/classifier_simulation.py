"""Read-only comparison and version-bound application of selected decisions."""

import json
import sqlite3
from collections import Counter
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from dagoberd.config import ImportProfileConfig
from dagoberd.ledger.automatic_classification import Pipeline
from dagoberd.ledger.classification_matches import StageResult, history_matcher
from dagoberd.ledger.classifier_scope import Settings, allowed_categories
from dagoberd.ledger.models import NormalizedTransaction
from dagoberd.ledger.repository import LedgerRepository, VersionConflictError
from dagoberd.services.classifier_workbench import catalogue, digest, overview
from dagoberd.services.import_annotations import ImportAnnotationService
from dagoberd.services.import_service import effective_mapping


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: list[str] = Field(min_length=1)
    profiles: list[str] = Field(default_factory=list)
    stages: list[Literal["import", "rule", "history", "hint", "llm"]] = Field(
        default=["import", "rule", "history", "hint", "llm"], min_length=1
    )
    classifiers: list[str] = Field(default_factory=list)
    import_profile: str | None = None
    start: date | None = None
    end: date | None = None
    include_existing: bool = False


class Choice(BaseModel):
    transaction: str
    profile: str
    category: str
    explicit: bool = False


class Approval(BaseModel):
    spec: Spec
    fingerprint: str
    choices: list[Choice] = Field(min_length=1, max_length=500)


def _rows(db: sqlite3.Connection, spec: Spec, account: str, profile: str) -> sqlite3.Cursor:
    return db.execute(
        """SELECT t.*,m.canonical_name merchant,s.raw_payload_json,s.import_profile,
        c.code current,cl.status previous_status,cl.source previous_source
        FROM ledger_transactions t JOIN ledger_source_transactions s ON s.id=t.source_transaction_id
        LEFT JOIN ledger_merchants m ON m.id=t.merchant_id
        LEFT JOIN ledger_classifications cl ON cl.rowid=(
          SELECT x.rowid FROM ledger_classifications x JOIN ledger_profiles p ON p.id=x.profile_id
          WHERE x.transaction_id=t.id AND p.code=? AND x.status IN ('applied','suggested')
          ORDER BY (x.status='applied') DESC,x.created_at DESC,x.rowid DESC LIMIT 1)
        LEFT JOIN ledger_categories c ON c.id=cl.category_id
        WHERE t.account_id=? AND t.state='active' AND t.booking_status IN ('booked','pending')
        AND t.booking_date BETWEEN ? AND ? AND (? OR cl.id IS NULL)
        ORDER BY t.booking_date DESC,t.id""",
        (
            profile,
            account,
            str(spec.start or date.min),
            str(spec.end or date.max),
            spec.include_existing,
        ),
    )


def _decision(
    entry: dict,
    profile: str,
    pipeline: Pipeline,
    hits: list[StageResult],
    spec: Spec,
    origin: str | None,
    counts: Counter,
    additional: StageResult | None = None,
) -> dict:
    candidates = [h for h in hits if h.category_code in pipeline.targets]
    normal = candidates[0] if candidates else None
    if additional and additional not in hits:
        hits.append(additional)
        if additional.category_code in pipeline.targets:
            candidates.append(additional)
    selected = [
        h
        for h in candidates
        if h.stage in spec.stages
        and (not spec.classifiers or h.detail.get("pattern_id", h.source_id) in spec.classifiers)
    ]
    for hit in selected:
        counts[hit.detail.get("pattern_id", hit.source_id)] += 1
    winner = selected[0] if selected else None
    category = winner.category_code if winner else None
    conflict = len({h.category_code for h in selected}) > 1
    status = "open"
    if winner:
        status = (
            "conflict"
            if conflict
            else "unchanged"
            if category == entry["current"]
            else "changed"
            if entry["previous_status"]
            else "new"
        )
    return {
        **{
            k: entry[k]
            for k in (
                "id",
                "account_id",
                "version",
                "booking_date",
                "amount_minor",
                "currency",
                "purpose",
                "counterparty",
                "current",
                "previous_source",
                "previous_status",
            )
        },
        "profile": profile,
        "origin": origin,
        "status": status,
        "category": category,
        "normal": normal.category_code if normal else None,
        "normal_index": hits.index(normal) if normal else None,
        "default": status == "new" and winner == normal,
        "winner": hits.index(winner) if winner else None,
        "matches": [
            {
                **asdict(h),
                "blocked": h.category_code not in pipeline.targets,
                "selected": h in selected,
            }
            for h in hits
        ],
        "llm": bool(
            pipeline.stages["llm"] and "llm" in spec.stages and not winner and not spec.classifiers
        ),
    }


class Simulation:
    def __init__(self, repo: LedgerRepository, imports: dict[str, ImportProfileConfig]):
        self.repo = repo
        self.imports = imports
        self.annotations = ImportAnnotationService(repo)

    def simulate(self, db: sqlite3.Connection, spec: Spec) -> dict:
        matrix = overview(db, self.imports)
        accounts = {a["id"]: a for a in matrix["accounts"] if a["enabled"]}
        if len(set(spec.accounts)) != len(spec.accounts) or set(spec.accounts) - accounts.keys():
            raise ValueError("Invalid account selection")
        if set(spec.profiles) - set(matrix["profiles"]) or (
            spec.start and spec.end and spec.start > spec.end
        ):
            raise ValueError("Invalid profiles or date range")
        if spec.import_profile and spec.import_profile not in self.imports:
            raise ValueError("Unknown import profile")
        results = []
        counts: Counter[str] = Counter()
        evidence = []
        for key in spec.accounts:
            account = accounts[key]
            config = Settings.model_validate(account["settings"])
            mappings = {
                k: effective_mapping(config, k, v.annotations) for k, v in self.imports.items()
            }
            for profile in reversed(account["profiles"]):
                if spec.profiles and profile not in spec.profiles:
                    continue
                pipeline = Pipeline(db, key, profile, set(), explain=True)
                specific = (
                    history_matcher(
                        db, key, profile, set(), only=set(spec.classifiers), explain=True
                    )
                    if pipeline.history and spec.classifiers and "history" in spec.stages
                    else None
                )
                if pipeline.stages["history"]:
                    evidence.append(
                        digest(
                            [
                                tuple(r)
                                for r in db.execute(
                                    """SELECT t.id,t.version,c.id,c.version,c.status
                        FROM ledger_transactions t JOIN ledger_classifications c ON c.transaction_id=t.id
                        JOIN ledger_profiles p ON p.id=c.profile_id WHERE t.account_id=? AND p.code=? ORDER BY c.rowid""",
                                    (key, profile),
                                )
                            ]
                        )
                    )
                for row in _rows(db, spec, key, profile):
                    entry = dict(row)
                    hits = []
                    origin = entry["import_profile"] or spec.import_profile
                    mapping = mappings.get(origin or "")
                    if mapping and config.import_enabled:
                        tx = NormalizedTransaction(
                            entry["id"],
                            date.fromisoformat(entry["booking_date"]),
                            Decimal(entry["amount_minor"]) / 100,
                            entry["currency"],
                            entry["purpose"],
                            key,
                            raw=json.loads(entry["raw_payload_json"]),
                        )
                        plan = self.annotations.plan([tx], mapping)[0]
                        if profile in plan.categories:
                            hits.append(
                                StageResult(
                                    "import",
                                    plan.categories[profile],
                                    1.0,
                                    plan.category_labels[profile],
                                    f"import:{origin}",
                                    {},
                                )
                            )
                    hits.extend(pipeline.hits(entry))
                    results.append(
                        _decision(
                            entry,
                            profile,
                            pipeline,
                            hits,
                            spec,
                            origin,
                            counts,
                            specific(entry) if specific else None,
                        )
                    )
        fingerprint = digest(
            [spec.model_dump(mode="json"), matrix, catalogue(db, matrix), evidence, results]
        )
        return {
            "rows": results,
            "fingerprint": fingerprint,
            "counts": dict(counts),
            "summary": dict(Counter(r["status"] for r in results)),
        }

    def decisions(self, db: sqlite3.Connection, approval: Approval) -> list[dict]:
        result = self.simulate(db, approval.spec)
        if result["fingerprint"] != approval.fingerprint:
            raise VersionConflictError("Classification inputs changed. Repeat simulation.")
        choices = {(c.transaction, c.profile): c for c in approval.choices}
        decisions = []
        targets: dict[tuple, dict] = {}
        for row in result["rows"]:
            choice = choices.get((row["id"], row["profile"]))
            if not choice:
                continue
            key = row["account_id"], row["profile"]
            if key not in targets:
                targets[key] = allowed_categories(db, *key)
            manual = choice.category != row["category"]
            if choice.category not in targets[key] or choice.category == row["current"]:
                raise ValueError("Invalid target category")
            if (manual or not row["default"]) and not choice.explicit:
                raise ValueError("Explicit selection required")
            match = row["matches"][row["winner"]] if not manual else {}
            decisions.append(
                {
                    "transaction": row["id"],
                    "account": key[0],
                    "profile": key[1],
                    "version": row["version"],
                    "before": row["current"],
                    "after": choice.category,
                    "stage": match.get("stage", "manual"),
                    "classifier": match.get("detail", {}).get(
                        "pattern_id", match.get("source_id", "manual")
                    ),
                    "confidence": match.get("confidence", 1.0),
                }
            )
        if len(decisions) != len(approval.choices):
            raise ValueError("Duplicate or unknown selection")
        return decisions

    def prepare(self, approval: Approval) -> dict:
        with self.repo.database.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            decisions = self.decisions(db, approval)
            key = str(uuid4())
            token = digest([key, approval.fingerprint, decisions])
            db.execute(
                """INSERT INTO ledger_classification_runs(id,status,specification,fingerprint,summary)
                VALUES (?,'prepared',?,?,?)""",
                (key, approval.model_dump_json(), token, json.dumps(decisions)),
            )
            return {"id": key, "fingerprint": token, "decisions": decisions}

    def run(self, key: str, token: str) -> dict:
        with self.repo.database.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute(
                """SELECT *,created_at<=datetime('now','-30 minutes') expired
                FROM ledger_classification_runs WHERE id=? AND fingerprint=?""",
                (key, token),
            ).fetchone()
            if not record or record["status"] != "prepared" or record["expired"]:
                raise VersionConflictError("Invalid, expired or completed preview")
            decisions = self.decisions(db, Approval.model_validate_json(record["specification"]))
            if decisions != json.loads(record["summary"]):
                raise VersionConflictError("Preview changed")
            versions: Counter[str] = Counter()
            for item in decisions:
                tx = item["transaction"]
                code = item["after"]
                profile, category = allowed_categories(db, item["account"], item["profile"])[code]
                source = "historical_transfer" if item["stage"] == "import" else item["stage"]
                self.repo._record_classification(
                    db,
                    tx,
                    profile,
                    category,
                    code,
                    source,
                    item["confidence"],
                    f"Classification run {key}",
                    "applied",
                    item["version"] + versions[tx],
                    metadata={"run_id": key, "source_id": item["classifier"]},
                )
                versions[tx] += 1
            db.execute(
                "UPDATE ledger_classification_runs SET status='executed',executed_at=CURRENT_TIMESTAMP WHERE id=?",
                (key,),
            )
            return {"id": key, "applied": len(decisions)}
