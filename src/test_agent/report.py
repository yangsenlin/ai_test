"""JSON, standalone HTML, and Allure-compatible result generation."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment

from test_agent.schemas import BatchCaseResult, BatchRunResult, RunResult, RunStatus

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

_BATCH_REPORT_TEMPLATE = """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ result.name }} · Batch Report</title>
  <style>
    :root { color-scheme: light dark; font-family: Inter, system-ui, sans-serif; }
    body { max-width: 1200px; margin: 0 auto; padding: 32px 20px; line-height: 1.55; }
    header { display: flex; justify-content: space-between; gap: 24px; align-items: start; }
    .status { padding: 6px 12px; border-radius: 999px; font-weight: 700; }
    .passed { background: #d7f7df; color: #12612a; }
    .failed, .error { background: #ffe0e0; color: #8b1a1a; }
    .meta { color: #68707a; }
    .metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
      gap: 12px; margin: 24px 0; }
    .metric { border: 1px solid #ccd2da; border-radius: 10px; padding: 12px; }
    .metric strong { display: block; font-size: 1.5rem; }
    table { width: 100%; border-collapse: collapse; }
    th, td { border-bottom: 1px solid #ccd2da; padding: 12px 8px; text-align: left;
      vertical-align: top; }
    code { background: rgba(127,127,127,.12); border-radius: 6px; padding: 2px 5px; }
    a { color: #0969da; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>{{ result.name }}</h1>
      <p>{{ result.summary }}</p>
      <p class="meta">{{ result.started_at }} → {{ result.completed_at }} ·
        {{ result.duration_ms }}ms</p>
    </div>
    <span class="status {{ result.status }}">{{ result.status|upper }}</span>
  </header>
  <section class="metrics">
    <div class="metric"><span>计划</span><strong>{{ result.planned }}</strong></div>
    <div class="metric"><span>通过</span><strong>{{ result.passed }}</strong></div>
    <div class="metric"><span>失败</span><strong>{{ result.failed }}</strong></div>
    <div class="metric"><span>错误</span><strong>{{ result.errors }}</strong></div>
    <div class="metric"><span>跳过</span><strong>{{ result.skipped }}</strong></div>
    <div class="metric"><span>模型调用</span><strong>{{ result.model_calls }}</strong></div>
    <div class="metric"><span>轨迹命中</span><strong>{{ result.replay_hits }}</strong></div>
  </section>
  <h2>用例结果</h2>
  <table>
    <thead>
      <tr><th>#</th><th>用例</th><th>状态</th><th>结论</th><th>耗时</th><th>报告</th></tr>
    </thead>
    <tbody>
    {% for case in result.cases %}
      <tr>
        <td>{{ case.index }}</td>
        <td><strong>{{ case.name }}</strong><br><code>{{ case.source_path }}</code></td>
        <td><span class="status {{ case.status }}">{{ case.status|upper }}</span></td>
        <td>{{ case.summary }}<br><span class="meta">{{ case.model_calls }} 次模型调用 ·
          {{ case.replay_hits }} 次轨迹命中</span></td>
        <td>{{ case.duration_ms }}ms</td>
        <td>
          {% if case.report_path %}<a href="{{ case.report_path }}">HTML</a>{% endif %}
          {% if case.raw_result_path %} · <a href="{{ case.raw_result_path }}">JSON</a>{% endif %}
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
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


class BatchReportWriter:
    """Write suite-level JSON/HTML and merge per-case Allure results."""

    def write(self, result: BatchRunResult) -> Path:
        result.artifact_dir.mkdir(parents=True, exist_ok=True)
        payload = result.model_dump(mode="json")

        json_path = result.artifact_dir / "batch.json"
        json_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        view = self._build_view(result)
        environment = Environment(autoescape=True)
        html = environment.from_string(_BATCH_REPORT_TEMPLATE).render(result=view)
        html_path = result.artifact_dir / "report.html"
        html_path.write_text(html, encoding="utf-8")

        self._merge_allure_results(result)
        return html_path

    @staticmethod
    def _build_view(result: BatchRunResult) -> dict[str, Any]:
        return {
            "name": result.name,
            "status": result.status.value,
            "summary": result.summary,
            "started_at": result.started_at.isoformat(),
            "completed_at": result.completed_at.isoformat(),
            "duration_ms": max(
                0,
                round(
                    (result.completed_at - result.started_at).total_seconds() * 1000
                ),
            ),
            "planned": result.planned,
            "passed": result.passed,
            "failed": result.failed,
            "errors": result.errors,
            "skipped": result.skipped,
            "model_calls": result.model_calls,
            "replay_hits": result.replay_hits,
            "cases": [
                BatchReportWriter._case_view(case, result.artifact_dir)
                for case in result.cases
            ],
        }

    @staticmethod
    def _case_view(case: BatchCaseResult, artifact_dir: Path) -> dict[str, Any]:
        return {
            "index": case.index,
            "source_path": case.source_path.as_posix(),
            "name": case.name,
            "status": case.status.value,
            "summary": case.summary,
            "duration_ms": case.duration_ms,
            "model_calls": case.model_calls,
            "replay_hits": case.replay_hits,
            "report_path": _relative_link(case.report_path, artifact_dir),
            "raw_result_path": _relative_link(case.raw_result_path, artifact_dir),
        }

    @staticmethod
    def _merge_allure_results(result: BatchRunResult) -> None:
        aggregate_dir = result.artifact_dir / "allure-results"
        aggregate_dir.mkdir(parents=True, exist_ok=True)
        for case in result.cases:
            copied_result = False
            if case.artifact_dir is not None:
                source_dir = case.artifact_dir / "allure-results"
                if source_dir.is_dir():
                    for source in source_dir.iterdir():
                        if not source.is_file():
                            continue
                        is_result = source.name.endswith("-result.json")
                        destination = aggregate_dir / source.name
                        if destination.exists():
                            if source.read_bytes() == destination.read_bytes():
                                copied_result = copied_result or is_result
                                continue
                            raise RuntimeError(
                                f"Allure 聚合文件名冲突：{source.name}"
                            )
                        shutil.copy2(source, destination)
                        if is_result:
                            copied_result = True
            if not copied_result:
                BatchReportWriter._write_synthetic_allure_result(
                    aggregate_dir,
                    result.name,
                    case,
                )

    @staticmethod
    def _write_synthetic_allure_result(
        allure_dir: Path,
        batch_name: str,
        case: BatchCaseResult,
    ) -> None:
        result_uuid = str(uuid.uuid4())
        if case.status == RunStatus.PASSED:
            allure_status = "passed"
        elif case.status == RunStatus.FAILED:
            allure_status = "failed"
        else:
            allure_status = "broken"
        payload = {
            "uuid": result_uuid,
            "historyId": case.name,
            "name": case.name,
            "fullName": f"test-agent::{case.name}",
            "status": allure_status,
            "statusDetails": {"message": case.summary},
            "stage": "finished",
            "steps": [],
            "attachments": [],
            "labels": [
                {"name": "framework", "value": "test-agent-system"},
                {"name": "suite", "value": "AI Agent Tests"},
                {"name": "parentSuite", "value": batch_name},
            ],
            "start": _epoch_millis(case.started_at.isoformat()),
            "stop": _epoch_millis(case.completed_at.isoformat()),
        }
        (allure_dir / f"{result_uuid}-result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _relative_link(path: Path | None, base_dir: Path) -> str | None:
    if path is None or not path.exists():
        return None
    try:
        return Path(os.path.relpath(path, start=base_dir)).as_posix()
    except ValueError:
        return path.resolve().as_uri()


def _epoch_millis(iso_datetime: str) -> int:
    return round(datetime.fromisoformat(iso_datetime).timestamp() * 1000)
