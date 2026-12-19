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


@pytest.fixture(scope="module")
def recurring_workspace(tmp_path_factory):
    root = tmp_path_factory.mktemp("recurring-filter")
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
        idempotency_key="recurring-filter-cash",
    )
    service.create_dimension("recurrence", "Wiederkehrend")
    service.create_dimension_value("recurrence", "m", "Monatlich")
    subscription = service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 2),
        amount=Decimal("-9.99"),
        purpose="Synthetic streaming subscription",
        idempotency_key="recurring-filter-subscription",
    )
    service.set_transaction_dimension(
        subscription["id"], "recurrence", "m", expected_version=subscription["version"]
    )
    service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 3),
        amount=Decimal("-4.50"),
        purpose="Synthetic one-off purchase",
        idempotency_key="recurring-filter-one-off",
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(loaded, "recurring-filter"),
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


def test_recurring_filter_restricts_booking_list(page, recurring_workspace):
    base, account_id = recurring_workspace
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(base + f"?account={account_id}&tab=transactions#t=recurring-filter")
    expect(page.locator("#transaction-body tr")).to_have_count(2)

    page.locator("details.filter-popover summary").click()
    select = page.locator("#f-recurring")
    expect(select).to_be_visible()
    select.select_option("yes")
    page.locator("form.transaction-toolbar button[type=submit]").click()
    expect(page.locator("#transaction-body tr")).to_have_count(1)
    expect(page.locator("#transaction-body tr").first).to_contain_text("streaming subscription")
    expect(page.locator("#active-filters .filter-chip").first).to_contain_text("Recurring")

    page.locator("details.filter-popover summary").click()
    page.locator("#f-recurring").select_option("no")
    page.locator("form.transaction-toolbar button[type=submit]").click()
    expect(page.locator("#transaction-body tr")).to_have_count(1)
    expect(page.locator("#transaction-body tr").first).to_contain_text("one-off purchase")

    page.locator("#active-filters .filter-chip").first.click()
    expect(page.locator("#transaction-body tr")).to_have_count(2)
