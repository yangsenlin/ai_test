from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from test_agent.config import AgentSettings
from test_agent.config import TestSpec as AgentTestSpec
from test_agent.schemas import (
    AssertAction,
    ChoosePathAction,
    ClickAction,
    ComposeChatAction,
    DragDropAction,
    ElementTarget,
    GridCellAction,
    HoverAction,
    ScrollUntilAction,
    SelectOptionAction,
    SendChatAction,
    SetCheckedAction,
    SetDateTimeAction,
    SetRichTextAction,
    SetTextAction,
    StartOutboundCallAction,
    SubmitAction,
    TypeAction,
    UploadFilesAction,
)
from test_agent.tools import AgentTools, SecretResolver


class SelectBrowser:
    current_url = "https://example.test/home"

    def __init__(self) -> None:
        self.arguments: tuple[Any, ...] | None = None

    def select_option(
        self,
        target: ElementTarget,
        option_text: str | None,
        option_value: str | None,
        option_index: int,
        keep_existing: bool,
        mode: str,
        search_text: str | None,
        confirm: bool,
        adapter: str,
        max_scrolls: int,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        self.arguments = (
            target,
            option_text,
            option_value,
            option_index,
            keep_existing,
            mode,
            search_text,
            confirm,
            adapter,
            max_scrolls,
            timeout_seconds,
        )
        return {"selected": "1007"}


class OutboundBrowser:
    current_url = "https://example.test/home"

    def __init__(self) -> None:
        self.calls = 0
        self.generic_clicks = 0

    def type_text(
        self,
        target: ElementTarget,
        text: str,
        clear_first: bool,
    ) -> dict[str, Any]:
        del target, clear_first
        return {"characters": len(text)}

    def set_text(
        self,
        target: ElementTarget,
        text: str,
        mode: str,
        commit: str,
    ) -> dict[str, Any]:
        del target
        return {
            "characters": len(text),
            "mode": mode,
            "commit": commit,
        }

    def click(self, target: ElementTarget) -> dict[str, Any]:
        del target
        self.generic_clicks += 1
        return {"clicked": True}

    def start_outbound_call(self, target: ElementTarget) -> dict[str, Any]:
        del target
        self.calls += 1
        return {"click_count": 1}


def test_element_target_requires_a_locator() -> None:
    with pytest.raises(ValidationError):
        ElementTarget()


def test_element_assertion_requires_target() -> None:
    with pytest.raises(ValidationError):
        AssertAction(
            kind="assert",
            condition="element_visible",
            expected="login button",
        )


def test_text_any_visible_accepts_pipe_separated_states_without_target() -> None:
    action = AssertAction(
        kind="assert",
        condition="text_any_visible",
        expected="外呼响铃|外呼通话",
        timeout_seconds=15,
    )

    assert action.target is None
    assert action.expected == "外呼响铃|外呼通话"


def test_table_cell_assertion_requires_business_coordinates() -> None:
    with pytest.raises(ValidationError):
        AssertAction(
            kind="assert",
            condition="table_cell_equals",
            expected="启用",
            target=ElementTarget(css=".table"),
        )


def test_select_option_defaults_to_first_option_and_keeps_existing() -> None:
    action = SelectOptionAction(
        kind="select_option",
        target=ElementTarget(mark_id=43),
    )

    assert action.option_index == 0
    assert action.keep_existing is True
    assert action.timeout_seconds == 15.0


def test_datetime_range_requires_iso_end_value() -> None:
    with pytest.raises(ValidationError):
        SetDateTimeAction(
            kind="set_datetime",
            target=ElementTarget(label="时间范围"),
            value="2026-08-24",
            picker="range",
        )

    with pytest.raises(ValidationError):
        SetDateTimeAction(
            kind="set_datetime",
            target=ElementTarget(label="预约时间"),
            value="明天下午三点",
        )


def test_agent_tools_dispatches_select_option(tmp_path: Path) -> None:
    browser = SelectBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="select",
            goal="选择绑定电话",
            start_url="https://example.test",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )
    action = SelectOptionAction(
        kind="select_option",
        target=ElementTarget(mark_id=43),
        option_index=0,
        keep_existing=True,
        timeout_seconds=20,
    )

    observation = tools.execute(action, step_index=1)

    assert observation.success is True
    assert observation.data["selected"] == "1007"
    assert browser.arguments == (
        action.target,
        None,
        None,
        0,
        True,
        "replace",
        None,
        False,
        "auto",
        12,
        20.0,
    )


