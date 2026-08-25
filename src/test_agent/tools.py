"""Validated action tools used by the model-directed loop."""

from __future__ import annotations

import re
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

from test_agent.browser import BrowserController
from test_agent.config import AgentSettings, TestSpec, is_url_allowed
from test_agent.schemas import (
    AgentAction,
    ApiRequestAction,
    AssertAction,
    ChoosePathAction,
    ClickAction,
    ComposeChatAction,
    ContextClickAction,
    DoubleClickAction,
    DragDropAction,
    FinishAction,
    GridCellAction,
    HoverAction,
    KeyAction,
    NavigateAction,
    Observation,
    PressAction,
    ScreenshotAction,
    ScrollAction,
    ScrollUntilAction,
    SelectOptionAction,
    SelectRadioAction,
    SendChatAction,
    SetCheckedAction,
    SetContentEditableAction,
    SetDateTimeAction,
    SetRichTextAction,
    SetTextAction,
    StartOutboundCallAction,
    SubmitAction,
    TypeAction,
    UploadFilesAction,
    VisualAssertAction,
    WaitAction,
)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_SAFE_LABEL_PATTERN = re.compile(r"[^A-Za-z0-9_-]+")
_DANGEROUS_HTML_PATTERN = re.compile(
    r"<\s*script\b|on[a-z]+\s*=|javascript\s*:|<\s*(?:iframe|object|embed)\b",
    re.IGNORECASE,
)


