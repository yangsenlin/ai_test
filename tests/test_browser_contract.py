from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By

from test_agent.browser import SeleniumBrowser
from test_agent.config import AgentSettings
from test_agent.schemas import ContextStep, ElementTarget

_CONTRACT_PAGE = Path(__file__).parent / "fixtures" / "ui-contract.html"


@pytest.fixture(scope="module")
def selenium_browser() -> Iterator[SeleniumBrowser]:
    settings = AgentSettings(
        _env_file=Path(__file__).parents[1] / ".env",
        browser="chrome",
        headless=True,
        action_timeout_seconds=3,
        page_load_timeout_seconds=10,
    )
    path_driver = shutil.which("chromedriver")
    if settings.browser_driver_path is None and path_driver:
        settings.browser_driver_path = Path(path_driver)
    if (
        settings.browser_driver_path is None
        and os.getenv("TEST_AGENT_RUN_BROWSER_CONTRACTS") != "1"
    ):
        pytest.skip(
            "未配置 ChromeDriver；设置 TEST_AGENT_RUN_BROWSER_CONTRACTS=1 "
            "可改用 Selenium Manager",
        )
    browser = SeleniumBrowser(settings)
    try:
        browser.start()
    except WebDriverException as error:
        pytest.skip(f"本机 Chrome/Selenium 不可用：{error}")
    try:
        yield browser
    finally:
        browser.close()


@pytest.fixture
def contract_browser(selenium_browser: SeleniumBrowser) -> SeleniumBrowser:
    selenium_browser.navigate(_CONTRACT_PAGE.resolve().as_uri())
    return selenium_browser


def _close_modal(browser: SeleniumBrowser) -> None:
    browser.click(ElementTarget(css="#close-modal", layer="top"))


def test_real_snapshot_and_top_layer_resolution(
    contract_browser: SeleniumBrowser,
) -> None:
    snapshot = contract_browser.capture_snapshot(400, sensitive_values=[])
    file_input = next(
        element for element in snapshot.elements if element.css_hint == "#upload-input"
    )

    assert any(layer.kind == "dialog" and layer.topmost for layer in snapshot.layers)
    assert file_input.input_type == "file"
    assert file_input.hit_testable is False
    assert any(
        context_step.kind == "frame"
        for element in snapshot.elements
        for context_step in element.context
    )
    assert any(
        context_step.kind == "shadow"
        for element in snapshot.elements
        for context_step in element.context
    )

    modal_assertion = contract_browser.assert_condition(
        "text_visible",
        "最上层弹窗",
        ElementTarget(css="#modal", layer="auto"),
        None,
        None,
        None,
        "data-row-key",
        None,
        3,
        0,
    )
    selected = contract_browser.select_option(
        ElementTarget(css="#modal-ant-select", layer="auto"),
        option_text="Modal Option",
        keep_existing=False,
        adapter="ant",
        timeout_seconds=3,
    )
    modal_trigger = contract_browser.driver.find_element(
        By.CSS_SELECTOR,
        "#modal-ant-select .ant-select-selector",
    )
    contract_browser.driver.execute_script("arguments[0].click();", modal_trigger)
    contract_browser.click(
        ElementTarget(text="Modal Other", layer="auto", strict=True),
    )
    contract_browser.click(
        ElementTarget(text="重复操作", layer="top", strict=True),
    )

    assert modal_assertion["condition"] == "text_visible"
    assert selected["selected"] == "Modal Option"
    assert selected["open_strategy"] in {
        "arrow",
        "javascript-arrow",
    }
    assert contract_browser.driver.find_element(
        By.CSS_SELECTOR,
        "#modal-ant-select .ant-select-selection-item",
    ).text == "Modal Other"
    assert contract_browser.driver.find_element(
        By.ID,
        "overlay-result",
    ).get_attribute("value") == "modal"


@pytest.mark.parametrize(
    ("target_id", "option", "adapter", "confirm"),
    [
        ("ant-select", "Ant Async", "ant", False),
        ("tinet-select", "Tinet 14", "ant", False),
        ("element-select", "Element Option", "element", False),
        ("vant-select", "Vant Option", "vant", True),
        ("weiteng-select", "Weiteng Option", "weiteng", False),
        ("legacy-select", "Legacy Option", "legacy", False),
    ],
)
def test_real_custom_select_family_contracts(
    contract_browser: SeleniumBrowser,
    target_id: str,
    option: str,
    adapter: str,
    confirm: bool,
) -> None:
    _close_modal(contract_browser)

    result = contract_browser.select_option(
        ElementTarget(css=f"#{target_id}", layer="any"),
        option_text=option,
        keep_existing=False,
        mode="replace",
        confirm=confirm,
        adapter=adapter,
        timeout_seconds=3,
    )

    assert result["selected"] == option
    assert result["family"] == adapter


