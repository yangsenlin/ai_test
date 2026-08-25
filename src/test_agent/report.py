"""JSON, standalone HTML, and Allure-compatible result generation."""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment

from test_agent.schemas import RunResult, RunStatus

_REPORT_TEMPLATE = """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ result.name }} · Test Agent Report</title>
  <style>
    :root { color-scheme: light dark; font-family: Inter, system-ui, sans-serif; }
    body { max-width: 1100px; margin: 0 auto; padding: 32px 20px; line-height: 1.55; }
    header { display: flex; justify-content: space-between; gap: 24px; align-items: start; }
    .status { padding: 6px 12px; border-radius: 999px; font-weight: 700; }
    .passed { background: #d7f7df; color: #12612a; }
    .failed, .error { background: #ffe0e0; color: #8b1a1a; }
    .meta { color: #68707a; }
    .step { border: 1px solid #ccd2da; border-radius: 12px; padding: 16px; margin: 16px 0; }
    .step h3 { margin: 0 0 8px; display: flex; justify-content: space-between; }
    .ok { color: #1a7f37; } .bad { color: #cf222e; }
    .source { padding: 2px 7px; border-radius: 999px; background: rgba(127,127,127,.15); }
    .source.replay { background: #ddf4ff; color: #0969da; }
    .source.model { background: #fff8c5; color: #7d4e00; }
    code, pre { background: rgba(127,127,127,.12); border-radius: 6px; }
    code { padding: 2px 5px; }
    pre { padding: 12px; overflow: auto; white-space: pre-wrap; }
    img { max-width: 100%; border: 1px solid #ccd2da; border-radius: 8px; margin-top: 10px; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>{{ result.name }}</h1>
      <p>{{ result.goal }}</p>
      <p class="meta">{{ result.started_at }} → {{ result.completed_at }} ·
        {{ result.steps|length }} steps · {{ result.model_calls }} 次模型调用 ·
        {{ result.replay_hits }} 次轨迹命中</p>
    </div>
    <span class="status {{ result.status }}">{{ result.status|upper }}</span>
  </header>
  <h2>结论</h2>
  <p>{{ result.summary }}</p>
  <h2>执行轨迹</h2>
  {% for step in result.steps %}
  <section class="step">
    <h3>
      <span>#{{ step.index }} · <code>{{ step.action.kind }}</code> ·
        <span class="source {{ step.source }}">{{ step.source }}</span></span>
      <span class="{{ 'ok' if step.success else 'bad' }}">
        {{ '成功' if step.success else '失败' }} · {{ step.duration_ms }}ms
      </span>
    </h3>
    <p><strong>决策摘要：</strong>{{ step.rationale }}</p>
    <p><strong>观察：</strong>{{ step.message }}</p>
    <details>
      <summary>动作参数与观察数据</summary>
      <pre>{{ step.details }}</pre>
    </details>
    {% if step.screenshot %}
      <a href="{{ step.screenshot }}"><img src="{{ step.screenshot }}" alt="Step screenshot"></a>
    {% endif %}
  </section>
  {% endfor %}
</body>
</html>
"""


