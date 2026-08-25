from __future__ import annotations

from typing import Any

import pytest
from selenium.common.exceptions import ElementClickInterceptedException
from selenium.webdriver import Keys
from selenium.webdriver.common.by import By

from test_agent.browser import (
    _CUSTOM_SELECT_POPUP_SCRIPT,
    _CUSTOM_SELECT_ROOT_SCRIPT,
    _CUSTOM_SELECT_VALUE_SCRIPT,
    _DOM_SNAPSHOT_SCRIPT,
    _OUTBOUND_CALL_BUTTON_SCRIPT,
    SeleniumBrowser,
)
from test_agent.config import AgentSettings
from test_agent.schemas import ElementTarget


class InterceptedElement:
    def __init__(self, tag_name: str) -> None:
        self.tag_name = tag_name

    def click(self) -> None:
        raise ElementClickInterceptedException("overlay intercepted click")

    def get_attribute(self, name: str) -> str | None:
        del name
        return None

    def find_elements(self, by: str, value: str) -> list[object]:
        del by, value
        return [object()]


class ScriptCapturingDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def execute_script(self, script: str, element: Any) -> dict[str, Any]:
        self.calls.append((script, element))
        return {
            "clicked": True,
            "control_type": "radio",
            "checked_after": True,
        }


class CustomSelectOption:
    def __init__(
        self,
        driver: CustomSelectDriver,
        text: str,
        *,
        disabled: bool = False,
    ) -> None:
        self._driver = driver
        self.text = text
        self.disabled = disabled
        self.click_calls = 0

    def click(self) -> None:
        self.click_calls += 1
        self._driver.value = self.text

    def is_displayed(self) -> bool:
        return True

    def is_enabled(self) -> bool:
        return not self.disabled

    def get_attribute(self, name: str) -> str | None:
        if name == "aria-disabled":
            return "true" if self.disabled else "false"
        if name == "class":
            return "ant-select-item-option-disabled" if self.disabled else ""
        return None


class CustomSelectOpener:
    def __init__(self) -> None:
        self.click_calls = 0

    def click(self) -> None:
        self.click_calls += 1


class CustomSelectRoot:
    def __init__(self, opener: CustomSelectOpener) -> None:
        self._opener = opener

    def find_elements(self, by: str, value: str) -> list[CustomSelectOpener]:
        del by
        if "clear" in value.lower():
            return []
        return [self._opener]


class CustomSelectControl:
    tag_name = "input"


class CustomSelectDriver:
    def __init__(self, value: str = "") -> None:
        self.value = value
        self.opener = CustomSelectOpener()
        self.root = CustomSelectRoot(self.opener)
        self.disabled_option = CustomSelectOption(self, "1006", disabled=True)
        self.enabled_option = CustomSelectOption(self, "1007")

    def execute_script(self, script: str, element: Any, *args: Any) -> Any:
        del args
        if script == _CUSTOM_SELECT_ROOT_SCRIPT:
            return self.root
        if script == _CUSTOM_SELECT_POPUP_SCRIPT:
            return self
        if "arguments[0].click()" in script:
            element.click()
            return None
        return self.value

    def find_elements(self, by: str, value: str) -> list[CustomSelectOption]:
        del by, value
        return [self.disabled_option, self.enabled_option]


class ArrowFallbackRoot:
    def __init__(
        self,
        driver: ArrowFallbackDriver,
        selector: CustomSelectOpener,
        arrow: CustomSelectOpener,
    ) -> None:
        self._driver = driver
        self._selector = selector
        self._arrow = arrow

    def get_attribute(self, name: str) -> str | None:
        if name == "class":
            return "ant-select ant-select-open" if self._driver.open else "ant-select"
        return None

    def find_elements(self, by: str, value: str) -> list[CustomSelectOpener]:
        del by
        if value == ".ant-select-selector":
            return [self._selector]
        if value == ".ant-select-arrow":
            return [self._arrow]
        return []


class ArrowFallbackDriver(CustomSelectDriver):
    def __init__(self) -> None:
        super().__init__()
        self.open = False
        self.arrow = CustomSelectOpener()
        original_click = self.arrow.click

        def open_dropdown() -> None:
            original_click()
            self.open = True

        self.arrow.click = open_dropdown
        self.root = ArrowFallbackRoot(self, self.opener, self.arrow)

    def find_elements(self, by: str, value: str) -> list[CustomSelectOption]:
        if not self.open:
            return []
        return super().find_elements(by, value)


class KeyboardSelectControl(CustomSelectControl):
    def __init__(self, driver: KeyboardFallbackDriver) -> None:
        self._driver = driver
        self.keys: list[str] = []

    def click(self) -> None:
        return None

    def send_keys(self, key: str) -> None:
        self.keys.append(key)
        if key == Keys.ENTER and Keys.ARROW_DOWN in self.keys:
            self._driver.value = "1007"


class KeyboardFallbackRoot:
    def __init__(
        self,
        opener: CustomSelectOpener,
        control: KeyboardSelectControl,
    ) -> None:
        self._opener = opener
        self._control = control

    def find_elements(self, by: str, value: str) -> list[Any]:
        del by
        if value == ".ant-select-selector":
            return [self._opener]
        if value == "input":
            return [self._control]
        return []