def test_agent_tools_allows_only_one_outbound_attempt(tmp_path: Path) -> None:
    browser = OutboundBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="outbound",
            goal="只允许一次外呼",
            start_url="https://example.test",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )
    action = StartOutboundCallAction(
        kind="start_outbound_call",
        target=ElementTarget(placeholder="输入电话号码外呼"),
    )

    first = tools.execute(action, step_index=1)
    second = tools.execute(action, step_index=2)

    assert first.success is True
    assert second.success is False
    assert "禁止重复点击呼叫按钮" in second.message
    assert browser.calls == 1


def test_agent_tools_rejects_generic_click_after_callee_is_filled(
    tmp_path: Path,
) -> None:
    browser = OutboundBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="outbound click policy",
            goal="填写号码后使用专用外呼动作",
            start_url="https://example.test",
            variables={"callee_phone": "00000000000"},
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )

    typed = tools.execute(
        TypeAction(
            kind="type",
            target=ElementTarget(mark_id=1),
            text="{{callee_phone}}",
        ),
        step_index=1,
    )
    clicked = tools.execute(
        ClickAction(kind="click", target=ElementTarget(mark_id=2)),
        step_index=2,
    )

    assert typed.success is True
    assert clicked.success is False
    assert "必须使用 start_outbound_call" in clicked.message
    assert browser.generic_clicks == 0


class UploadBrowser:
    current_url = "https://example.test/home"

    def __init__(self) -> None:
        self.paths: list[Path] = []

    def upload_files(
        self,
        target: ElementTarget,
        paths: list[Path],
        confirm: bool,
        success_text: str | None,
        require_queue_entry: bool,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        del target, confirm, success_text, require_queue_entry, timeout_seconds
        self.paths = paths
        return {"count": len(paths)}


def test_upload_files_only_accepts_declared_artifact_refs(tmp_path: Path) -> None:
    upload = tmp_path / "fixture.txt"
    upload.write_text("fixture", encoding="utf-8")
    browser = UploadBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="upload",
            goal="上传声明的夹具",
            start_url="https://example.test",
            artifacts={"fixture": upload},
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )

    allowed = tools.execute(
        UploadFilesAction(
            kind="upload_files",
            target=ElementTarget(css='input[type="file"]'),
            file_refs=["artifact:fixture"],
        ),
        step_index=1,
    )
    denied = tools.execute(
        UploadFilesAction(
            kind="upload_files",
            target=ElementTarget(css='input[type="file"]'),
            file_refs=["not-declared"],
        ),
        step_index=2,
    )

    assert allowed.success is True
    assert browser.paths == [upload.resolve()]
    assert denied.success is False
    assert "未声明的上传文件引用" in denied.message


def test_set_text_tracks_outbound_number_without_name_guessing_click(
    tmp_path: Path,
) -> None:
    browser = OutboundBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="outbound set text",
            goal="填写号码后使用专用外呼动作",
            start_url="https://example.test",
            variables={"callee_phone": "00000000000"},
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )

    typed = tools.execute(
        SetTextAction(
            kind="set_text",
            target=ElementTarget(placeholder="输入电话号码外呼"),
            text="{{callee_phone}}",
        ),
        step_index=1,
    )
    clicked = tools.execute(
        ClickAction(kind="click", target=ElementTarget(text="外呼")),
        step_index=2,
    )

    assert typed.success is True
    assert clicked.success is False
    assert browser.generic_clicks == 0


