"""Browsing-context resolution for frames and open shadow roots."""

from __future__ import annotations

from contextlib import suppress
from typing import Any, Protocol

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement

from test_agent.schemas import ContextStep, ElementTarget


class SearchContext(Protocol):
    def find_elements(self, by: str, value: str) -> list[WebElement]: ...


def enter_target_context(driver: WebDriver, target: ElementTarget) -> SearchContext:
    """Enter a target's frame chain and return its final search scope."""

    with suppress(WebDriverException, AttributeError):
        driver.switch_to.default_content()

    scope: SearchContext = driver
    for step in target.context:
        host = _resolve_context_host(scope, step)
        if step.kind == "frame":
            driver.switch_to.frame(host)
            scope = driver
        else:
            try:
                scope = host.shadow_root
            except WebDriverException as error:
                raise RuntimeError(
                    f"无法进入 open Shadow Root：{step.css}"
                ) from error
    return scope


def reset_context(driver: WebDriver) -> None:
    with suppress(WebDriverException, AttributeError):
        driver.switch_to.default_content()


def _resolve_context_host(scope: SearchContext, step: ContextStep) -> WebElement:
    try:
        matches = [
            element
            for element in scope.find_elements(By.CSS_SELECTOR, step.css)
            if element.is_displayed()
        ]
    except WebDriverException as error:
        raise RuntimeError(f"上下文定位失败：{step.kind} {step.css}") from error
    if len(matches) != 1:
        raise RuntimeError(
            f"上下文定位必须唯一：{step.kind} {step.css}，实际 {len(matches)} 个"
        )
    return matches[0]


def context_to_data(context: list[ContextStep]) -> list[dict[str, Any]]:
    return [step.model_dump() for step in context]