def test_real_forms_tree_virtual_scroll_and_upload(
    contract_browser: SeleniumBrowser,
    tmp_path: Path,
) -> None:
    _close_modal(contract_browser)
    upload = tmp_path / "contract-upload.txt"
    upload.write_text("safe contract", encoding="utf-8")

    text_result = contract_browser.set_text(
        ElementTarget(css="#name-input"),
        "测试用户",
        "replace",
        "blur",
    )
    checked_result = contract_browser.set_checked(
        ElementTarget(css="#enabled-checkbox"),
        True,
    )
    native_date = contract_browser.set_datetime(
        ElementTarget(css="#native-date"),
        "2026-08-24",
        None,
        "date",
        None,
    )
    custom_date = contract_browser.set_datetime(
        ElementTarget(css="#ant-date"),
        "2026-08-24",
        None,
        "date",
        None,
    )
    any_visible = contract_browser.assert_condition(
        "text_any_visible",
        "不存在的状态|2026-08-24",
        None,
        None,
        None,
        None,
        "data-row-key",
        None,
        3,
        0,
    )
    tree = contract_browser.choose_path(
        ElementTarget(css="#tree-picker"),
        ["总部", "研发中心"],
        "select",
        3,
    )
    found = contract_browser.scroll_until(
        ElementTarget(text="Item 45"),
        ElementTarget(css="#virtual-list"),
        "down",
        120,
        12,
    )
    uploaded = contract_browser.upload_files(
        ElementTarget(css="#upload-input", layer="any"),
        [upload],
        False,
        None,
        True,
        3,
    )

    assert text_result["after"] == "测试用户"
    assert checked_result["checked"] is True
    assert native_date["display_values"] == ["2026-08-24"]
    assert custom_date["display_values"] == ["2026-08-24"]
    assert any_visible["condition"] == "text_any_visible"
    assert tree["path"] == ["总部", "研发中心"]
    assert found["steps"] > 0
    assert uploaded["files"] == ["contract-upload.txt"]


def test_real_iframe_shadow_and_editor_contracts(
    contract_browser: SeleniumBrowser,
) -> None:
    _close_modal(contract_browser)
    frame_context = [ContextStep(kind="frame", css="#frame")]
    shadow_context = [ContextStep(kind="shadow", css="#shadow-host")]

    contract_browser.click(
        ElementTarget(css="#frame-button", context=frame_context),
    )
    frame_assertion = contract_browser.assert_condition(
        "value_equals",
        "clicked",
        ElementTarget(css="#frame-result", context=frame_context),
        None,
        None,
        None,
        "data-row-key",
        None,
        3,
        0,
    )
    plain = contract_browser.set_contenteditable(
        ElementTarget(css="#plain-editor"),
        "普通编辑内容",
        "replace",
    )
    shadow = contract_browser.set_contenteditable(
        ElementTarget(css="#shadow-editor", context=shadow_context),
        "Shadow 编辑内容",
        "replace",
    )
    shadow_tiny = contract_browser.set_rich_text(
        ElementTarget(css="#shadow-host"),
        "Shadow TinyMCE 内容",
        "text",
    )
    code = contract_browser.set_rich_text(
        ElementTarget(css="#code-editor"),
        "CodeMirror 内容",
        "text",
    )
    tiny = contract_browser.set_rich_text(
        ElementTarget(css="#tiny-frame"),
        "TinyMCE 内容",
        "text",
    )

    assert frame_assertion["condition"] == "value_equals"
    assert plain["after"] == "普通编辑内容"
    assert shadow["after"] == "Shadow 编辑内容"
    assert shadow_tiny["editor"] == "rich-text"
    assert code["editor"] == "codemirror"
    assert tiny["editor"] == "rich-text"


def test_real_grid_assertions_and_gestures(
    contract_browser: SeleniumBrowser,
) -> None:
    _close_modal(contract_browser)

    asserted = contract_browser.grid_cell(
        ElementTarget(css="#business-grid"),
        None,
        "customer-1",
        "data-row-key",
        "状态",
        "assert",
        "启用",
        0,
    )
    edited = contract_browser.grid_cell(
        ElementTarget(css="#business-grid"),
        None,
        "customer-2",
        "data-row-key",
        "状态",
        "set_text",
        "启用",
        0,
    )
    contract_browser.hover(ElementTarget(css="#hover-target"))
    hover_assertion = contract_browser.assert_condition(
        "text_any_visible",
        "不存在的状态|悬停提示",
        None,
        None,
        None,
        None,
        "data-row-key",
        None,
        3,
        0,
    )
    contract_browser.context_click(ElementTarget(css="#context-target"))
    assert contract_browser.driver.find_element(
        By.ID,
        "gesture-result",
    ).get_attribute("value") == "context"
    contract_browser.double_click(ElementTarget(css="#double-target"))
    assert contract_browser.driver.find_element(
        By.ID,
        "gesture-result",
    ).get_attribute("value") == "double"
    dragged = contract_browser.drag_drop(
        ElementTarget(css="#drag-second"),
        ElementTarget(css="#drag-first"),
        "before",
        True,
    )

    assert asserted["row_key"] == "customer-1"
    assert edited["value"] == "启用"
    assert hover_assertion["condition"] == "text_any_visible"
    assert dragged["changed"] is True
    assert contract_browser.driver.find_elements(
        By.CSS_SELECTOR,
        "#drag-list li",
    )[0].get_attribute("id") == "drag-second"
