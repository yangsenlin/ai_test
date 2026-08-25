from pathlib import Path
from typing import Any

from PIL import Image

from test_agent.perception import Perception
from test_agent.schemas import ElementSnapshot, ElementTarget, PageSnapshot


class ScreenshotBrowser:
    @property
    def current_url(self) -> str:
        return "https://example.test"

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def navigate(self, url: str) -> dict[str, Any]:
        return {"url": url}

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        return PageSnapshot(
            url=self.current_url,
            title="Example",
            viewport={"width": 200, "height": 100},
            page_text="Sign in",
            elements=[
                ElementSnapshot(
                    mark_id=0,
                    tag="button",
                    text="Sign in",
                    bounds={"x": 20, "y": 20, "width": 80, "height": 30},
                )
            ],
        )

    def save_screenshot(
        self,
        path: Path,
        sensitive_values: list[str] | None = None,
    ) -> None:
        del sensitive_values
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (200, 100), "white").save(path)

    def click(self, target: ElementTarget) -> dict[str, Any]:
        raise NotImplementedError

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


def test_capture_generates_set_of_mark_image(tmp_path: Path) -> None:
    perception = Perception(max_elements=20, max_screenshot_width=200)

    snapshot = perception.capture(ScreenshotBrowser(), tmp_path, 1)

    assert snapshot.screenshot_path is not None
    assert snapshot.screenshot_path.exists()
    assert snapshot.marked_screenshot_path is not None
    assert snapshot.marked_screenshot_path.exists()
    with Image.open(snapshot.marked_screenshot_path) as image:
        assert image.getpixel((20, 20)) != (255, 255, 255)
