from typing import Any

import pytest

from test_agent.schemas import ContextStep, ElementTarget
from test_agent.ui.context import enter_target_context


class ContextHost:
    def __init__(self, shadow_root: Any = None) -> None:
        self.shadow_root = shadow_root

    def is_displayed(self) -> bool:
        return True


class ContextScope:
    def __init__(self, entries: dict[str, list[ContextHost]]) -> None:
        self.entries = entries

    def find_elements(self, by: str, value: str) -> list[ContextHost]:
        del by
        return self.entries.get(value, [])


class SwitchTo:
    def __init__(self) -> None:
        self.frames: list[ContextHost] = []
        self.default_calls = 0

    def default_content(self) -> None:
        self.default_calls += 1

    def frame(self, frame: ContextHost) -> None:
        self.frames.append(frame)


class ContextDriver(ContextScope):
    def __init__(self, entries: dict[str, list[ContextHost]]) -> None:
        super().__init__(entries)
        self.switch_to = SwitchTo()


def test_context_resolver_enters_frame_then_open_shadow_root() -> None:
    shadow_scope = ContextScope({"#button": []})
    frame = ContextHost()
    shadow_host = ContextHost(shadow_scope)
    driver = ContextDriver({"#frame": [frame], "#widget": [shadow_host]})
    target = ElementTarget(
        css="#button",
        context=[
            ContextStep(kind="frame", css="#frame"),
            ContextStep(kind="shadow", css="#widget"),
        ],
    )

    scope = enter_target_context(driver, target)  # type: ignore[arg-type]

    assert scope is shadow_scope
    assert driver.switch_to.default_calls == 1
    assert driver.switch_to.frames == [frame]


def test_context_resolver_rejects_ambiguous_hop() -> None:
    driver = ContextDriver(
        {"iframe": [ContextHost(), ContextHost()]},
    )
    target = ElementTarget(
        css="#button",
        context=[ContextStep(kind="frame", css="iframe")],
    )

    with pytest.raises(RuntimeError, match="必须唯一"):
        enter_target_context(driver, target)  # type: ignore[arg-type]
