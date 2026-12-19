from __future__ import annotations

import os
import socket
import threading
import time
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
def sort_workspace(tmp_path_factory):
    root = tmp_path_factory.mktemp("column-filters")
    config = root / "dagoberd.toml"
    config.write_text(
        "\n".join(["[database]", 'path="ledger.db"', "[documents]", 'storage_dir="documents"', ""]),
        encoding="utf-8",
    )
    loaded = load_config(config, use_environment=False)
    repository = LedgerRepository(LedgerDatabase(loaded.config.database.path))
    install_builtin_profiles(repository)
    service = OrganizationService(repository)
    account = service.create_manual_account(
        "Synthetic cash",
        account_kind="cash",
        opening_balance=Decimal("1000"),
        balance_date=date(2026, 7, 1),
        idempotency_key="column-filters-cash",
    )
    service.create_dimension("recurrence", "Wiederkehrend")
    service.create_dimension_value("recurrence", "m", "Monatlich")
    rent = service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 2),
        amount=Decimal("-900"),
        purpose="Synthetic rent payment",
        idempotency_key="column-filters-rent",
    )
    coffee = service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 3),
        amount=Decimal("-3"),
        purpose="Synthetic coffee beans",
        idempotency_key="column-filters-coffee",
    )
    service.create_merchant("Aldi")
    service.create_merchant("Lidl")
    service.set_transaction_merchant(rent["id"], "Aldi", expected_version=rent["version"])
    service.set_transaction_merchant(coffee["id"], "Lidl", expected_version=coffee["version"])
    service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 4),
        amount=Decimal("-80"),
        purpose="Synthetic utilities bill",
        idempotency_key="column-filters-utilities",
        dimensions={"recurrence": "m"},
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(loaded, "column-filters"),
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
def page_for_sort(sort_workspace):
    base_url, account_id = sort_workspace
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.add_init_script(
            """window.localStorage.setItem('dagoberd.transaction-columns-v1', JSON.stringify({
              visible: ['date', 'booking', 'amount', 'merchant', 'dimension:recurrence'],
              order: ['date', 'booking', 'amount', 'merchant', 'dimension:recurrence'],
              widths: {}, density: 'compact',
            }));"""
        )
        page.goto(f"{base_url}?account={account_id}&tab=transactions#t=column-filters")
        expect(page.locator("#transaction-body tr")).to_have_count(3)
        yield page
        browser.close()


def _open_header_filter(page: Page, column: str):
    header = page.locator(f'th[data-column="{column}"]')
    header.hover()
    header.locator(".column-filter-button").click()
    expect(page.locator(".column-filter-popover")).to_be_visible()


def test_merchant_header_sorts_transactions(page_for_sort: Page) -> None:
    page = page_for_sort
    page.locator('th[data-column="merchant"] .sort-button').click()
    rows = page.locator("#transaction-body tr")
    expect(rows.nth(0)).to_contain_text("Synthetic utilities bill")
    expect(rows.nth(1)).to_contain_text("Synthetic rent payment")
    page.locator('th[data-column="merchant"] .sort-button').click()
    expect(rows.nth(0)).to_contain_text("Synthetic coffee beans")
    expect(rows.nth(2)).to_contain_text("Synthetic utilities bill")


def test_merchant_header_quick_filter(page_for_sort: Page) -> None:
    page = page_for_sort
    _open_header_filter(page, "merchant")
    page.locator(".column-filter-popover input").fill("Lidl")
    page.locator(".column-filter-popover button.primary").click()
    rows = page.locator("#transaction-body tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic coffee beans")
    chip = page.locator("#active-filters .filter-chip")
    expect(chip).to_have_count(1)
    expect(chip.first).to_contain_text("Lidl")
    chip.first.click()
    expect(rows).to_have_count(3)
    expect(page.locator("#active-filters")).to_be_hidden()


def test_dimension_header_quick_filter(page_for_sort: Page) -> None:
    page = page_for_sort
    _open_header_filter(page, "dimension:recurrence")
    page.locator(".column-filter-popover select").select_option("m")
    page.locator(".column-filter-popover button.primary").click()
    rows = page.locator("#transaction-body tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic utilities bill")
    expect(page.locator("#active-filters .filter-chip").first).to_contain_text("m")
