"""Resolve shared classifier scopes consistently in every entry point."""

from __future__ import annotations

import json
import sqlite3

from pydantic import BaseModel, ConfigDict, Field


class MappingOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_column: str | None = None
    category_profile: str | None = None
    category_aliases: dict[str, str] = Field(default_factory=dict)
    profile_columns: dict[str, str] = Field(default_factory=dict)
    profile_category_aliases: dict[str, dict[str, str]] = Field(default_factory=dict)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exact: bool = True
    template: bool = True
    merchant: bool = True
    counterparty: bool = True
    minimum: int = Field(default=2, ge=2, le=1000)
    excluded: list[str] = Field(default_factory=list)
    instruction: str = Field(default="", max_length=2000)
    imports: dict[str, MappingOverride] = Field(default_factory=dict)
    import_enabled: bool = True


def settings(connection: sqlite3.Connection, account: str) -> Settings:
    row = connection.execute(
        "SELECT settings_json FROM ledger_classifier_settings WHERE account_id=?", (account,)
    ).fetchone()
    return Settings.model_validate_json(row[0]) if row else Settings()


def encode_scope(
    connection: sqlite3.Connection, account: str | None, scope: dict | None
) -> str | None:
    if scope is None:
        return None
    if account is not None:
        raise ValueError("Choose one scope")
    if (
        set(scope) == {"group"}
        and isinstance(scope["group"], str)
        and connection.execute(
            "SELECT 1 FROM ledger_account_groups WHERE id=?", (scope["group"],)
        ).fetchone()
    ):
        return json.dumps(scope)
    if set(scope) == {"accounts"} and isinstance(scope["accounts"], list):
        ids = scope["accounts"]
        known = {row[0] for row in connection.execute("SELECT id FROM ledger_accounts")}
        if ids and all(isinstance(key, str) and key in known for key in ids):
            return json.dumps({"accounts": sorted(set(ids))})
    raise ValueError("Invalid classifier scope")


def scope_condition(alias: str) -> str:
    return f"""(({alias}.scope_json IS NULL AND {alias}.account_id IS NULL) OR ? IN (
        SELECT {alias}.account_id
        UNION ALL SELECT value FROM json_each({alias}.scope_json,'$.accounts')
        UNION ALL SELECT account_id FROM ledger_account_group_members
        WHERE group_id=json_extract({alias}.scope_json,'$.group')))"""


def allowed_categories(
    connection: sqlite3.Connection, account: str, profile: str
) -> dict[str, tuple[str, str]]:
    allowed = {
        row[0].removeprefix(profile + ":")
        for row in connection.execute(
            "SELECT field_code FROM ledger_account_field_options WHERE account_id=? AND field_kind='category'",
            (account,),
        )
        if row[0].startswith(profile + ":")
    }
    return {
        row["code"]: (row["profile_id"], row["category_id"])
        for row in connection.execute(
            """SELECT pc.*,c.code FROM ledger_profile_categories pc JOIN ledger_profiles p ON p.id=pc.profile_id
        JOIN ledger_categories c ON c.id=pc.category_id WHERE p.code=?""",
            (profile,),
        )
        if not allowed or row["code"] in allowed
    }