class FormBrowser:
    current_url = "https://example.test/form"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def set_checked(
        self,
        target: ElementTarget,
        checked: bool,
    ) -> dict[str, Any]:
        self.calls.append(("set_checked", checked))
        return {"checked": checked, "target": target.model_dump()}

    def choose_path(
        self,
        target: ElementTarget,
        path: list[str],
        operation: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        del target, timeout_seconds
        self.calls.append(("choose_path", (path, operation)))
        return {"path": path}

    def set_datetime(
        self,
        target: ElementTarget,
        value: str,
        end_value: str | None,
        picker: str,
        timezone: str | None,
    ) -> dict[str, Any]:
        del target, timezone
        self.calls.append(("set_datetime", (value, end_value, picker)))
        return {"value": value}

    def scroll_until(
        self,
        target: ElementTarget,
        container: ElementTarget | None,
        direction: str,
        amount: int,
        max_steps: int,
    ) -> dict[str, Any]:
        del target, container
        self.calls.append(("scroll_until", (direction, amount, max_steps)))
        return {"found": True}

    def submit(
        self,
        target: ElementTarget,
        method: str,
    ) -> dict[str, Any]:
        del target
        self.calls.append(("submit", method))
        return {"method": method}


def test_agent_tools_dispatches_form_tree_picker_actions(tmp_path: Path) -> None:
    browser = FormBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="forms",
            goal="设置表单、树、日期并滚动",
            start_url="https://example.test/form",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )
    actions = [
        SetCheckedAction(
            kind="set_checked",
            target=ElementTarget(role="switch"),
            checked=True,
        ),
        ChoosePathAction(
            kind="choose_path",
            target=ElementTarget(label="部门"),
            path=["总部", "研发中心"],
        ),
        SetDateTimeAction(
            kind="set_datetime",
            target=ElementTarget(label="预约时间"),
            value="2026-08-24T18:30:00+08:00",
            picker="datetime",
        ),
        ScrollUntilAction(
            kind="scroll_until",
            target=ElementTarget(text="第 500 项"),
            container=ElementTarget(css=".virtual-list"),
        ),
        SubmitAction(
            kind="submit",
            target=ElementTarget(text="保存"),
        ),
    ]

    observations = [
        tools.execute(action, step_index=index)
        for index, action in enumerate(actions, start=1)
    ]

    assert all(observation.success for observation in observations)
    assert [name for name, _ in browser.calls] == [
        "set_checked",
        "choose_path",
        "set_datetime",
        "scroll_until",
        "submit",
    ]


class ChatBrowser:
    current_url = "https://example.test/chat"

    def __init__(self) -> None:
        self.composed = 0
        self.sent = 0
        self.clicks = 0

    def compose_chat(
        self,
        target: ElementTarget,
        message: str,
    ) -> dict[str, Any]:
        del target
        self.composed += 1
        return {"characters": len(message)}

    def send_chat(
        self,
        composer: ElementTarget,
        send_button: ElementTarget,
    ) -> dict[str, Any]:
        del composer, send_button
        self.sent += 1
        return {"click_count": 1}

    def click(self, target: ElementTarget) -> dict[str, Any]:
        del target
        self.clicks += 1
        return {"clicked": True}

    def set_rich_text(
        self,
        target: ElementTarget,
        content: str,
        mode: str,
    ) -> dict[str, Any]:
        del target, content, mode
        return {"written": True}


