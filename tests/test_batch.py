import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from test_agent.batch import discover_spec_paths, execute_batch
from test_agent.cli import app
from test_agent.config import AgentSettings
from test_agent.report import BatchReportWriter
from test_agent.schemas import (
    BatchCaseResult,
    BatchRunResult,
    RunResult,
    RunStatus,
)


class FakeEngine:
    def __init__(
        self,
        status: RunStatus,
        artifact_dir: Path,
        calls: list[str],
    ) -> None:
        self._status = status
        self._artifact_dir = artifact_dir
        self._calls = calls

    def run(self, spec: Any, *, fresh: bool = False) -> RunResult:
        self._calls.append(f"{spec.name}:{fresh}")
        started_at = datetime.now(UTC)
        completed_at = started_at + timedelta(milliseconds=25)
        return RunResult(
            run_id=f"run-{len(self._calls)}",
            name=spec.name,
            goal=spec.goal,
            status=self._status,
            summary=f"{spec.name}-{self._status.value}",
            started_at=started_at,
            completed_at=completed_at,
            steps=[],
            artifact_dir=self._artifact_dir / f"run-{len(self._calls)}",
            model_calls=2,
            replay_hits=1,
        )


class CapturingReporter:
    def __init__(self) -> None:
        self.result: BatchRunResult | None = None

    def write(self, result: BatchRunResult) -> Path:
        self.result = result
        return result.artifact_dir / "report.html"


