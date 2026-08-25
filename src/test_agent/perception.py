"""Screenshot, DOM simplification, and Set-of-Mark visual grounding."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from test_agent.browser import BrowserController
from test_agent.schemas import PageSnapshot


class Perception:
    def __init__(
        self,
        max_elements: int,
        max_screenshot_width: int,
        sensitive_values: list[str] | None = None,
    ) -> None:
        self._max_elements = max_elements
        self._max_screenshot_width = max_screenshot_width
        self._sensitive_values = sensitive_values or []

    def capture(
        self,
        browser: BrowserController,
        run_dir: Path,
        step_index: int,
    ) -> PageSnapshot:
        snapshot = browser.capture_snapshot(
            self._max_elements,
            self._sensitive_values,
        )
        raw_path = run_dir / "screenshots" / f"step-{step_index:03d}-raw.png"
        marked_path = run_dir / "screenshots" / f"step-{step_index:03d}-som.png"
        browser.save_screenshot(raw_path, self._sensitive_values)
        self._annotate(snapshot, raw_path, marked_path)
        return snapshot.model_copy(
            update={
                "screenshot_path": raw_path,
                "marked_screenshot_path": marked_path,
            }
        )

    def _annotate(
        self,
        snapshot: PageSnapshot,
        raw_path: Path,
        marked_path: Path,
    ) -> None:
        marked_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(raw_path) as source:
            image = source.convert("RGB")

        if image.width > self._max_screenshot_width:
            ratio = self._max_screenshot_width / image.width
            image = image.resize(
                (self._max_screenshot_width, round(image.height * ratio)),
                Image.Resampling.LANCZOS,
            )

        viewport_width = max(snapshot.viewport.get("width", image.width), 1)
        viewport_height = max(snapshot.viewport.get("height", image.height), 1)
        scale_x = image.width / viewport_width
        scale_y = image.height / viewport_height
        draw = ImageDraw.Draw(image)

        for element in snapshot.elements:
            bounds = element.bounds
            left = round(bounds["x"] * scale_x)
            top = round(bounds["y"] * scale_y)
            right = round((bounds["x"] + bounds["width"]) * scale_x)
            bottom = round((bounds["y"] + bounds["height"]) * scale_y)
            draw.rectangle((left, top, right, bottom), outline="#ff2d2d", width=2)

            label = str(element.mark_id)
            label_box = draw.textbbox((left, top), label)
            label_width = label_box[2] - label_box[0] + 6
            label_height = label_box[3] - label_box[1] + 4
            badge_top = max(0, top - label_height)
            draw.rectangle(
                (left, badge_top, left + label_width, badge_top + label_height),
                fill="#ff2d2d",
            )
            draw.text((left + 3, badge_top + 1), label, fill="white")

        image.save(marked_path, format="PNG", optimize=True)