class SecretResolver:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    @property
    def names(self) -> list[str]:
        return sorted(self._values)

    @property
    def sensitive_values(self) -> list[str]:
        return [value for value in self._values.values() if value]

    def resolve(self, value: Any) -> Any:
        if isinstance(value, str):
            return _VARIABLE_PATTERN.sub(self._replace, value)
        if isinstance(value, dict):
            return {key: self.resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.resolve(item) for item in value]
        return value

    def redact(self, value: str) -> str:
        redacted = value
        for secret in sorted(
            (item for item in self._values.values() if item),
            key=len,
            reverse=True,
        ):
            redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    def redact_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {key: self.redact_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        return value

    def _replace(self, match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in self._values:
            raise ValueError(f"模型引用了未定义变量：{name}")
        return self._values[name]


class AgentTools:
    def __init__(
        self,
        settings: AgentSettings,
        spec: TestSpec,
        browser: BrowserController | None,
        run_dir: Path,
    ) -> None:
        self._settings = settings
        self._spec = spec
        self._browser = browser
        self._run_dir = run_dir
        self._allowed_hosts = spec.effective_allowed_hosts()
        self._variables = SecretResolver(spec.variables)
        self._last_allowed_browser_url: str | None = None
        self._outbound_call_attempted = False
        self._outbound_number_ready = False
        self._chat_composed = False
        self._chat_send_attempted = False
        self._http = requests.Session()
        self._http.headers.update({"User-Agent": "test-agent-system/0.1"})
        if browser is not None:
            configure = getattr(browser, "configure_allowed_hosts", None)
            if callable(configure):
                configure(self._allowed_hosts)

    @property
    def variable_names(self) -> list[str]:
        return [
            *self._variables.names,
            *(f"artifact:{name}" for name in sorted(self._spec.artifacts)),
        ]

    def redact(self, value: str) -> str:
        return self._variables.redact(value)

    def execute(self, action: AgentAction, step_index: int) -> Observation:
        started = time.perf_counter()
        try:
            uses_browser = self._browser is not None and not isinstance(
                action,
                (ApiRequestAction, FinishAction),
            )
            if uses_browser and not isinstance(action, NavigateAction):
                self.ensure_browser_location_allowed()
            data = self._execute(action, step_index)
            if uses_browser:
                self.ensure_browser_location_allowed()
            data = self._variables.redact_value(data)
            message = self._success_message(action)
            success = True
        except Exception as error:
            data = {"error_type": type(error).__name__}
            message = self.redact(str(error))
            success = False

        duration_ms = round((time.perf_counter() - started) * 1000)
        return Observation(
            success=success,
            message=message,
            data=data,
            duration_ms=duration_ms,
        )

    def ensure_browser_location_allowed(self) -> None:
        if self._browser is None:
            return
        current_url = self._browser.current_url
        if is_url_allowed(current_url, self._allowed_hosts):
            self._last_allowed_browser_url = current_url
            return

        recovery_url = self._last_allowed_browser_url or "about:blank"
        with suppress(Exception):
            self._browser.navigate(recovery_url)
        raise PermissionError(
            f"浏览器进入未授权地址，已停止读取该页面并尝试恢复：{current_url}"
        )

    def _execute(self, action: AgentAction, step_index: int) -> dict[str, Any]:
        if isinstance(action, NavigateAction):
            browser = self._require_browser()
            action_url = str(self._variables.resolve(action.url))
            destination = urljoin(browser.current_url, action_url)
            self._validate_url(destination)
            result = browser.navigate(destination)
            return result
        if isinstance(action, ClickAction):
            if self._outbound_number_ready:
                raise PermissionError(
                    "外呼号码已经填写；必须使用 start_outbound_call，"
                    "禁止用通用 click 猜测或重复点击电话图标"
                )
            if self._chat_composed:
                raise PermissionError(
                    "聊天消息已经填写；必须使用 send_chat，"
                    "禁止用通用 click 猜测发送按钮"
                )
            return self._require_browser().click(action.target)
        if isinstance(action, TypeAction):
            text = str(self._variables.resolve(action.text))
            result = self._require_browser().type_text(
                action.target,
                text,
                action.clear_first,
            )
            self._track_outbound_text(action.text)
            return result
        if isinstance(action, SetTextAction):
            text = str(self._variables.resolve(action.text))
            result = self._require_browser().set_text(
                action.target,
                text,
                action.mode,
                action.commit,
            )
            self._track_outbound_text(action.text)
            return result
        if isinstance(action, SetCheckedAction):
            return self._require_browser().set_checked(
                action.target,
                action.checked,
            )
        if isinstance(action, SelectRadioAction):
            return self._require_browser().select_radio(action.target)
        if isinstance(action, SelectOptionAction):
            option_text = (
                str(self._variables.resolve(action.option_text))
                if action.option_text is not None
                else None
            )
            return self._require_browser().select_option(
                action.target,
                option_text,
                (
                    str(self._variables.resolve(action.option_value))
                    if action.option_value is not None
                    else None
                ),
                action.option_index,
                action.keep_existing,
                action.mode,
                (
                    str(self._variables.resolve(action.search_text))
                    if action.search_text is not None
                    else None
                ),
                action.confirm,
                action.adapter,
                action.max_scrolls,
                action.timeout_seconds,
            )
        if isinstance(action, StartOutboundCallAction):
            if self._outbound_call_attempted:
                raise PermissionError("本次测试已经尝试过外呼，禁止重复点击呼叫按钮")
            self._outbound_call_attempted = True
            return self._require_browser().start_outbound_call(action.target)
        if isinstance(action, PressAction):
            return self._require_browser().press(action.key)
        if isinstance(action, KeyAction):
            return self._require_browser().key(
                action.target,
                action.key,
                list(action.modifiers),
                action.repeat,
            )
        if isinstance(action, SubmitAction):
            return self._require_browser().submit(
                action.target,
                action.method,
            )
        if isinstance(action, ScrollAction):
            return self._require_browser().scroll(action.direction, action.amount)
        if isinstance(action, ScrollUntilAction):
            return self._require_browser().scroll_until(
                action.target,
                action.container,
                action.direction,
                action.amount,
                action.max_steps,
            )
        if isinstance(action, ChoosePathAction):
            return self._require_browser().choose_path(
                action.target,
                [str(self._variables.resolve(item)) for item in action.path],
                action.operation,
                action.timeout_seconds,
            )
        if isinstance(action, SetDateTimeAction):
            return self._require_browser().set_datetime(
                action.target,
                str(self._variables.resolve(action.value)),
                (
                    str(self._variables.resolve(action.end_value))
                    if action.end_value is not None
                    else None
                ),
                action.picker,
                action.timezone,
            )
        if isinstance(action, UploadFilesAction):
            paths = self._resolve_artifact_paths(action.file_refs)
            return self._require_browser().upload_files(
                action.target,
                paths,
                action.confirm,
                (
                    str(self._variables.resolve(action.success_text))
                    if action.success_text is not None
                    else None
                ),
                action.require_queue_entry,
                action.timeout_seconds,
            )
        if isinstance(action, SetContentEditableAction):
            return self._require_browser().set_contenteditable(
                action.target,
                str(self._variables.resolve(action.content)),
                action.mode,
            )
        if isinstance(action, SetRichTextAction):
            content = str(self._variables.resolve(action.content))
            if action.mode == "html" and _DANGEROUS_HTML_PATTERN.search(content):
                raise PermissionError("富文本 HTML 包含脚本或事件处理器，已拒绝写入")
            return self._require_browser().set_rich_text(
                action.target,
                content,
                action.mode,
            )
        if isinstance(action, ComposeChatAction):
            message = str(self._variables.resolve(action.message))
            result = self._require_browser().compose_chat(
                action.target,
                message,
            )
            self._chat_composed = True
            return result
        if isinstance(action, SendChatAction):
            if self._chat_send_attempted:
                raise PermissionError("本次测试已经发送过聊天消息，禁止重复发送")
            if not self._chat_composed:
                raise PermissionError("发送聊天消息前必须先使用 compose_chat 填写内容")
            self._chat_send_attempted = True
            return self._require_browser().send_chat(
                action.composer,
                action.send_button,
            )
        if isinstance(action, HoverAction):
            return self._require_browser().hover(action.target)
        if isinstance(action, ContextClickAction):
            return self._require_browser().context_click(action.target)
        if isinstance(action, DoubleClickAction):
            return self._require_browser().double_click(action.target)
        if isinstance(action, DragDropAction):
            return self._require_browser().drag_drop(
                action.source,
                action.target,
                action.position,
                action.verify,
            )
        if isinstance(action, GridCellAction):
            return self._require_browser().grid_cell(
                action.table,
                (
                    str(self._variables.resolve(action.row_text))
                    if action.row_text is not None
                    else None
                ),
                (
                    str(self._variables.resolve(action.row_key))
                    if action.row_key is not None
                    else None
                ),
                action.row_key_attribute,
                str(self._variables.resolve(action.column)),
                action.operation,
                (
                    str(self._variables.resolve(action.value))
                    if action.value is not None
                    else None
                ),
                action.max_scrolls,
            )
        if isinstance(action, WaitAction):
            time.sleep(action.seconds)
            return {"seconds": action.seconds}
        if isinstance(action, ScreenshotAction):
            label = _SAFE_LABEL_PATTERN.sub("-", action.label).strip("-") or "checkpoint"
            path = (
                self._run_dir
                / "screenshots"
                / f"step-{step_index:03d}-{label[:50]}.png"
            )
            self._require_browser().save_screenshot(
                path,
                self._variables.sensitive_values,
            )
            return {"path": str(path)}
        if isinstance(action, AssertAction):
            expected = str(self._variables.resolve(action.expected))
            return self._require_browser().assert_condition(
                action.condition,
                expected,
                action.target,
                action.attribute,
                (
                    str(self._variables.resolve(action.row_text))
                    if action.row_text is not None
                    else None
                ),
                (
                    str(self._variables.resolve(action.row_key))
                    if action.row_key is not None
                    else None
                ),
                action.row_key_attribute,
                (
                    str(self._variables.resolve(action.column))
                    if action.column is not None
                    else None
                ),
                action.timeout_seconds,
                action.stable_for_ms,
            )
        if isinstance(action, ApiRequestAction):
            return self._execute_api_request(action)
        if isinstance(action, VisualAssertAction):
            self._require_browser()
            if not self._spec.allow_visual_assertions:
                raise PermissionError("测试规格已禁用视觉断言")
            if action.verdict != "passed":
                raise AssertionError(
                    f"视觉断言失败：{action.expectation}；证据：{action.evidence}"
                )
            if action.confidence < 0.8:
                raise AssertionError(
                    f"视觉断言置信度不足：{action.confidence:.2f} < 0.80"
                )
            return {
                "expectation": action.expectation,
                "evidence": action.evidence,
                "confidence": action.confidence,
            }
        if isinstance(action, FinishAction):
            return {"status": action.status, "summary": action.summary}
        raise TypeError(f"不支持的动作类型：{type(action).__name__}")

    def _execute_api_request(self, action: ApiRequestAction) -> dict[str, Any]:
        base_url = str(self._spec.api_base_url or self._spec.start_url or "")
        action_url = str(self._variables.resolve(action.url))
        url = urljoin(base_url, action_url)
        self._validate_url(url)
        headers = self._variables.resolve(action.headers)
        query = self._variables.resolve(action.query)
        json_body = self._variables.resolve(action.json_body)

        response = self._http.request(
            method=action.method,
            url=url,
            headers=headers,
            params=query,
            json=json_body,
            timeout=self._settings.api_timeout_seconds,
            allow_redirects=False,
        )
        body_preview = response.text[:4000]
        if action.expected_status is not None and response.status_code != action.expected_status:
            raise AssertionError(
                f"API 状态码断言失败：期望 {action.expected_status}，"
                f"实际 {response.status_code}；响应：{body_preview[:500]}"
            )
        expected_body = (
            str(self._variables.resolve(action.body_contains))
            if action.body_contains is not None
            else None
        )
        if expected_body is not None and expected_body not in response.text:
            raise AssertionError(f"API 响应不包含预期文本：{expected_body!r}")

        return {
            "method": action.method,
            "url": self.redact(url),
            "status_code": response.status_code,
            "content_type": response.headers.get("content-type", ""),
            "body_preview": self.redact(body_preview),
        }

    def _validate_url(self, url: str) -> None:
        if not is_url_allowed(url, self._allowed_hosts):
            raise PermissionError(
                f"URL 不在测试规格的 allowed_hosts 范围内：{url}"
            )

    def _track_outbound_text(self, template: str) -> None:
        variable_names = {
            match.group(1) for match in _VARIABLE_PATTERN.finditer(template)
        }
        if "callee_phone" in variable_names:
            self._outbound_number_ready = True

    def _resolve_artifact_paths(self, references: list[str]) -> list[Path]:
        paths: list[Path] = []
        for reference in references:
            artifact_name = (
                reference.removeprefix("artifact:")
                if reference.startswith("artifact:")
                else reference
            )
            if artifact_name not in self._spec.artifacts:
                raise PermissionError(f"未声明的上传文件引用：{reference}")
            path = (
                self._spec.artifacts[artifact_name].expanduser().resolve(strict=True)
            )
            if not path.is_file():
                raise ValueError(f"上传文件引用不是普通文件：{reference}")
            if path.stat().st_size > self._settings.upload_max_bytes:
                raise ValueError(
                    f"上传文件超过大小上限 {self._settings.upload_max_bytes} 字节："
                    f"{reference}"
                )
            paths.append(path)
        return paths

    def _require_browser(self) -> BrowserController:
        if self._browser is None:
            raise RuntimeError("当前是 API-only 测试，浏览器动作不可用")
        return self._browser

    @staticmethod
    def _success_message(action: AgentAction) -> str:
        return f"{action.kind} 执行成功"