class ReportWriter:
    def write(
        self,
        result: RunResult,
        redact: Callable[[str], str] | None = None,
    ) -> Path:
        result.artifact_dir.mkdir(parents=True, exist_ok=True)
        redactor = redact or (lambda value: value)
        payload = self._redact_value(result.model_dump(mode="json"), redactor)

        json_path = result.artifact_dir / "run.json"
        json_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        view = self._build_view(payload, result.artifact_dir)
        environment = Environment(autoescape=True)
        html = environment.from_string(_REPORT_TEMPLATE).render(result=view)
        html_path = result.artifact_dir / "report.html"
        html_path.write_text(html, encoding="utf-8")

        self._write_allure(payload, result.artifact_dir)
        return html_path

    @staticmethod
    def _redact_value(value: Any, redact: Callable[[str], str]) -> Any:
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, dict):
            return {
                key: ReportWriter._redact_value(item, redact)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [ReportWriter._redact_value(item, redact) for item in value]
        return value

    @staticmethod
    def _build_view(payload: dict[str, Any], artifact_dir: Path) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        for record in payload["steps"]:
            observation = record["observation"]
            decision = record["decision"]
            screenshot = observation.get("screenshot_path")
            relative_screenshot: str | None = None
            if screenshot:
                try:
                    relative_screenshot = Path(screenshot).relative_to(artifact_dir).as_posix()
                except ValueError:
                    relative_screenshot = Path(screenshot).as_posix()
            steps.append(
                {
                    "index": record["index"],
                    "source": record.get("source", "model"),
                    "action": decision["action"],
                    "rationale": decision["rationale"],
                    "success": observation["success"],
                    "message": observation["message"],
                    "duration_ms": observation["duration_ms"],
                    "details": json.dumps(
                        {
                            "action": decision["action"],
                            "data": observation["data"],
                            "page_url": record.get("page_url"),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    "screenshot": relative_screenshot,
                }
            )
        return {
            "name": payload["name"],
            "goal": payload["goal"],
            "status": payload["status"],
            "summary": payload["summary"],
            "started_at": payload["started_at"],
            "completed_at": payload["completed_at"],
            "model_calls": payload.get("model_calls", 0),
            "replay_hits": payload.get("replay_hits", 0),
            "steps": steps,
        }

    @staticmethod
    def _write_allure(payload: dict[str, Any], artifact_dir: Path) -> None:
        allure_dir = artifact_dir / "allure-results"
        allure_dir.mkdir(parents=True, exist_ok=True)
        result_uuid = str(uuid.uuid4())
        attachments: list[dict[str, str]] = []
        allure_steps: list[dict[str, Any]] = []

        for record in payload["steps"]:
            observation = record["observation"]
            step_attachments: list[dict[str, str]] = []
            screenshot = observation.get("screenshot_path")
            if screenshot and Path(screenshot).exists():
                source_name = f"{uuid.uuid4()}-attachment.png"
                shutil.copyfile(screenshot, allure_dir / source_name)
                attachment = {
                    "name": f"step-{record['index']}-screenshot",
                    "source": source_name,
                    "type": "image/png",
                }
                attachments.append(attachment)
                step_attachments.append(attachment)
            step_status = "passed" if observation["success"] else "failed"
            allure_steps.append(
                {
                    "name": (
                        f"#{record['index']} "
                        f"[{record.get('source', 'model')}] "
                        f"{record['decision']['action']['kind']}"
                    ),
                    "status": step_status,
                    "statusDetails": {"message": observation["message"]},
                    "stage": "finished",
                    "start": _epoch_millis(record["started_at"]),
                    "stop": _epoch_millis(record["completed_at"]),
                    "attachments": step_attachments,
                }
            )

        status = payload["status"]
        allure_status = "passed" if status == RunStatus.PASSED.value else "failed"
        allure_result = {
            "uuid": result_uuid,
            "historyId": payload["name"],
            "name": payload["name"],
            "fullName": f"test-agent::{payload['name']}",
            "status": allure_status,
            "statusDetails": {"message": payload["summary"]},
            "stage": "finished",
            "steps": allure_steps,
            "attachments": attachments,
            "labels": [
                {"name": "framework", "value": "test-agent-system"},
                {"name": "suite", "value": "AI Agent Tests"},
            ],
            "start": _epoch_millis(payload["started_at"]),
            "stop": _epoch_millis(payload["completed_at"]),
        }
        result_path = allure_dir / f"{result_uuid}-result.json"
        result_path.write_text(
            json.dumps(allure_result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _epoch_millis(iso_datetime: str) -> int:
    return round(datetime.fromisoformat(iso_datetime).timestamp() * 1000)