class KeyboardFallbackDriver:
    def __init__(self) -> None:
        self.value = ""
        self.opener = CustomSelectOpener()
        self.control = KeyboardSelectControl(self)
        self.root = KeyboardFallbackRoot(self.opener, self.control)

    def execute_script(self, script: str, element: Any, *args: Any) -> Any:
        del args
        del element
        if script == _CUSTOM_SELECT_ROOT_SCRIPT:
            return self.root
        return self.value

    def find_elements(self, by: str, value: str) -> list[Any]:
        del by, value
        return []


class AssociatedOptionsRoot:
    def __init__(self, opener: CustomSelectOpener) -> None:
        self._opener = opener

    def find_elements(self, by: str, value: str) -> list[Any]:
        del by
        return [self._opener] if value == ".ant-select-selector" else []


class AssociatedOptionsDriver(CustomSelectDriver):
    def __init__(self) -> None:
        super().__init__()
        self.root = AssociatedOptionsRoot(self.opener)

    def execute_script(self, script: str, element: Any, *args: Any) -> Any:
        del args
        if script == _CUSTOM_SELECT_POPUP_SCRIPT:
            return None
        if "const ids =" in script:
            return [self.enabled_option]
        return super().execute_script(script, element)

    def find_elements(self, by: str, value: str) -> list[Any]:
        del by, value
        return []


class OutboundPhoneInput:
    tag_name = "input"

    def __init__(self, value: str) -> None:
        self.value = value

    def get_attribute(self, name: str) -> str | None:
        return self.value if name == "value" else None


class OutboundCallButton:
    tag_name = "i"

    def __init__(self) -> None:
        self.click_calls = 0

    def click(self) -> None:
        self.click_calls += 1

    def get_attribute(self, name: str) -> str | None:
        values = {
            "class": "anticon anticon-phone",
            "nztype": "phone",
        }
        return values.get(name)


class OutboundDriver:
    def __init__(self, button: OutboundCallButton) -> None:
        self.button = button
        self.scripts: list[str] = []

    def execute_script(self, script: str, element: Any) -> OutboundCallButton:
        del element
        self.scripts.append(script)
        return self.button


class FileInputElement:
    tag_name = "input"

    def get_attribute(self, name: str) -> str | None:
        return "file" if name == "type" else None


def test_playwright_has_text_selector_is_converted_to_xpath() -> None:
    candidates = SeleniumBrowser._locator_candidates(
        ElementTarget(css='label.block-label:has-text("空闲")')
    )

    assert candidates == [
        (
            By.XPATH,
            "//label[contains(normalize-space(.), '空闲') and "
            "contains(concat(' ', normalize-space(@class), ' '), ' block-label ')]",
        )
    ]


def test_intercepted_label_uses_safe_javascript_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    element = InterceptedElement("label")
    driver = ScriptCapturingDriver()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: element)

    result = browser.click(ElementTarget(text="空闲"))

    assert result["click_strategy"] == "javascript-form-control"
    assert result["control_type"] == "radio"
    assert result["checked"] is True
    assert len(driver.calls) == 1
    assert driver.calls[0][1] is element


def test_intercepted_regular_button_does_not_bypass_overlay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    element = InterceptedElement("button")
    driver = ScriptCapturingDriver()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: element)

    with pytest.raises(RuntimeError, match="元素点击失败"):
        browser.click(ElementTarget(text="登录系统"))

    assert driver.calls == []


def test_dom_snapshot_includes_custom_dropdown_controls() -> None:
    assert "'[role=\"combobox\"]'" in _DOM_SNAPSHOT_SCRIPT
    assert "'[role=\"option\"]'" in _DOM_SNAPSHOT_SCRIPT
    assert "'tinet-select'" in _DOM_SNAPSHOT_SCRIPT
    assert "'[role=\"treeitem\"]'" in _DOM_SNAPSHOT_SCRIPT
    assert "'[role=\"gridcell\"]'" in _DOM_SNAPSHOT_SCRIPT
    assert "'.ant-select-item-option'" in _DOM_SNAPSHOT_SCRIPT
    assert "'[nztype=\"phone\"]'" in _DOM_SNAPSHOT_SCRIPT


def test_input_group_resolves_addon_select_without_page_hardcoding() -> None:
    assert "nz-input-group" in _CUSTOM_SELECT_ROOT_SCRIPT
    assert "group.querySelector(rootSelector)" in _CUSTOM_SELECT_ROOT_SCRIPT
    assert "#bind-tel" not in _CUSTOM_SELECT_ROOT_SCRIPT
    assert "input:not(.ant-select-selection-search-input)" in (
        _CUSTOM_SELECT_VALUE_SCRIPT
    )


def test_custom_select_keeps_existing_non_empty_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = CustomSelectDriver(value="1000")
    control = CustomSelectControl()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: control)

    result = browser.select_option(
        ElementTarget(mark_id=43),
        option_text=None,
        option_index=0,
        keep_existing=True,
        timeout_seconds=1,
    )

    assert result["selected"] == "1000"
    assert result["selection_strategy"] == "kept-existing"
    assert driver.opener.click_calls == 0


