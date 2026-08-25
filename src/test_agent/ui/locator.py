"""Shared scoped-location helpers for document, overlay and shadow contexts."""

from __future__ import annotations

from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement

from test_agent.ui.context import SearchContext


def find_elements(
    driver: WebDriver,
    scope: SearchContext,
    by: str,
    value: str,
) -> list[WebElement]:
    scoped_value = (
        f".{value}"
        if by == By.XPATH and scope is not driver and value.startswith("//")
        else value
    )
    matches = scope.find_elements(by, scoped_value)
    if not isinstance(scope, WebElement):
        return matches
    root_matches = False
    if by == By.CSS_SELECTOR:
        root_matches = bool(
            driver.execute_script(
                "return arguments[0].matches(arguments[1]);",
                scope,
                value,
            )
        )
    elif by == By.XPATH:
        root_matches = bool(
            driver.execute_script(
                """
                const root = arguments[0];
                const expression = arguments[1];
                const iterator = document.evaluate(
                  expression,
                  document,
                  null,
                  XPathResult.ORDERED_NODE_ITERATOR_TYPE,
                  null
                );
                let candidate = iterator.iterateNext();
                while (candidate) {
                  if (candidate === root) return true;
                  candidate = iterator.iterateNext();
                }
                return false;
                """,
                scope,
                value,
            )
        )
    return [scope, *matches] if root_matches else matches


def deduplicate(elements: list[WebElement]) -> list[WebElement]:
    unique: list[WebElement] = []
    seen: set[str] = set()
    for element in elements:
        identity = getattr(element, "id", None) or str(id(element))
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(element)
    return unique
