from pathlib import Path
from typing import Any

from test_agent.config import AgentSettings
from test_agent.config import TestSpec as AgentTestSpec
from test_agent.schemas import (
    ClickAction,
    ElementTarget,
    PageSnapshot,
    VisualAssertAction,
)
from test_agent.tools import AgentTools


class RedirectingBrowser:
    def __init__(self) -> None:
        self._url = "https://allowed.example/page"

    @property
    def current_url(self) -> str:
        return self._url

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def navigate(self, url: str) -> dict[str, Any]:
        self._url = url
        return {"url": url}

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        raise NotImplementedError

    def save_screenshot(
        self,
        path: Path,
        sensitive_values: list[str] | None = None,
    ) -> None:
        del path, sensitive_values
        raise NotImplementedError

    def click(self, target: ElementTarget) -> dict[str, Any]:
        del target
        self._url = "https://blocked.example/phishing"
        return {"clicked": True}

    def type_text(
        self,
        target: ElementTarget,
        text: str,
        clear_first: bool,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def press(self, key: str) -> dict[str, Any]:
        raise NotImplementedError

    def scroll(self, direction: str, amount: int) -> dict[str, Any]:
        raise NotImplementedError

    def assert_condition(
        self,
        condition: str,
        expected_value: str,
        target: ElementTarget | None,
        attribute: str | None,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str | None,
        timeout_seconds: float,
        stable_for_ms: int,
    ) -> dict[str, Any]:
        raise NotImplementedError


def test_click_navigation_outside_allowlist_fails_and_restores_page(
    tmp_path: Path,
) -> None:
    browser = RedirectingBrowser()
    spec = AgentTestSpec(
        name="policy",
        goal="remain in scope",
        start_url="https://allowed.example/page",
    )
    tools = AgentTools(
        settings=AgentSettings(),
        spec=spec,
        browser=browser,
        run_dir=tmp_path,
    )

    observation = tools.execute(
        ClickAction(
            kind="click",
            target=ElementTarget(mark_id=0),
        ),
        step_index=1,
    )

    assert observation.success is False
    assert "未授权地址" in observation.message
    assert browser.current_url == "https://allowed.example/page"


def test_visual_assertion_requires_high_confidence(tmp_path: Path) -> None:
    browser = RedirectingBrowser()
    tools = AgentTools(
        settings=AgentSettings(),
        spec=AgentTestSpec(
            name="visual",
            goal="检查页面布局",
            start_url="https://allowed.example/page",
        ),
        browser=browser,
        run_dir=tmp_path,
    )

    observation = tools.execute(
        VisualAssertAction(
            kind="visual_assert",
            expectation="主按钮没有被遮挡",
            verdict="passed",
            evidence="按钮边界完整，周围没有覆盖层",
            confidence=0.7,
        ),
        step_index=1,
    )

    assert observation.success is False
    assert "置信度不足" in observation.message