def _write_spec(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""
name: {name}
goal: verify {name}
api_base_url: https://api.example.test
""".strip(),
        encoding="utf-8",
    )


def _case(
    *,
    index: int,
    name: str,
    status: RunStatus,
    artifact_dir: Path | None,
) -> BatchCaseResult:
    started_at = datetime(2026, 8, 25, 3, 0, tzinfo=UTC)
    completed_at = started_at + timedelta(seconds=index)
    return BatchCaseResult(
        index=index,
        source_path=Path(f"examples/{name}.yaml"),
        name=name,
        run_id=f"run-{index}" if artifact_dir else None,
        status=status,
        summary=f"{name} summary",
        started_at=started_at,
        completed_at=completed_at,
        duration_ms=index * 1000,
        artifact_dir=artifact_dir,
        report_path=artifact_dir / "report.html" if artifact_dir else None,
        raw_result_path=artifact_dir / "run.json" if artifact_dir else None,
        model_calls=index,
        replay_hits=index - 1,
    )


def test_discover_spec_paths_supports_directories_recursion_and_deduplication(
    tmp_path: Path,
) -> None:
    first = tmp_path / "a.yaml"
    second = tmp_path / "b.yml"
    nested = tmp_path / "nested" / "c.yaml"
    _write_spec(first, "a")
    _write_spec(second, "b")
    _write_spec(nested, "c")
    (tmp_path / "ignored.txt").write_text("ignored", encoding="utf-8")

    shallow = discover_spec_paths([tmp_path, first])
    recursive = discover_spec_paths([tmp_path], recursive=True)

    assert shallow == [first.resolve(), second.resolve()]
    assert recursive == [first.resolve(), second.resolve(), nested.resolve()]


def test_discover_spec_paths_rejects_empty_or_unsupported_inputs(
    tmp_path: Path,
) -> None:
    unsupported = tmp_path / "case.json"
    unsupported.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="没有可执行"):
        discover_spec_paths([tmp_path])
    with pytest.raises(ValueError, match=r"\.yaml"):
        discover_spec_paths([unsupported])


def test_execute_batch_continues_and_aggregates_case_results(tmp_path: Path) -> None:
    paths = [tmp_path / f"case-{index}.yaml" for index in range(1, 4)]
    for index, path in enumerate(paths, start=1):
        _write_spec(path, f"case-{index}")
    statuses = [RunStatus.PASSED, RunStatus.FAILED, RunStatus.PASSED]
    calls: list[str] = []
    reporter = CapturingReporter()

    def engine_factory(settings: AgentSettings) -> FakeEngine:
        del settings
        return FakeEngine(statuses[len(calls)], tmp_path, calls)

    result = execute_batch(
        AgentSettings(_env_file=None, artifact_dir=tmp_path),
        paths,
        fresh=True,
        engine_factory=engine_factory,  # type: ignore[arg-type]
        reporter=reporter,  # type: ignore[arg-type]
    )

    assert result.status == RunStatus.FAILED
    assert (result.planned, result.executed, result.skipped) == (3, 3, 0)
    assert (result.passed, result.failed, result.errors) == (2, 1, 0)
    assert result.model_calls == 6
    assert result.replay_hits == 3
    assert calls == ["case-1:True", "case-2:True", "case-3:True"]
    assert reporter.result == result


def test_execute_batch_fail_fast_stops_after_first_failure(tmp_path: Path) -> None:
    paths = [tmp_path / f"case-{index}.yaml" for index in range(1, 4)]
    for index, path in enumerate(paths, start=1):
        _write_spec(path, f"case-{index}")
    statuses = [RunStatus.PASSED, RunStatus.FAILED]
    calls: list[str] = []

    def engine_factory(settings: AgentSettings) -> FakeEngine:
        del settings
        return FakeEngine(statuses[len(calls)], tmp_path, calls)

    result = execute_batch(
        AgentSettings(_env_file=None, artifact_dir=tmp_path),
        paths,
        fail_fast=True,
        engine_factory=engine_factory,  # type: ignore[arg-type]
        reporter=CapturingReporter(),  # type: ignore[arg-type]
    )

    assert result.status == RunStatus.FAILED
    assert (result.executed, result.skipped) == (2, 1)
    assert len(calls) == 2


def test_execute_batch_redacts_loaded_spec_values_from_startup_errors(
    tmp_path: Path,
) -> None:
    spec_path = tmp_path / "secret.yaml"
    spec_path.write_text(
        """
name: secret-case
goal: verify startup handling
api_base_url: https://api.example.test
variables:
  password: private-value
""".strip(),
        encoding="utf-8",
    )

    def engine_factory(settings: AgentSettings) -> FakeEngine:
        del settings
        raise RuntimeError("provider rejected private-value")

    result = execute_batch(
        AgentSettings(_env_file=None, artifact_dir=tmp_path),
        [spec_path],
        engine_factory=engine_factory,  # type: ignore[arg-type]
        reporter=CapturingReporter(),  # type: ignore[arg-type]
    )

    assert result.status == RunStatus.ERROR
    assert "private-value" not in result.cases[0].summary
    assert "[REDACTED]" in result.cases[0].summary


def test_batch_report_writer_writes_summary_and_aggregates_allure(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run-pass"
    allure_dir = run_dir / "allure-results"
    allure_dir.mkdir(parents=True)
    (run_dir / "report.html").write_text("case report", encoding="utf-8")
    (run_dir / "run.json").write_text("{}", encoding="utf-8")
    (allure_dir / "known-result.json").write_text(
        json.dumps({"uuid": "known", "status": "passed"}),
        encoding="utf-8",
    )
    (allure_dir / "known-attachment.png").write_bytes(b"png")

    started_at = datetime(2026, 8, 25, 3, 0, tzinfo=UTC)
    batch_dir = tmp_path / "batch"
    result = BatchRunResult(
        batch_id="batch-1",
        name="regression",
        status=RunStatus.ERROR,
        summary="2/2 个用例已执行：1 通过，0 失败，1 错误，0 跳过",
        started_at=started_at,
        completed_at=started_at + timedelta(seconds=3),
        artifact_dir=batch_dir,
        planned=2,
        executed=2,
        passed=1,
        failed=0,
        errors=1,
        skipped=0,
        model_calls=3,
        replay_hits=1,
        cases=[
            _case(
                index=1,
                name="passing",
                status=RunStatus.PASSED,
                artifact_dir=run_dir,
            ),
            _case(
                index=2,
                name="startup-error",
                status=RunStatus.ERROR,
                artifact_dir=None,
            ),
        ],
    )

    html_path = BatchReportWriter().write(result)

    payload = json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))
    html = html_path.read_text(encoding="utf-8")
    aggregate_files = list((batch_dir / "allure-results").iterdir())
    synthetic_payloads = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in aggregate_files
        if path.name.endswith("-result.json") and path.name != "known-result.json"
    ]

    assert payload["passed"] == 1
    assert payload["errors"] == 1
    assert "regression" in html
    assert "../run-pass/report.html" in html
    assert (batch_dir / "allure-results" / "known-result.json").exists()
    assert (batch_dir / "allure-results" / "known-attachment.png").exists()
    assert len(synthetic_payloads) == 1
    assert synthetic_payloads[0]["status"] == "broken"


def test_batch_cli_returns_success_and_prints_aggregate_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec_path = tmp_path / "case.yaml"
    _write_spec(spec_path, "cli-case")
    started_at = datetime(2026, 8, 25, 3, 0, tzinfo=UTC)
    batch_dir = tmp_path / "batch-cli"
    case = _case(
        index=1,
        name="cli-case",
        status=RunStatus.PASSED,
        artifact_dir=tmp_path / "run-cli",
    )
    result = BatchRunResult(
        batch_id="batch-cli",
        name="cli-batch",
        status=RunStatus.PASSED,
        summary="1/1 个用例已执行：1 通过，0 失败，0 错误，0 跳过",
        started_at=started_at,
        completed_at=started_at + timedelta(seconds=1),
        artifact_dir=batch_dir,
        planned=1,
        executed=1,
        passed=1,
        failed=0,
        errors=0,
        skipped=0,
        model_calls=2,
        replay_hits=1,
        cases=[case],
    )

    monkeypatch.setattr(
        "test_agent.cli._settings_with_overrides",
        lambda headed, model: AgentSettings(_env_file=None, artifact_dir=tmp_path),
    )
    monkeypatch.setattr("test_agent.cli.execute_batch", lambda *args, **kwargs: result)

    invocation = CliRunner().invoke(
        app,
        ["batch", str(spec_path), "--name", "cli-batch"],
    )

    assert invocation.exit_code == 0
    assert "发现 1 个测试规格" in invocation.output
    assert "聚合报告" in invocation.output
    assert "Allure 结果" in invocation.output