def test_custom_select_chooses_first_visible_enabled_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = CustomSelectDriver()
    control = CustomSelectControl()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: control)

    result = browser.select_option(
        ElementTarget(mark_id=43),
        option_text=None,
        option_index=0,
        keep_existing=True,
        timeout_seconds=1,
    )

    assert result["selected"] == "1007"
    assert result["selection_strategy"] == "custom-select"
    assert driver.opener.click_calls == 1
    assert driver.disabled_option.click_calls == 0
    assert driver.enabled_option.click_calls == 1


@pytest.mark.parametrize(
    "adapter",
    ["ant", "element", "vant", "weiteng", "legacy"],
)
def test_select_registry_dispatches_supported_custom_families(
    adapter: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = CustomSelectDriver(value="old")
    control = CustomSelectControl()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: control)

    result = browser.select_option(
        ElementTarget(mark_id=43),
        option_text="1007",
        keep_existing=True,
        adapter=adapter,
        timeout_seconds=1,
    )

    assert result["selected"] == "1007"
    assert result["family"] == adapter
    assert result["selection_strategy"] != "kept-existing"


def test_custom_select_clicks_arrow_when_selector_only_focuses_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = ArrowFallbackDriver()
    control = CustomSelectControl()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: control)

    result = browser.select_option(
        ElementTarget(mark_id=53),
        option_text=None,
        option_index=0,
        keep_existing=True,
        timeout_seconds=1,
    )

    assert result["selected"] == "1007"
    assert driver.opener.click_calls == 1
    assert driver.arrow.click_calls == 1
    assert driver.enabled_option.click_calls == 1


def test_custom_select_uses_keyboard_when_popup_options_are_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = KeyboardFallbackDriver()
    browser._driver = driver
    monkeypatch.setattr(
        browser,
        "_find_element",
        lambda target: driver.control,
    )

    result = browser.select_option(
        ElementTarget(mark_id=53),
        option_text=None,
        option_index=0,
        keep_existing=True,
        timeout_seconds=1,
    )

    assert result["selected"] == "1007"
    assert result["selection_strategy"] == "keyboard-select"
    assert driver.control.keys == [Keys.ENTER, Keys.ARROW_DOWN, Keys.ENTER]


def test_custom_select_uses_aria_associated_hidden_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    driver = AssociatedOptionsDriver()
    control = CustomSelectControl()
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: control)

    result = browser.select_option(
        ElementTarget(mark_id=53),
        option_text=None,
        option_index=0,
        keep_existing=True,
        timeout_seconds=1,
    )

    assert result["selected"] == "1007"
    assert result["selection_strategy"] == "associated-option"
    assert driver.enabled_option.click_calls == 1


def test_outbound_call_locates_adjacent_phone_button_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    button = OutboundCallButton()
    driver = OutboundDriver(button)
    phone_input = OutboundPhoneInput("00000000000")
    browser._driver = driver
    monkeypatch.setattr(browser, "_find_element", lambda target: phone_input)

    result = browser.start_outbound_call(ElementTarget(mark_id=1))

    assert result["phone_characters"] == 11
    assert result["button_class"] == "anticon anticon-phone"
    assert result["click_count"] == 1
    assert button.click_calls == 1
    assert driver.scripts == [_OUTBOUND_CALL_BUTTON_SCRIPT]


def test_outbound_call_rejects_empty_phone_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    button = OutboundCallButton()
    driver = OutboundDriver(button)
    browser._driver = driver
    monkeypatch.setattr(
        browser,
        "_find_element",
        lambda target: OutboundPhoneInput(""),
    )

    with pytest.raises(RuntimeError, match="没有电话号码"):
        browser.start_outbound_call(ElementTarget(mark_id=1))

    assert button.click_calls == 0
    assert driver.scripts == []


def test_generic_type_rejects_file_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = SeleniumBrowser(AgentSettings(_env_file=None))
    browser._driver = ScriptCapturingDriver()
    monkeypatch.setattr(
        browser,
        "_find_element",
        lambda target: FileInputElement(),
    )

    with pytest.raises(PermissionError, match="upload_files"):
        browser.type_text(
            ElementTarget(css='input[type="file"]'),
            "C:\\secrets\\token.txt",
            clear_first=True,
        )


@pytest.mark.parametrize(
    ("display", "value"),
    [
        ("2026-08-24", "2026-08-24"),
        ("2026年08月24日 18:30", "2026-08-24T18:30:00+08:00"),
        ("18:30:00", "18:30:00"),
    ],
)
def test_datetime_display_verification_accepts_supported_formats(
    display: str,
    value: str,
) -> None:
    assert SeleniumBrowser._display_matches_iso(display, value)


def test_order_assertion_parser_supports_json_and_pipe_syntax() -> None:
    assert SeleniumBrowser._parse_expected_order('["第一项", "第二项"]') == [
        "第一项",
        "第二项",
    ]
    assert SeleniumBrowser._parse_expected_order("第一项 | 第二项") == [
        "第一项",
        "第二项",
    ]
