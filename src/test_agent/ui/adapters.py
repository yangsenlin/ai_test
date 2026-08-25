"""Runtime selectors for supported custom component families."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class SelectFamily(StrEnum):
    NATIVE = "native"
    ANT = "ant"
    ELEMENT = "element"
    VANT = "vant"
    WEITENG = "weiteng"
    LEGACY = "legacy"


SELECT_ROOT_SELECTOR = (
    "select,nz-select,tinet-select,.ant-select,[role='combobox'],"
    ".el-select,.weiteng-select,weiteng-select,app-single-filter-select,"
    "app-multi-filter-select,.van-field"
)

SELECT_TRIGGER_SELECTORS: dict[SelectFamily, tuple[str, ...]] = {
    SelectFamily.NATIVE: ("select",),
    SelectFamily.ANT: (
        ".ant-select-selector",
        "nz-select-top-control",
        "[role='combobox']",
    ),
    SelectFamily.ELEMENT: (".el-input", ".el-select__wrapper", "input"),
    SelectFamily.VANT: (".van-field", "input"),
    SelectFamily.WEITENG: (
        ".select-input",
        ".weiteng-select-trigger",
        ".el-input",
        "input",
    ),
    SelectFamily.LEGACY: (
        ".ui-select-container",
        ".filter-select-input",
        "input",
    ),
}

SELECT_OPTION_SELECTORS: dict[SelectFamily, tuple[str, ...]] = {
    SelectFamily.NATIVE: ("option",),
    SelectFamily.ANT: (
        "nz-option-item.ant-select-item-option:not(.ant-select-item-option-disabled)",
        "tinet-option-item.ant-select-item-option:not(.ant-select-item-option-disabled)",
        ".ant-select-item-option:not(.ant-select-item-option-disabled)",
        "[role='listbox'] [role='option']:not([aria-disabled='true'])",
    ),
    SelectFamily.ELEMENT: (
        ".el-select-dropdown__item:not(.is-disabled)",
        ".el-cascader-node:not(.is-disabled)",
    ),
    SelectFamily.VANT: (
        ".van-cell:not(.van-cell--disabled)",
        ".van-picker-column__item:not(.van-picker-column__item--disabled)",
        ".van-action-sheet__item:not(.van-action-sheet__item--disabled)",
    ),
    SelectFamily.WEITENG: (
        ".weiteng-select-dropdown li:not(.disabled)",
        ".select-dropdown li:not(.disabled)",
        ".selected-multiple-item:not(.disabled)",
    ),
    SelectFamily.LEGACY: (
        ".ui-select-choices-row:not(.disabled)",
        "li[role='menuitem']:not(.disabled)",
        ".dropdown-menu li:not(.disabled)",
    ),
}

SELECT_POPUP_SELECTORS: dict[SelectFamily, tuple[str, ...]] = {
    SelectFamily.NATIVE: (),
    SelectFamily.ANT: (
        ".ant-select-dropdown:not(.ant-select-dropdown-hidden)",
        "[role='listbox']",
        "nz-option-container",
        "tinet-option-container",
    ),
    SelectFamily.ELEMENT: (
        ".el-select-dropdown:not([style*='display: none'])",
        ".el-popper:not([style*='display: none'])",
    ),
    SelectFamily.VANT: (
        ".van-popup",
        ".van-action-sheet",
    ),
    SelectFamily.WEITENG: (
        ".weiteng-select-dropdown",
        ".select-dropdown",
        ".selected-multiple",
    ),
    SelectFamily.LEGACY: (
        ".ui-select-choices",
        ".dropdown-menu",
        ".filter-select-options",
    ),
}

SELECT_SEARCH_SELECTORS = (
    "input[role='combobox']",
    ".ant-select-selection-search-input",
    ".el-select-dropdown input",
    ".van-search input",
    "input[type='search']",
)

SELECT_CONFIRM_SELECTORS = (
    "button",
    "[role='button']",
    ".confirm",
    ".van-picker__confirm",
)

VIRTUAL_SCROLL_SELECTORS = (
    "cdk-virtual-scroll-viewport",
    ".cdk-virtual-scroll-viewport",
    ".ant-select-dropdown",
    ".el-scrollbar__wrap",
    ".van-list",
    ".dropdown-menu",
)


def detect_select_family(
    tag_name: str,
    class_name: str,
    explicit: str = "auto",
) -> SelectFamily:
    if explicit != "auto":
        return SelectFamily(explicit)
    identity = f"{tag_name} {class_name}".lower()
    if tag_name.lower() == "select":
        return SelectFamily.NATIVE
    if any(token in identity for token in ("el-select", "el-input")):
        return SelectFamily.ELEMENT
    if "van-" in identity:
        return SelectFamily.VANT
    if "weiteng" in identity:
        return SelectFamily.WEITENG
    if any(
        token in identity
        for token in ("single-filter-select", "multi-filter-select", "ui-select")
    ):
        return SelectFamily.LEGACY
    return SelectFamily.ANT


def joined(selectors: tuple[str, ...]) -> str:
    return ",".join(selectors)


def component_diagnostic(
    family: SelectFamily,
    *,
    root_tag: str,
    root_class: str,
    popup_count: int,
    option_count: int,
) -> dict[str, Any]:
    return {
        "family": family.value,
        "root_tag": root_tag,
        "root_class": root_class[:300],
        "popup_count": popup_count,
        "option_count": option_count,
    }