def test_chat_requires_compose_and_allows_only_one_send(tmp_path: Path) -> None:
    browser = ChatBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="chat",
            goal="发送一次聊天消息",
            start_url="https://example.test/chat",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )
    send = SendChatAction(
        kind="send_chat",
        composer=ElementTarget(css=".composer"),
        send_button=ElementTarget(text="发送"),
    )

    before_compose = tools.execute(send, step_index=1)
    composed = tools.execute(
        ComposeChatAction(
            kind="compose_chat",
            target=ElementTarget(css=".composer"),
            message="测试消息",
        ),
        step_index=2,
    )
    generic_click = tools.execute(
        ClickAction(kind="click", target=ElementTarget(text="发送")),
        step_index=3,
    )
    first_send = tools.execute(send, step_index=4)
    second_send = tools.execute(send, step_index=5)

    assert before_compose.success is False
    assert composed.success is True
    assert generic_click.success is False
    assert first_send.success is True
    assert second_send.success is False
    assert browser.sent == 1
    assert browser.clicks == 0


def test_rich_text_rejects_active_html(tmp_path: Path) -> None:
    browser = ChatBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="editor",
            goal="安全写入富文本",
            start_url="https://example.test/chat",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )

    observation = tools.execute(
        SetRichTextAction(
            kind="set_rich_text",
            target=ElementTarget(css=".editor"),
            content='<img src="x" onerror="alert(1)">',
            mode="html",
        ),
        step_index=1,
    )

    assert observation.success is False
    assert "脚本或事件处理器" in observation.message


class GridBrowser:
    current_url = "https://example.test/grid"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def grid_cell(
        self,
        table: ElementTarget,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str,
        operation: str,
        value: str | None,
        max_scrolls: int,
    ) -> dict[str, Any]:
        del table
        self.calls.append(
            (
                "grid_cell",
                (
                    row_text,
                    row_key,
                    row_key_attribute,
                    column,
                    operation,
                    value,
                    max_scrolls,
                ),
            )
        )
        return {"row_key": row_key}

    def hover(self, target: ElementTarget) -> dict[str, Any]:
        del target
        self.calls.append(("hover", True))
        return {"hovered": True}

    def drag_drop(
        self,
        source: ElementTarget,
        target: ElementTarget,
        position: str,
        verify: bool,
    ) -> dict[str, Any]:
        del source, target
        self.calls.append(("drag_drop", (position, verify)))
        return {"changed": True}


def test_grid_and_gesture_actions_dispatch_semantically(tmp_path: Path) -> None:
    browser = GridBrowser()
    tools = AgentTools(
        AgentSettings(_env_file=None),
        AgentTestSpec(
            name="grid",
            goal="操作业务表格并重排",
            start_url="https://example.test/grid",
        ),
        browser,  # type: ignore[arg-type]
        tmp_path,
    )
    actions = [
        GridCellAction(
            kind="grid_cell",
            table=ElementTarget(css=".ant-table"),
            row_key="customer-42",
            column="状态",
            operation="assert",
            value="启用",
        ),
        HoverAction(
            kind="hover",
            target=ElementTarget(text="更多"),
        ),
        DragDropAction(
            kind="drag_drop",
            source=ElementTarget(text="第二项"),
            target=ElementTarget(text="第一项"),
            position="before",
        ),
    ]

    observations = [
        tools.execute(action, step_index=index)
        for index, action in enumerate(actions, start=1)
    ]

    assert all(observation.success for observation in observations)
    assert [name for name, _ in browser.calls] == [
        "grid_cell",
        "hover",
        "drag_drop",
    ]


def test_grid_cell_requires_business_row_identity() -> None:
    with pytest.raises(ValidationError):
        GridCellAction(
            kind="grid_cell",
            table=ElementTarget(css=".table"),
            column="状态",
            operation="click",
        )


def test_secret_resolver_supports_nested_placeholders_and_redaction() -> None:
    resolver = SecretResolver({"token": "sensitive-token", "user": "alice"})

    resolved = resolver.resolve(
        {
            "Authorization": "Bearer {{ token }}",
            "body": ["{{user}}", "constant"],
        }
    )

    assert resolved["Authorization"] == "Bearer sensitive-token"
    assert resolved["body"] == ["alice", "constant"]
    assert resolver.redact("token=sensitive-token user=alice") == (
        "token=[REDACTED] user=[REDACTED]"
    )
