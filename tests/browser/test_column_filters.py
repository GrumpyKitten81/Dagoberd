from __future__ import annotations

import os
import socket
import threading
import time
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from language_controls import choose_language
from playwright.sync_api import Page, Route, expect, sync_playwright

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
        "\n".join(
            [
                "[database]",
                'path="ledger.db"',
                "[documents]",
                'storage_dir="documents"',
                "[imports.profiles.example]",
                'delimiter=";"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_config(config, use_environment=False)
    repository = LedgerRepository(LedgerDatabase(loaded.config.database.path))
    install_builtin_profiles(repository)
    repository.add_profile_category("household", "energy", "Energy")
    repository.ensure_category("power", "Electricity", parent_code="energy")
    repository.add_profile_category("household", "power", "Electricity")
    service = OrganizationService(repository)
    repository.add_rule("household", "Shared example", "Never matches", "expense.food")
    service.create_tag("Sample")
    account = service.create_manual_account(
        "Synthetic cash",
        account_kind="cash",
        opening_balance=Decimal("1000"),
        balance_date=date(2026, 7, 1),
        idempotency_key="column-filters-cash",
    )
    for name in ("Synthetic reserve", "Synthetic petty cash"):
        service.create_manual_account(name, account_kind="cash", idempotency_key=name)
    legacy = service.create_dimension_value("recurrence", "j", "J")
    service.update_dimension_value(
        "recurrence", "j", active=False, expected_version=legacy["version"]
    )
    rent = service.create_manual_transaction(
        account["id"],
        booking_date=date(2026, 7, 2),
        amount=Decimal("-900"),
        purpose="Synthetic rent payment",
        idempotency_key="column-filters-rent",
        dimensions={"recurrence": "yearly"},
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
        dimensions={"recurrence": "monthly"},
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
              visible: ['date', 'account', 'booking', 'amount', 'merchant', 'dimension:recurrence', 'status', 'note', 'category', 'tags'],
              order: ['date', 'account', 'booking', 'amount', 'merchant', 'dimension:recurrence', 'status', 'note', 'category', 'tags'],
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
    page.locator(".column-filter-popover .pick-trigger").click()
    page.get_by_role("option", name="Monthly", exact=True).click()
    page.locator(".column-filter-popover button.primary").click()
    rows = page.locator("#transaction-body tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic utilities bill")
    chip = page.locator("#active-filters .filter-chip").first
    for language, monthly, yearly in (
        ("en", "Monthly", "Yearly"),
        ("de", "Monatlich", "Jährlich"),
        ("es", "Mensual", "Anual"),
    ):
        choose_language(page, language)
        expect(chip).to_contain_text(monthly)
        expect(rows.first).to_contain_text(monthly)
        _open_header_filter(page, "dimension:recurrence")
        intervals = page.locator(".column-filter-popover .pick")
        expect(intervals).to_have_text(monthly)
        intervals.locator("button").click()
        expect(intervals.get_by_role("option")).to_have_count(6)
        expect(intervals.locator('[role=option][data-value="yearly"]')).to_have_text(yearly)
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")


def test_menu_filters_update_headers_and_preserve_column_filters(page_for_sort: Page) -> None:
    page = page_for_sort
    toolbar = page.locator("form.transaction-toolbar")
    rows = page.locator("#transaction-body tr")
    dimension = "dimension:recurrence"
    _open_header_filter(page, dimension)
    page.locator(".column-filter-popover .pick-trigger").click()
    page.get_by_role("option", name="Monthly", exact=True).click()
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
    expect(rows).to_have_count(2)
    expect(_indicator(page, dimension)).to_have_attribute("data-filter-state", "active")
    _open_header_filter(page, dimension)
    expect(page.locator(".column-filter-popover select").last).to_have_value("yes")


def test_yearly_filter_across_accounts_excludes_retired_values(page_for_sort, sort_workspace):
    page = page_for_sort
    base_url, _ = sort_workspace
    page.goto(f"{base_url}?scope=all&tab=transactions")
    _open_header_filter(page, "dimension:recurrence")
    intervals = page.locator(".column-filter-popover .pick")
    intervals.locator("button").click()
    expect(intervals.locator('[role=option][data-value="j"]')).to_have_count(0)
    intervals.get_by_role("option", name="Yearly").click()
    page.locator(".column-filter-popover button.primary").click()
    rows = page.locator("#transaction-body tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Synthetic rent payment")
    expect(rows.first).to_contain_text("Yearly")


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


def test_category_picker_search_and_keyboard(page_for_sort: Page) -> None:
    page = page_for_sort

    def large_options(route: Route) -> None:
        response = route.fetch()
        payload = response.json()
        payload["data"]["category"]["household"].extend(
            {"code": f"extra-{i}", "name": f"Sample {i}"} for i in range(500)
        )
        route.fulfill(response=response, json=payload)

    page.route("**/accounts/*/options", large_options)
    page.reload()
    cell = page.locator('td[data-column="category"]').first
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    cell.press("F2")
    search = cell.get_by_role("combobox")
    expect(search).to_be_focused()
    search.fill("sample 499")
    expect(cell.get_by_role("treeitem")).to_have_count(1)
    search.fill("no-such-category")
    search.press("Enter")
    expect(cell.get_by_role("treeitem")).to_have_count(0)
    search.press("Escape")
    expect(cell).to_be_focused()
    assert not writes
    cell.click()
    search.fill("ENERGY pow")
    expect(cell.get_by_role("treeitem")).to_have_text(
        "Household ledger \u203a Energy \u203a Electricity"
    )
    search.press("Enter")
    expect(cell).to_have_text("Electricity")
    assert len(writes) == 1
    cell.click()
    parent = cell.locator('[data-value="household:energy"]')
    expect(parent).to_have_attribute("aria-expanded", "true")
    search.press("ArrowLeft")
    search.press("ArrowLeft")
    expect(parent).to_have_attribute("aria-expanded", "false")
    search.press("ArrowRight")
    expect(parent).to_have_attribute("aria-expanded", "true")
    search.press("Escape")
    assert len(writes) == 1


def test_picker_drafts_and_narrow_viewport(page_for_sort: Page) -> None:
    page = page_for_sort
    page.set_viewport_size({"width": 390, "height": 640})
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    merchant = page.locator('td[data-column="merchant"]').first
    merchant.click()
    merchant.get_by_role("combobox").fill("Unconfirmed")
    panel = page.locator(".pick-panel")
    expect(panel).to_be_in_viewport(ratio=1)
    page.keyboard.press("Tab")
    expect(page.locator('td[data-column="dimension:recurrence"] .pick-panel')).to_be_visible()
    page.keyboard.press("Escape")
    tags = page.locator('td[data-column="tags"]').first
    tags.click()
    tags.get_by_role("option", name="Sample").click()
    tags.get_by_role("button", name="Sample").click()
    tags.get_by_role("combobox").fill("Unconfirmed")
    page.keyboard.press("Enter")
    expect(tags.get_by_role("button", name="Unconfirmed")).to_be_visible()
    page.keyboard.press("Escape")
    expect(tags).to_have_text("—")
    note = page.locator('td[data-column="note"]').first
    note.click()
    note.locator("textarea").fill("Line one")
    page.keyboard.press("Shift+Enter")
    expect(note.locator("textarea")).to_have_value("Line one\n")
    page.keyboard.press("Escape")
    assert not writes


def test_split_picker_tracks_profile_without_losing_amount(page_for_sort: Page) -> None:
    page = page_for_sort
    page.locator("#transaction-body tr").first.locator(".status-icon.more").click()
    splits = page.locator(".splits")
    profile = splits.locator("select")
    profile.select_option("household")
    splits.get_by_role("button", name="+ Split").click()
    splits.locator(".split-amount").fill("12")
    splits.locator(".pick-trigger").click()
    search = splits.get_by_role("combobox", name="Category")
    search.fill("power")
    search.press("Enter")
    expect(splits.locator(".pick-trigger")).to_contain_text("Electricity")
    profile.select_option("rental")
    expect(splits.locator(".pick-trigger")).to_have_text("—")
    expect(splits.locator(".split-amount")).to_have_value("12")


def test_bulk_category_picker_preserves_draft(page_for_sort: Page) -> None:
    page = page_for_sort
    rows = page.locator("#transaction-body tr")
    for index in range(2):
        rows.nth(index).locator(".selection-column input").check()
    page.get_by_role("button", name="Edit selected").click()
    field = page.locator(".bulk-field").first
    expect(field.locator(".pick-trigger")).to_be_disabled()
    field.get_by_role("checkbox").check()
    field.locator(".pick-trigger").click()
    search = field.get_by_role("combobox")
    search.fill("power")
    search.press("Enter")
    choose_language(page, "de")
    expect(field.locator(".pick-trigger")).to_contain_text("Electricity")
    choose_language(page, "en")
    with page.expect_request("**/bulk/preview") as preview:
        page.get_by_role("button", name="Preview", exact=True).click()
    assert preview.value.post_data_json["payload"]["category"] == {
        "profile": "household",
        "category": "power",
    }


def test_grouped_classification_editor(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    page.set_default_timeout(5000)
    base, account = sort_workspace
    page.goto(f"{base}?account={account}&tab=classification")
    page.get_by_role("tab", name="Rules").click()
    page.get_by_role("button", name="+ Rule", exact=True).click()
    dialog = page.locator(".rule-dialog")
    expect(dialog.locator(".wb-rule-scope")).to_contain_text("Household ledger")
    dialog.get_by_label("Name", exact=True).fill("Synthetic grouped match")
    dialog.locator(".pick-trigger").click()
    dialog.locator(".pick-panel input").fill("expense.food")
    page.keyboard.press("Enter")
    dialog.get_by_role("button", name="+ Group").click()
    fields = dialog.get_by_role("combobox", name="Attribute")
    fields.nth(0).select_option("amount")
    dialog.get_by_role("combobox", name="Operator").nth(1).select_option("lt")
    inputs = dialog.locator(".rule-node input[required]")
    inputs.first.fill("0")
    dialog.get_by_role("combobox", name="Operator").nth(2).select_option("or")
    dialog.get_by_role("combobox", name="Operator").nth(3).select_option("wildcard")
    inputs.nth(1).fill("*coff?e*")
    dialog.get_by_role("button", name="+ Condition").last.click()
    inputs.last.fill("Synthetic")
    dialog.get_by_role("checkbox", name="NOT").last.check()
    with page.expect_response("**/classification/rules/test") as response:
        dialog.get_by_role("button", name="Test pattern").click()
    assert response.value.json()["data"]["match_count"] == 1
    dialog.get_by_role("button", name="Save", exact=True).click()
    row = page.get_by_role("row").filter(has_text="Synthetic grouped match")
    expect(row).to_contain_text("NOT")
    row.get_by_role("button", name="Edit", exact=True).click()
    expect(inputs.nth(1)).to_have_value("*coff?e*")
    expect(dialog.get_by_role("checkbox", name="NOT").last).to_be_checked()
    page.keyboard.press("Escape")
    row.get_by_role("button", name="Simulate", exact=True).click()
    page.get_by_role("button", name="Preview", exact=True).click()
    preview = page.locator(".wb-dialog")
    expect(preview).to_contain_text("expense.food")
    preview.get_by_role("button", name="Apply confirmed changes").click()
    expect(
        page.locator(".workbench details summary").filter(has_text="Synthetic cash")
    ).to_have_count(1)
    page.goto(f"{base}?scope=all&tab=classification")
    expect(page.locator(".wb-table tbody tr")).to_have_count(3)
    expect(page.get_by_role("tab", name="Rules")).to_have_count(0)
    page.locator(".wb-table").get_by_role("button", name="Synthetic cash").click()
    expect(page.get_by_role("tab", name="Automation")).to_be_visible()
    page.goto(f"{base}?account={account}&tab=data")
    auto = page.get_by_role("checkbox", name="Automatically classify new transactions")
    expect(auto).to_be_checked()
    auto.uncheck()
    expect(auto).not_to_be_checked()


def test_classifier_mapping_file_preview(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    page.set_default_timeout(5000)
    base, account = sort_workspace
    page.goto(f"{base}?account={account}&tab=classification")
    page.locator(".wb-section").first.locator(".wb-stage-toggle").click()
    page.locator(".wb-section .toolbar").filter(has_text="example").get_by_role(
        "button", name="Edit", exact=True
    ).click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("Category column").fill("Label")
    editor.get_by_label("Category profile").select_option("household")
    editor.get_by_role("button", name="+ Label → category code").click()
    editor.get_by_label("Label → category code").fill("Cafe")
    editor.locator(".pick-trigger").click()
    editor.locator(".pick-panel input").fill("expense.food")
    page.keyboard.press("Enter")
    editor.get_by_role("button", name="Save", exact=True).click()
    mapping = page.locator(".wb-section .toolbar").filter(has_text="example")
    expect(mapping).to_contain_text("Label")
    mapping.locator("input[type=file]").set_input_files(
        {
            "name": "sample.csv",
            "mimeType": "text/csv",
            "buffer": b"Datum;Betrag;Verwendungszweck;Label\n2026-01-01;-3;Synthetic;Cafe\n",
        }
    )
    expect(page.get_by_role("dialog")).to_contain_text("expense.food")


def test_classifier_compact_effects(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    base, account = sort_workspace
    page.set_default_timeout(5000)
    page.goto(f"{base}?account={account}&tab=classification")
    page.get_by_role("tab", name="Automation").press("ArrowRight")
    expect(page.get_by_role("tab", name="Rules")).to_be_focused()
    row = page.locator(".wb-catalogue tbody tr").filter(has_text="Shared example")
    expect(row).to_be_visible()
    expect(row).not_to_contain_text("Synthetic reserve")
    assert row.evaluate("el => el.offsetHeight < 110")
    expect(page.get_by_role("combobox", name="Sort by")).to_be_visible()
    row.locator(".wb-impact").click()
    expect(page.get_by_role("dialog")).to_contain_text("Synthetic reserve")
    page.keyboard.press("Escape")
    row.get_by_role("button", name="More actions").click()
    expect(page.get_by_role("dialog").get_by_text("Duplicate")).to_be_visible()
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 375, "height": 800})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert row.locator("td").nth(2).evaluate("cell => cell.offsetWidth > 200")


def test_profile_filter_follows_account_selection(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    base, account = sort_workspace
    page.set_default_timeout(5000)
    page.goto(f"{base}?scope=all&tab=classification")
    page.locator(".wb-table").get_by_role("button", name="Synthetic cash").click()
    page.get_by_text("How do profiles work?").click()
    expect(page.locator(".wb-help")).to_contain_text("Each profile keeps its own assignment")
    page.get_by_role("button", name="Manage profiles").click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("Rental property", exact=False).check()
    editor.get_by_role("button", name="Save").click()
    profiles = page.locator(".wb-profiles")
    profiles.get_by_role("button", name="Rental property").click()
    expect(profiles.locator("[aria-pressed=true]")).to_contain_text("Rental property")
    profiles.get_by_role("button", name="Household ledger").click()
    page.get_by_role("tab", name="Rules").click()
    page.get_by_role("button", name="+ Rule", exact=True).click()
    expect(page.locator(".wb-rule-scope")).to_contain_text("Household ledger")
    expect(page.locator(".wb-rule-scope input:checked")).to_have_count(0)
    page.keyboard.press("Escape")
    page.get_by_role("tab", name="Test", exact=True).click()
    with page.expect_response("**/classification/simulate") as response:
        page.get_by_role("button", name="Simulate", exact=True).click()
    params = response.value.request.post_data_json
    assert params["accounts"] == [account]
    assert params["profiles"] == ["household"]


def test_classifier_stages_and_scoped_settings(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    base, account = sort_workspace
    page.set_default_timeout(5000)
    page.goto(f"{base}?account={account}&tab=classification")
    sections = page.locator(".wb-section")
    expect(sections).to_have_count(4)
    assert sections.evaluate_all("nodes => nodes.map(n => n.dataset.stage)") == [
        "import",
        "rule",
        "history",
        "llm",
    ]
    expect(page.locator(".wb-stage-body:visible")).to_have_count(0)
    expect(sections.nth(1).get_by_role("button", name="Rules", exact=True)).to_be_visible()
    sections.nth(2).get_by_role("button", name="Stage settings").click()
    editor = page.get_by_role("dialog")
    expect(editor.get_by_label("Minimum examples", exact=False)).to_be_visible()
    expect(editor.locator("textarea")).to_have_count(0)
    page.keyboard.press("Escape")
    sections.nth(1).get_by_role("button", name="Stage settings").click()
    expect(editor.locator("input")).to_have_count(1)
    editor.get_by_role("checkbox", name="Enable stage").uncheck()
    with page.expect_response("**/classification/settings") as response:
        editor.get_by_role("button", name="Save").click()
    assert response.value.request.post_data_json["stages"] == {"rule": False}
    expect(sections.nth(1).locator(".wb-state")).to_have_text("Off")
    expect(page.locator(".wb-stage-body:visible")).to_have_count(0)


def test_ai_knowledge_preview(page_for_sort: Page, sort_workspace) -> None:
    page = page_for_sort
    base, account = sort_workspace
    page.set_default_timeout(5000)
    page.goto(f"{base}?account={account}&tab=classification")
    page.get_by_role("tab", name="AI context").click()
    groups = page.locator(".wb-knowledge-list details")
    expect(groups).to_have_count(3)
    groups.nth(1).locator("summary").click()
    groups.nth(1).get_by_role("button", name="+ Add knowledge").click()
    editor = page.get_by_role("dialog")
    expect(editor.locator(".pick-trigger")).to_have_count(0)
    editor.get_by_label("Title").fill("Lease")
    editor.get_by_label("Limit dates").check()
    editor.locator("textarea").fill("Synthetic lease\nUnit B")
    editor.get_by_label("Valid from").fill("2026-02-01")
    editor.get_by_role("button", name="Save").click()
    panel = page.locator(".wb-context-check")
    expect(editor).to_have_count(0)
    expect(panel.locator("select")).to_have_count(0)
    panel.get_by_label("Booking date").fill("2026-01-31")
    panel.get_by_role("button", name="Check context").click()
    expect(panel).to_contain_text("No matching context")
    panel.get_by_label("Booking date").fill("2026-02-01")
    panel.get_by_role("button", name="Check context").click()
    expect(panel).to_contain_text("Synthetic lease")
    groups.nth(1).get_by_role("button", name="Edit", exact=True).click()
    expect(editor.locator("textarea")).to_have_value("Synthetic lease\nUnit B")
    editor.get_by_label("Limit dates").uncheck()
    editor.get_by_role("button", name="Save").click()
    expect(editor).to_have_count(0)
    expect(groups.nth(1)).to_contain_text("No date limit")
    page.set_viewport_size({"width": 1120, "height": 830})
    choose_language(page, "de")
    page.get_by_role("tab", name="Automatik").click()
    page.set_viewport_size({"width": 375, "height": 810})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("tab", name="KI-Kontextwissen").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
