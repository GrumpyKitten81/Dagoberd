"""Account matrix, effective scopes and atomic settings changes."""

import hashlib
import json
import sqlite3

from pydantic import BaseModel, ConfigDict, Field

from dagoberd.config import ImportProfileConfig
from dagoberd.ledger.classifier_scope import Settings, allowed_categories, settings
from dagoberd.ledger.pipeline import STAGES, PipelineConfig
from dagoberd.ledger.repository import LedgerRepository, VersionConflictError


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versions: dict[str, str] = Field(min_length=1)
    profiles: list[str] | None = None
    stages: dict[str, bool] = Field(default_factory=dict)
    settings: Settings = Field(default_factory=Settings)


def overview(db: sqlite3.Connection, imports: dict[str, ImportProfileConfig]) -> dict:
    profiles = [r[0] for r in db.execute("SELECT code FROM ledger_profiles ORDER BY code")]
    accounts = []
    for (
        row
    ) in db.execute("""SELECT a.id,a.display_name AS name,a.enabled,a.version,s.version AS revision
        FROM ledger_accounts a LEFT JOIN ledger_classifier_settings s ON s.account_id=a.id ORDER BY a.display_name,a.id"""):
        key = row["id"]
        configured = [p["code"] for p in PipelineConfig._account_profiles(db, key)]
        config = settings(db, key)
        item = {
            **dict(row),
            "configured": configured,
            "profiles": configured or profiles,
            "allowed": {
                code: sorted(allowed_categories(db, key, code)) for code in configured or profiles
            },
            "settings": config.model_dump(),
            "stages": {"import": config.import_enabled, **PipelineConfig._stages(db, key)},
        }
        item["token"] = digest(item)
        accounts.append(item)
    groups = [
        {
            **dict(g),
            "accounts": [
                r[0]
                for r in db.execute(
                    "SELECT account_id FROM ledger_account_group_members WHERE group_id=? ORDER BY account_id",
                    (g["id"],),
                )
            ],
        }
        for g in db.execute("SELECT id,name FROM ledger_account_groups ORDER BY id")
    ]
    return {
        "accounts": accounts,
        "groups": groups,
        "profiles": profiles,
        "imports": {
            key: value.annotations.model_dump(mode="json") if value.annotations else {}
            for key, value in imports.items()
        },
    }


def catalogue(db: sqlite3.Connection, matrix: dict) -> list[dict]:
    groups = {g["id"]: g["accounts"] for g in matrix["groups"]}
    items = []
    for kind in ("rule", "hint"):
        for row in db.execute(f"""SELECT r.*,p.code AS profile_code,c.code AS category_code
            FROM ledger_{kind}s r JOIN ledger_profiles p ON p.id=r.profile_id
            LEFT JOIN ledger_categories c ON c.id=r.category_id ORDER BY r.priority,r.created_at,r.id"""):
            scope = json.loads(row["scope_json"] or "{}")
            ids = groups.get(scope["group"], []) if "group" in scope else scope.get("accounts")
            if row["account_id"]:
                ids = [row["account_id"]]
            legacy = kind == "hint" and bool(row["pattern"])
            item_kind = "rule" if legacy else kind
            effective = {}
            for account in matrix["accounts"]:
                if ids is not None and account["id"] not in ids:
                    continue
                profile = row["profile_code"]
                category = row["category_code"]
                stage = "llm" if item_kind == "hint" else item_kind
                reason = "active"
                if not account["enabled"] or not row["active"]:
                    reason = "inactive"
                elif profile not in account["profiles"]:
                    reason = "profile"
                elif not account["stages"][stage] or not account["stages"][item_kind]:
                    reason = "disabled"
                elif category and category not in account["allowed"][profile]:
                    reason = "blocked"
                effective[account["id"]] = reason
            item = {
                **dict(row),
                "kind": item_kind,
                "legacy": legacy,
                "scope": scope,
                "effective": effective,
            }
            if legacy:
                item["name"] = row["text"]
            items.append(item)
    return items


def configure(
    repo: LedgerRepository, imports: dict[str, ImportProfileConfig], change: Change
) -> dict:
    with repo.database.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        matrix = overview(db, imports)
        accounts = {a["id"]: a for a in matrix["accounts"]}
        codes = change.profiles
        if codes and (len(set(codes)) != len(codes) or set(codes) - set(matrix["profiles"])):
            raise ValueError("Invalid profiles")
        if set(change.stages) - set(STAGES) or set(change.settings.imports) - set(imports):
            raise ValueError("Unknown stage or mapping")
        for key, token in change.versions.items():
            account = accounts.get(key)
            if not account or not account["enabled"] or account["token"] != token:
                raise VersionConflictError("Account settings changed or unavailable")
            updated = Settings.model_validate(
                {**account["settings"], **change.settings.model_dump(exclude_unset=True)}
            )
            if codes is not None:
                db.execute("DELETE FROM ledger_account_profiles WHERE account_id=?", (key,))
                db.executemany(
                    """INSERT INTO ledger_account_profiles(account_id,profile_id,position)
                    SELECT ?,id,? FROM ledger_profiles WHERE code=?""",
                    [(key, i, c) for i, c in enumerate(codes)],
                )
            db.executemany(
                """INSERT INTO ledger_account_stages(account_id,stage,enabled) VALUES (?,?,?)
                ON CONFLICT(account_id,stage) DO UPDATE SET enabled=excluded.enabled""",
                [(key, stage, enabled) for stage, enabled in change.stages.items()],
            )
            db.execute(
                """INSERT INTO ledger_classifier_settings(account_id,settings_json) VALUES (?,?)
                ON CONFLICT(account_id) DO UPDATE SET settings_json=excluded.settings_json,version=version+1""",
                (key, updated.model_dump_json()),
            )
            repo._audit(
                db,
                "account",
                key,
                "classifier_settings",
                {k: account[k] for k in ("configured", "settings", "stages")},
                change.model_dump(exclude={"versions"}, exclude_unset=True),
            )
        return overview(db, imports)
