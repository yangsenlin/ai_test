"""Shared schemas for perception, decisions, execution, and reporting."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


class RunStatus(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"


class ActionSource(StrEnum):
    SYSTEM = "system"
    MODEL = "model"
    REPLAY = "replay"


class Coordinates(BaseModel):
    x: float
    y: float


class ContextStep(BaseModel):
    """A stable browsing-context hop used before resolving an element."""

    kind: Literal["frame", "shadow"]
    css: str = Field(min_length=1)


class ElementTarget(BaseModel):
    """One or more locator hints, ordered by reliability by the executor."""

    mark_id: int | None = Field(default=None, ge=0)
    css: str | None = None
    text: str | None = None
    aria_label: str | None = None
    label: str | None = None
    placeholder: str | None = None
    name: str | None = None
    test_id: str | None = None
    title: str | None = None
    role: str | None = None
    within_css: str | None = None
    context: list[ContextStep] = Field(default_factory=list)
    layer: Literal["auto", "top", "any"] = "auto"
    strict: bool = True
    snapshot_id: str | None = None
    coordinates: Coordinates | None = None

    @model_validator(mode="after")
    def require_locator(self) -> ElementTarget:
        if all(
            value is None
            for value in (
                self.mark_id,
                self.css,
                self.text,
                self.aria_label,
                self.placeholder,
                self.name,
                self.title,
                self.role,
                self.label,
                self.test_id,
                self.coordinates,
            )
        ):
            raise ValueError(
                "元素目标至少需要 mark_id、css、text、aria_label、"
                "placeholder、name、title、role、label、test_id 或 coordinates 之一"
            )
        return self


class NavigateAction(BaseModel):
    kind: Literal["navigate"]
    url: str


class ClickAction(BaseModel):
    kind: Literal["click"]
    target: ElementTarget


class TypeAction(BaseModel):
    kind: Literal["type"]
    target: ElementTarget
    text: str
    clear_first: bool = True


class SetTextAction(BaseModel):
    kind: Literal["set_text"]
    target: ElementTarget
    text: str
    mode: Literal["replace", "append"] = "replace"
    commit: Literal["none", "blur", "enter", "tab"] = "blur"


class SetCheckedAction(BaseModel):
    kind: Literal["set_checked"]
    target: ElementTarget
    checked: bool


class SelectRadioAction(BaseModel):
    kind: Literal["select_radio"]
    target: ElementTarget


class SelectOptionAction(BaseModel):
    kind: Literal["select_option"]
    target: ElementTarget
    option_text: str | None = None
    option_value: str | None = None
    option_index: int = Field(default=0, ge=0, le=100)
    keep_existing: bool = True
    mode: Literal["replace", "add", "remove"] = "replace"
    search_text: str | None = None
    confirm: bool = False
    adapter: Literal[
        "auto",
        "native",
        "ant",
        "element",
        "vant",
        "weiteng",
        "legacy",
    ] = "auto"
    max_scrolls: int = Field(default=12, ge=0, le=100)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)


class StartOutboundCallAction(BaseModel):
    kind: Literal["start_outbound_call"]
    target: ElementTarget = Field(
        description=(
            "A populated phone input or a row/container containing a phone number "
            "and its outbound-call control."
        )
    )


class PressAction(BaseModel):
    kind: Literal["press"]
    key: Literal[
        "ENTER",
        "TAB",
        "ESCAPE",
        "SPACE",
        "ARROW_UP",
        "ARROW_DOWN",
        "ARROW_LEFT",
        "ARROW_RIGHT",
    ]


class KeyAction(BaseModel):
    kind: Literal["key"]
    target: ElementTarget
    key: Literal[
        "ENTER",
        "TAB",
        "ESCAPE",
        "SPACE",
        "ARROW_UP",
        "ARROW_DOWN",
        "ARROW_LEFT",
        "ARROW_RIGHT",
        "HOME",
        "END",
        "BACKSPACE",
        "DELETE",
        "A",
    ]
    modifiers: list[Literal["CTRL", "ALT", "SHIFT", "META"]] = Field(
        default_factory=list,
        max_length=4,
    )
    repeat: int = Field(default=1, ge=1, le=100)


class SubmitAction(BaseModel):
    kind: Literal["submit"]
    target: ElementTarget
    method: Literal["auto", "click", "request_submit", "enter"] = "auto"


class ScrollAction(BaseModel):
    kind: Literal["scroll"]
    direction: Literal["up", "down"]
    amount: int = Field(default=600, ge=1, le=5000)


class ScrollUntilAction(BaseModel):
    kind: Literal["scroll_until"]
    target: ElementTarget
    container: ElementTarget | None = None
    direction: Literal["up", "down"] = "down"
    amount: int = Field(default=400, ge=1, le=5000)
    max_steps: int = Field(default=20, ge=1, le=200)


class ChoosePathAction(BaseModel):
    kind: Literal["choose_path"]
    target: ElementTarget
    path: list[str] = Field(min_length=1, max_length=20)
    operation: Literal["select", "check", "uncheck", "expand"] = "select"
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=60.0)


class SetDateTimeAction(BaseModel):
    kind: Literal["set_datetime"]
    target: ElementTarget
    value: str
    end_value: str | None = None
    picker: Literal["auto", "date", "time", "datetime", "range"] = "auto"
    timezone: str | None = None

    @field_validator("value", "end_value")
    @classmethod
    def validate_iso_value(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.replace("Z", "+00:00")
        try:
            if "T" in candidate or " " in candidate:
                datetime.fromisoformat(candidate)
            elif ":" in candidate:
                datetime.fromisoformat(f"1970-01-01T{candidate}")
            else:
                datetime.fromisoformat(candidate)
        except ValueError as error:
            raise ValueError(f"日期时间必须使用 ISO 格式：{value}") from error
        return value

    @model_validator(mode="after")
    def validate_range(self) -> SetDateTimeAction:
        if self.picker == "range" and self.end_value is None:
            raise ValueError("range picker 必须提供 end_value")
        return self


class UploadFilesAction(BaseModel):
    kind: Literal["upload_files"]
    target: ElementTarget
    file_refs: list[str] = Field(
        min_length=1,
        max_length=20,
        description=(
            "Spec-declared artifact names, optionally using the artifact:name prefix."
        ),
    )
    confirm: bool = False
    success_text: str | None = None
    require_queue_entry: bool = True
    timeout_seconds: float = Field(default=60.0, ge=1.0, le=300.0)


class SetContentEditableAction(BaseModel):
    kind: Literal["set_contenteditable"]
    target: ElementTarget
    content: str
    mode: Literal["replace", "append"] = "replace"


class SetRichTextAction(BaseModel):
    kind: Literal["set_rich_text"]
    target: ElementTarget
    content: str
    mode: Literal["text", "html"] = "text"


class ComposeChatAction(BaseModel):
    kind: Literal["compose_chat"]
    target: ElementTarget
    message: str


class SendChatAction(BaseModel):
    kind: Literal["send_chat"]
    composer: ElementTarget
    send_button: ElementTarget


class HoverAction(BaseModel):
    kind: Literal["hover"]
    target: ElementTarget


class ContextClickAction(BaseModel):
    kind: Literal["context_click"]
    target: ElementTarget


class DoubleClickAction(BaseModel):
    kind: Literal["double_click"]
    target: ElementTarget


class DragDropAction(BaseModel):
    kind: Literal["drag_drop"]
    source: ElementTarget
    target: ElementTarget
    position: Literal["before", "inside", "after", "center"] = "center"
    verify: bool = True


class GridCellAction(BaseModel):
    kind: Literal["grid_cell"]
    table: ElementTarget
    row_text: str | None = None
    row_key: str | None = None
    row_key_attribute: str = "data-row-key"
    column: str
    operation: Literal[
        "click",
        "double_click",
        "context_click",
        "hover",
        "set_text",
        "assert",
    ]
    value: str | None = None
    max_scrolls: int = Field(default=20, ge=0, le=200)

    @model_validator(mode="after")
    def require_value_for_text_or_assert(self) -> GridCellAction:
        if not self.row_text and not self.row_key:
            raise ValueError("grid_cell 必须提供 row_text 或 row_key")
        if self.operation in {"set_text", "assert"} and self.value is None:
            raise ValueError(f"grid_cell {self.operation} 必须提供 value")
        return self


class WaitAction(BaseModel):
    kind: Literal["wait"]
    seconds: float = Field(default=1.0, ge=0.1, le=10.0)


class ScreenshotAction(BaseModel):
    kind: Literal["screenshot"]
    label: str = "checkpoint"


class AssertAction(BaseModel):
    kind: Literal["assert"]
    condition: Literal[
        "text_visible",
        "text_any_visible",
        "text_not_visible",
        "url_contains",
        "title_contains",
        "element_visible",
        "element_not_visible",
        "value_equals",
        "checked",
        "not_checked",
        "selected",
        "not_selected",
        "enabled",
        "disabled",
        "attribute_equals",
        "count_equals",
        "order_equals",
        "layer_present",
        "layer_absent",
        "frame_present",
        "frame_absent",
        "upload_complete",
        "editor_content_equals",
        "table_cell_equals",
    ]
    expected: str
    target: ElementTarget | None = None
    attribute: str | None = None
    row_text: str | None = None
    row_key: str | None = None
    row_key_attribute: str = "data-row-key"
    column: str | None = None
    timeout_seconds: float = Field(default=10.0, ge=0.1, le=120.0)
    stable_for_ms: int = Field(default=0, ge=0, le=10000)

    @model_validator(mode="after")
    def validate_element_assertion(self) -> AssertAction:
        target_conditions = {
            "element_visible",
            "element_not_visible",
            "value_equals",
            "checked",
            "not_checked",
            "selected",
            "not_selected",
            "enabled",
            "disabled",
            "attribute_equals",
            "count_equals",
            "order_equals",
            "frame_present",
            "frame_absent",
            "upload_complete",
            "editor_content_equals",
            "table_cell_equals",
        }
        if self.condition in target_conditions and self.target is None:
            raise ValueError(f"{self.condition} 断言必须提供 target")
        if self.condition == "attribute_equals" and not self.attribute:
            raise ValueError("attribute_equals 断言必须提供 attribute")
        if self.condition == "table_cell_equals" and (
            not self.column or (not self.row_text and not self.row_key)
        ):
            raise ValueError(
                "table_cell_equals 必须提供 column 及 row_text/row_key"
            )
        return self


class ApiRequestAction(BaseModel):
    kind: Literal["api_request"]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    json_body: dict[str, Any] | list[Any] | None = None
    expected_status: int | None = Field(default=None, ge=100, le=599)
    body_contains: str | None = None


class VisualAssertAction(BaseModel):
    kind: Literal["visual_assert"]
    expectation: str
    verdict: Literal["passed", "failed"]
    evidence: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class FinishAction(BaseModel):
    kind: Literal["finish"]
    status: Literal["passed", "failed"]
    summary: str
    basis_observation_ids: list[int] = Field(
        default_factory=list,
        max_length=32,
        description="Successful assertion step indexes from this run that justify finish(passed).",
    )


AgentAction = Annotated[
    NavigateAction
    | ClickAction
    | TypeAction
    | SetTextAction
    | SetCheckedAction
    | SelectRadioAction
    | SelectOptionAction
    | StartOutboundCallAction
    | PressAction
    | KeyAction
    | SubmitAction
    | ScrollAction
    | ScrollUntilAction
    | ChoosePathAction
    | SetDateTimeAction
    | UploadFilesAction
    | SetContentEditableAction
    | SetRichTextAction
    | ComposeChatAction
    | SendChatAction
    | HoverAction
    | ContextClickAction
    | DoubleClickAction
    | DragDropAction
    | GridCellAction
    | WaitAction
    | ScreenshotAction
    | AssertAction
    | ApiRequestAction
    | VisualAssertAction
    | FinishAction,
    Field(discriminator="kind"),
]


class AgentDecision(BaseModel):
    """Structured model output; rationale is a concise decision summary, not chain-of-thought."""

    rationale: str = Field(
        description="Explain the observable reason for this action in at most two sentences."
    )
    action: AgentAction


class ElementSnapshot(BaseModel):
    mark_id: int
    tag: str
    role: str | None = None
    text: str = ""
    aria_label: str | None = None
    label: str | None = None
    placeholder: str | None = None
    name: str | None = None
    test_id: str | None = None
    title: str | None = None
    class_name: str | None = None
    value: str | None = None
    input_type: str | None = None
    checked: bool | None = None
    selected: bool | None = None
    expanded: bool | None = None
    disabled: bool = False
    readonly: bool = False
    focused: bool = False
    editable: bool = False
    hit_testable: bool = True
    aria_controls: str | None = None
    layer_id: str | None = None
    context: list[ContextStep] = Field(default_factory=list)
    bounds: dict[str, float]
    css_hint: str | None = None


class LayerSnapshot(BaseModel):
    id: str
    kind: Literal["dialog", "drawer", "listbox", "menu", "popover", "tooltip", "other"]
    text: str = ""
    z_index: int = 0
    topmost: bool = False
    css_hint: str | None = None
    context: list[ContextStep] = Field(default_factory=list)


class PageSnapshot(BaseModel):
    snapshot_id: str = Field(default_factory=lambda: uuid4().hex)
    url: str
    title: str
    viewport: dict[str, float]
    page_text: str
    elements: list[ElementSnapshot]
    layers: list[LayerSnapshot] = Field(default_factory=list)
    truncated: bool = False
    context_count: int = 1
    screenshot_path: Path | None = None
    marked_screenshot_path: Path | None = None

    def compact(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "viewport": self.viewport,
            "page_text": self.page_text,
            "layers": [layer.model_dump(exclude_none=True) for layer in self.layers],
            "truncated": self.truncated,
            "elements": [element.model_dump(exclude_none=True) for element in self.elements],
        }


class ElementSignature(BaseModel):
    tag: str
    role: str | None = None
    text: str = ""
    aria_label: str | None = None
    label: str | None = None
    placeholder: str | None = None
    name: str | None = None
    test_id: str | None = None
    title: str | None = None
    layer_id: str | None = None
    context: list[ContextStep] = Field(default_factory=list)
    input_type: str | None = None
    css_hint: str | None = None


class PageSignature(BaseModel):
    url: str | None = None
    origin: str | None = None
    route: str = "/"
    query: str = ""
    fragment: str = ""
    title: str = ""
    element_fingerprints: list[str] = Field(default_factory=list)
    layer_fingerprints: list[str] = Field(default_factory=list)
    truncated: bool = False


class ElementState(BaseModel):
    value: str | None = None
    text: str | None = None
    checked: bool | None = None
    selected: bool | None = None
    expanded: bool | None = None
    disabled: bool | None = None
    readonly: bool | None = None
    layer_id: str | None = None
    context: list[ContextStep] = Field(default_factory=list)


class ReplayStep(BaseModel):
    decision: AgentDecision
    page: PageSignature | None = None
    target: ElementSignature | None = None
    risk: Literal["read", "idempotent", "conditional", "external"] = "read"
    pre_state: ElementState | None = None
    post_state: ElementState | None = None


class ReplayTrace(BaseModel):
    version: int = Field(ge=1)
    key: str
    test_name: str
    created_at: datetime
    steps: list[ReplayStep]


class Observation(BaseModel):
    success: bool
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    screenshot_path: Path | None = None
    duration_ms: int = 0


class StepRecord(BaseModel):
    index: int
    started_at: datetime
    completed_at: datetime
    decision: AgentDecision
    observation: Observation
    page_url: str | None = None
    source: ActionSource = ActionSource.MODEL


class RunResult(BaseModel):
    run_id: str
    name: str
    goal: str
    status: RunStatus
    summary: str
    started_at: datetime
    completed_at: datetime
    steps: list[StepRecord]
    artifact_dir: Path
    model_calls: int = 0
    replay_hits: int = 0


class BatchCaseResult(BaseModel):
    index: int = Field(ge=1)
    source_path: Path
    name: str
    run_id: str | None = None
    status: RunStatus
    summary: str
    started_at: datetime
    completed_at: datetime
    duration_ms: int = Field(ge=0)
    artifact_dir: Path | None = None
    report_path: Path | None = None
    raw_result_path: Path | None = None
    model_calls: int = Field(default=0, ge=0)
    replay_hits: int = Field(default=0, ge=0)


class BatchRunResult(BaseModel):
    batch_id: str
    name: str
    status: RunStatus
    summary: str
    started_at: datetime
    completed_at: datetime
    artifact_dir: Path
    planned: int = Field(ge=1)
    executed: int = Field(ge=1)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    errors: int = Field(ge=0)
    skipped: int = Field(ge=0)
    model_calls: int = Field(default=0, ge=0)
    replay_hits: int = Field(default=0, ge=0)
    cases: list[BatchCaseResult] = Field(min_length=1)
