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
    for name in ("Synthetic reserve", "Synthetic petty cash"):
        service.create_manual_account(name, account_kind="cash", idempotency_key=name)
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
              visible: ['date', 'account', 'booking', 'amount', 'merchant', 'dimension:recurrence', 'status', 'note'],
              order: ['date', 'account', 'booking', 'amount', 'merchant', 'dimension:recurrence', 'status', 'note'],
              widths: {}, density: 'compact',
            }));"""
        )
        page.goto(f"{base_url}?account={account_id}&tab=transactions#t=column-filters")
        expect(page.locator("#transaction-body tr")).to_have_count(3)
        yield page
        browser.close()


def _open_header_filter(page: Page, column: str) -> None:
    header = page.locator(f'th[data-column="{column}"]')
    header.locator(".column-filter-button").click()
    expect(page.locator(".column-filter-popover")).to_be_visible()


def _indicator(page: Page, column: str):
    return page.locator(f'th[data-column="{column}"] .column-filter-indicator')


def test_header_shows_available_and_unavailable_filters_without_hover(page_for_sort: Page) -> None:
    page = page_for_sort
    available = _indicator(page, "merchant")
    unavailable = _indicator(page, "note")
    expect(available).to_be_visible()
    expect(available).to_have_css("opacity", "1")
    expect(available).to_have_css("border-radius", "6px")
    expect(available).to_have_attribute("data-filter-state", "available")
    expect(unavailable).to_be_visible()
    expect(unavailable).to_have_attribute("data-filter-state", "unavailable")
    expect(unavailable).to_have_attribute("role", "img")
    expect(unavailable).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    available.focus()
    available.press("Enter")
    expect(available).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(available).to_have_attribute("aria-expanded", "false")
    expect(available).to_be_focused()


def test_merchant_header_sorts_transactions(page_for_sort: Page) -> None:
    page = page_for_sort
    merchant = page.locator('th[data-column="merchant"]')
    merchant.locator(".sort-button").click()
    expect(merchant).to_have_attribute("aria-sort", "ascending")
    rows = page.locator("#transaction-body tr")
    expect(rows.nth(0)).to_contain_text("Synthetic utilities bill")
    expect(rows.nth(1)).to_contain_text("Synthetic rent payment")
    merchant.locator(".sort-button").click()
    expect(merchant).to_have_attribute("aria-sort", "descending")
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
    expect(_indicator(page, "merchant")).to_have_attribute("data-filter-state", "active")
    expect(_indicator(page, "merchant")).to_have_css("background-color", "rgb(231, 243, 239)")
    chip = page.locator("#active-filters .filter-chip")
    expect(chip).to_have_count(1)
    expect(chip.first).to_contain_text("Lidl")
    chip.first.click()
    expect(rows).to_have_count(3)
    expect(page.locator("#active-filters")).to_be_hidden()
    expect(_indicator(page, "merchant")).to_have_attribute("data-filter-state", "available")


def test_dimension_header_quick_filter(page_for_sort: Page) -> None:
    page = page_for_sort
    _open_header_filter(page, "dimension:recurrence")
    page.locator(".column-filter-popover select").first.select_option("m")
    page.locator(".column-filter-popover button.primary").click()
    rows = page.locator("#transaction-body tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic utilities bill")
    expect(page.locator("#active-filters .filter-chip").first).to_contain_text("m")


def test_menu_filters_update_headers_and_preserve_column_filters(page_for_sort: Page) -> None:
    page = page_for_sort
    toolbar = page.locator("form.transaction-toolbar")
    rows = page.locator("#transaction-body tr")
    dimension = "dimension:recurrence"
    _open_header_filter(page, dimension)
    page.locator(".column-filter-popover select").first.select_option("m")
    page.locator(".column-filter-popover button.primary").click()
    expect(rows).to_have_count(1)

    toolbar.locator("summary").click()
    page.locator("#f-amount-max").fill("0")
    page.locator("#f-document").select_option("unmatched")
    toolbar.locator("button[type=submit]").click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic utilities bill")
    for column in ("amount", "status", dimension):
        expect(_indicator(page, column)).to_have_attribute("data-filter-state", "active")
    expect(page.locator("#active-filters .filter-chip")).to_have_count(3)

    _open_header_filter(page, dimension)
    page.locator(".column-filter-popover button").last.click()
    expect(rows).to_have_count(3)
    toolbar.locator("summary").click()
    page.locator("#f-recurring").select_option("yes")
    toolbar.locator("button[type=submit]").click()
    expect(rows).to_have_count(1)
    expect(_indicator(page, dimension)).to_have_attribute("data-filter-state", "active")
    _open_header_filter(page, dimension)
    expect(page.locator(".column-filter-popover select").last).to_have_value("yes")


def test_account_header_reflects_the_scope_menu(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    base_url, _ = sort_workspace
    page.goto(f"{base_url}?scope=all&tab=transactions")
    account = _indicator(page, "account")
    expect(account).to_have_attribute("data-filter-state", "available")
    page.locator("#account-scope").click()
    scope = page.locator(".scope-dialog")
    scope.get_by_label("Synthetic reserve").uncheck()
    scope.locator("button.primary").click()
    expect(account).to_have_attribute("data-filter-state", "active")
    account.click()
    expect(scope).to_be_visible()
    expect(scope.get_by_label("Synthetic reserve")).not_to_be_checked()


def test_text_search_marks_columns_it_includes(page_for_sort: Page) -> None:
    page = page_for_sort
    page.locator("#f-text").fill("coffee")
    page.locator("form.transaction-toolbar button[type=submit]").click()
    expect(page.locator("#transaction-body tr")).to_have_count(1)
    for column in ("booking", "merchant", "note", "dimension:recurrence"):
        expect(_indicator(page, column)).to_have_attribute("data-filter-state", "active")
    expect(_indicator(page, "note")).to_have_attribute("role", "img")
    expect(_indicator(page, "amount")).to_have_attribute("data-filter-state", "available")


def test_filter_popover_fits_a_short_narrow_viewport(page_for_sort: Page) -> None:
    page = page_for_sort
    page.set_viewport_size({"width": 320, "height": 400})
    _open_header_filter(page, "status")
    popover = page.locator(".column-filter-popover")
    assert popover.evaluate(
        """node => {
            const {left, top, right, bottom} = node.getBoundingClientRect();
            return left >= 0 && top >= 0 && right <= innerWidth && bottom <= innerHeight;
        }"""
    )
    popover.locator("select").nth(1).select_option("unmatched")
    popover.locator("button.primary").click()
    expect(_indicator(page, "status")).to_have_attribute("data-filter-state", "active")
