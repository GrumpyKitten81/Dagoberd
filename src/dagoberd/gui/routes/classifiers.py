"""GUI endpoints for the classification workbench."""

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Request, UploadFile
from pydantic import BaseModel

from dagoberd.contracts import GUI_CONTRACT_VERSION, success
from dagoberd.gui.context import GuiContext
from dagoberd.ledger.classification import ClassificationService
from dagoberd.ledger.classification_matches import history_matcher
from dagoberd.ledger.classifier_scope import settings
from dagoberd.services.classifier_simulation import Approval, Simulation, Spec
from dagoberd.services.classifier_workbench import Change, catalogue, configure, overview
from dagoberd.services.import_service import effective_mapping

router = APIRouter(prefix="/api/classification")


class Confirmation(BaseModel):
    fingerprint: str


def _service(request: Request) -> Simulation:
    context: GuiContext = request.app.state.context
    return Simulation(context.repository(), context.loaded.config.imports.profiles)


@router.get("/overview")
def matrix(request: Request) -> dict:
    service = _service(request)
    with service.repo.database.connect() as db:
        db.execute("BEGIN")
        result = overview(db, service.imports)
        result["context_limit"] = request.app.state.context.loaded.config.privacy.max_text_length
        result["items"] = catalogue(db, result)
        return success(result, contract_version=GUI_CONTRACT_VERSION)


class ContextCheck(BaseModel):
    account_id: str
    profile_code: str
    booking_date: date


@router.post("/context")
def check_context(request: Request, payload: ContextCheck) -> dict:
    context: GuiContext = request.app.state.context
    service = ClassificationService(context.repository(), privacy=context.loaded.config.privacy)
    texts = service.context_for(
        payload.profile_code, payload.account_id, payload.booking_date.isoformat()
    )
    return success(
        {"available": texts is not None, "texts": texts or []},
        contract_version=GUI_CONTRACT_VERSION,
    )


@router.get("/classifiers")
def classifiers(request: Request) -> dict:
    service = _service(request)
    with service.repo.database.connect() as db:
        db.execute("BEGIN")
        return success(
            catalogue(db, overview(db, service.imports)), contract_version=GUI_CONTRACT_VERSION
        )


@router.put("/settings")
def update(request: Request, payload: Change) -> dict:
    service = _service(request)
    return success(
        configure(service.repo, service.imports, payload), contract_version=GUI_CONTRACT_VERSION
    )


@router.get("/history/patterns")
def patterns(request: Request, account: str, profile: str) -> dict:
    result: list[dict] = []
    with _service(request).repo.database.connect() as db:
        db.execute("BEGIN")
        history_matcher(db, account, profile, set(), result)
    return success(result, contract_version=GUI_CONTRACT_VERSION)


@router.post("/import-test")
async def test_mapping(request: Request, account: str, profile: str, file: UploadFile) -> dict:
    context: GuiContext = request.app.state.context
    service = _service(request)
    config = service.imports[profile]
    limit = context.loaded.config.imports.max_file_size_mib * 1024 * 1024
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise ValueError("File exceeds upload limit")
    with service.repo.database.connect() as db:
        mapping = effective_mapping(settings(db, account), profile, config.annotations)
    if not mapping:
        raise ValueError("No mapping")
    with TemporaryDirectory() as folder:
        path = Path(folder) / Path(file.filename or "import").name
        path.write_bytes(content)
        importer = context.imports()._importer(config.source, profile)
        batch = importer.inspect_transactions(
            path, service.repo.get_account(account)["external_id"]
        )
        plans = service.annotations.plan(list(batch.transactions), mapping)
        return success(
            {
                "errors": len(batch.issues),
                "rows": [
                    {
                        "purpose": tx.purpose,
                        "categories": plan.categories,
                        "warnings": plan.warnings,
                    }
                    for tx, plan in zip(batch.transactions, plans, strict=True)
                ],
            },
            contract_version=GUI_CONTRACT_VERSION,
        )


@router.post("/simulate")
def simulate(request: Request, payload: Spec) -> dict:
    service = _service(request)
    with service.repo.database.connect() as db:
        db.execute("BEGIN")
        return success(service.simulate(db, payload), contract_version=GUI_CONTRACT_VERSION)


@router.post("/preview")
def prepare(request: Request, payload: Approval) -> dict:
    return success(_service(request).prepare(payload), contract_version=GUI_CONTRACT_VERSION)


@router.post("/preview/{key}/run")
def run(request: Request, key: str, payload: Confirmation) -> dict:
    return success(
        _service(request).run(key, payload.fingerprint), contract_version=GUI_CONTRACT_VERSION
    )


@router.get("/runs")
def runs(request: Request) -> dict:
    with _service(request).repo.database.connect() as db:
        items = [
            {"id": r["id"], "executed_at": r["executed_at"], "decisions": json.loads(r["summary"])}
            for r in db.execute("""SELECT id,executed_at,summary FROM ledger_classification_runs
             WHERE status='executed' ORDER BY executed_at DESC,rowid DESC""")
        ]
    return success(items, contract_version=GUI_CONTRACT_VERSION)
