import pytest

from test_agent.ui.adapters import (
    SELECT_OPTION_SELECTORS,
    SELECT_POPUP_SELECTORS,
    SelectFamily,
    detect_select_family,
)


@pytest.mark.parametrize(
    ("tag", "class_name", "expected"),
    [
        ("select", "", SelectFamily.NATIVE),
        ("nz-select", "ant-select", SelectFamily.ANT),
        ("tinet-select", "ant-select", SelectFamily.ANT),
        ("div", "el-select", SelectFamily.ELEMENT),
        ("div", "van-field", SelectFamily.VANT),
        ("weiteng-select", "weiteng-select", SelectFamily.WEITENG),
        ("app-single-filter-select", "ui-select", SelectFamily.LEGACY),
    ],
)
def test_detect_select_family(
    tag: str,
    class_name: str,
    expected: SelectFamily,
) -> None:
    assert detect_select_family(tag, class_name) == expected


def test_every_custom_select_family_has_scoped_popup_and_option_contract() -> None:
    for family in SelectFamily:
        assert SELECT_OPTION_SELECTORS[family]
        if family != SelectFamily.NATIVE:
            assert SELECT_POPUP_SELECTORS[family]
            assert all(":has(" not in selector for selector in SELECT_POPUP_SELECTORS[family])
