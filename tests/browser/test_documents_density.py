from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from playwright.sync_api import Page, expect, sync_playwright

from dagoberd.config import load_config
from dagoberd.gui import create_app
from dagoberd.ledger.database import LedgerDatabase
from dagoberd.ledger.organization import OrganizationService
from dagoberd.ledger.repository import LedgerRepository
from dagoberd.profiles import install_builtin_profiles

pytestmark = pytest.mark.skipif(
    os.environ.get("DAGOBERD_BROWSER_TESTS") != "1",
    reason="Chromium is installed only in the dedicated GUI test job",
)

DOCUMENTS = [
    {
        "id": "doc-1",
        "filename": "invoice-short.pdf",
        "status": "open",
        "amount_minor": 4200,
        "document_date": "2026-11-02",
        "currency": "EUR",
    },
    {
        "id": "doc-2",
        "filename": "receipt-medium-length-name.pdf",
        "status": "matched",
        "amount_minor": 1299,
        "document_date": "2026-11-15",
        "currency": "EUR",
    },
    {
        "id": "doc-3",
        "filename": "statement.pdf",
        "status": "unparsed",
        "amount_minor": None,
        "document_date": None,
        "currency": "EUR",
    },
]

CANDIDATES = [
    {
        "match_id": "m-1",
        "version": 1,
        "score": 0.9,
        "status": "suggested",
        "reasons": [{"code": "amount", "message": "Betrag"}],
    },
    {
        "match_id": "m-2",
        "version": 1,
        "score": 0.6,
        "status": "suggested",
        "reasons": [
            {"code": "date", "message": "Buchungsdatum innerhalb von 7 Tagen"},
            {"code": "purpose", "message": "Zweck ähnelt dem Dokumenttext stark"},
        ],
    },
]


@pytest.fixture(scope="module")
def documents_workspace(tmp_path_factory):
    root = tmp_path_factory.mktemp("documents-density")
    config = root / "dagoberd.toml"
    config.write_text(
        '[database]\npath="ledger.db"\n[documents]\nstorage_dir="documents"\n', encoding="utf-8"
    )
    loaded = load_config(config, use_environment=False)
    repository = LedgerRepository(LedgerDatabase(loaded.config.database.path))
    install_builtin_profiles(repository)
    service = OrganizationService(repository)
    account = service.create_manual_account(
        "Synthetic cash",
        account_kind="cash",
        opening_balance=Decimal("300"),
        balance_date=date(2026, 7, 1),
        idempotency_key="documents-density-cash",
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(loaded, "documents-density"),
            host="127.0.0.1",
            port=port,
            log_level="critical",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.01)
        assert server.started
        yield f"http://127.0.0.1:{port}/", account["id"]
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def page() -> Iterator[Page]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        browser.close()
        assert errors == []


def mock_documents_api(page: Page) -> None:
    page.route(
        "**/api/documents",
        lambda route: route.fulfill(json={"ok": True, "data": DOCUMENTS}),
    )
    page.route(
        "**/api/documents/*/candidates",
        lambda route: route.fulfill(json={"ok": True, "data": CANDIDATES}),
    )


def open_documents_tab(page: Page, base: str, account_id: str) -> None:
    page.goto(base + f"?account={account_id}&tab=data#t=documents-density")
    expect(page.locator(".document-card")).to_have_count(3)


def test_documents_render_one_dense_row_each(page, documents_workspace):
    base, account_id = documents_workspace
    page.set_viewport_size({"width": 1280, "height": 900})
    mock_documents_api(page)
    open_documents_tab(page, base, account_id)
    expect(page.locator(".document-card").first).to_have_css(
        "border-top-color", "rgb(213, 221, 216)"
    )
    rows = page.locator(".document-card").evaluate_all(
        """nodes => nodes.map(node => {
            const card = node.getBoundingClientRect();
            const title = node.querySelector('h3').getBoundingClientRect();
            const meta = node.querySelector('.document-meta').getBoundingClientRect();
            const actions = node.querySelector('.document-summary .toolbar').getBoundingClientRect();
            return {
                height: card.height,
                actionsAligned: Math.abs(card.right - actions.right) <= 4,
                actionsBesideText: (actions.top + actions.height / 2 >= title.top
                    && actions.top + actions.height / 2 <= meta.bottom),
            };
        })"""
    )
    assert len(rows) == 3
    for row in rows:
        assert row["height"] <= 56, row
        assert row["actionsAligned"], row
        assert row["actionsBesideText"], row


def test_candidate_action_buttons_align_across_rows(page, documents_workspace):
    base, account_id = documents_workspace
    page.set_viewport_size({"width": 1280, "height": 900})
    mock_documents_api(page)
    open_documents_tab(page, base, account_id)
    page.locator(".document-card").first.locator(".toolbar button").first.click()
    expect(page.locator(".candidate")).to_have_count(2)
    boxes = page.locator(".candidate .candidate-actions button:nth-child(1)").evaluate_all(
        """nodes => nodes.map(node => {
            const box = node.getBoundingClientRect();
            return {x: box.x, right: box.right};
        })"""
    )
    assert len(boxes) == 2
    assert abs(boxes[0]["x"] - boxes[1]["x"]) <= 1, boxes
    assert abs(boxes[0]["right"] - boxes[1]["right"]) <= 1, boxes


def test_document_actions_leave_full_width_for_mobile_text(page, documents_workspace):
    base, account_id = documents_workspace
    page.set_viewport_size({"width": 375, "height": 800})
    page.add_init_script("localStorage.setItem('dagoberd.gui-language', 'de')")
    mock_documents_api(page)
    open_documents_tab(page, base, account_id)
    card = page.locator(".document-card").first
    metadata = card.locator(".document-meta").inner_text().split(" · ")
    assert len(metadata) == 3 and all(metadata)
    assert card.evaluate(
        """node => {
            const title = node.querySelector('h3').getBoundingClientRect();
            const meta = node.querySelector('.document-meta').getBoundingClientRect();
            const actions = node.querySelector('.toolbar').getBoundingClientRect();
            return title.width >= actions.width - 1 && meta.bottom <= actions.top;
        }"""
    )
    card.locator(".toolbar button").first.click()
    expect(card.locator(".candidate")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
