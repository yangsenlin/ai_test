"""Sequential batch execution and deterministic test-spec discovery."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from test_agent.config import AgentSettings, TestSpec, load_test_spec
from test_agent.engine import AgentEngine
from test_agent.report import BatchReportWriter
from test_agent.schemas import BatchCaseResult, BatchRunResult, RunResult, RunStatus

EngineFactory = Callable[[AgentSettings], AgentEngine]
ProgressCallback = Callable[[int, int, Path, BatchCaseResult], None]

_SPEC_SUFFIXES = {".yaml", ".yml"}
_SAFE_LABEL_PATTERN = re.compile(r"[^A-Za-z0-9_-]+")
_MAX_ERROR_SUMMARY_LENGTH = 2000


def discover_spec_paths(
    inputs: Sequence[Path],
    *,
    recursive: bool = False,
) -> list[Path]:
    """Expand files and directories into a stable, deduplicated spec list."""

    discovered: dict[str, Path] = {}
    for input_path in inputs:
        path = input_path.expanduser().resolve()
        if not path.exists():
            raise ValueError(f"批量输入不存在：{input_path}")
        if path.is_file():
            if path.suffix.lower() not in _SPEC_SUFFIXES:
                raise ValueError(f"测试规格必须是 .yaml 或 .yml：{input_path}")
            discovered.setdefault(_path_identity(path), path)
            continue
        if not path.is_dir():
            raise ValueError(f"批量输入不是文件或目录：{input_path}")

        candidates = path.rglob("*") if recursive else path.iterdir()
        for candidate in candidates:
            if candidate.is_file() and candidate.suffix.lower() in _SPEC_SUFFIXES:
                resolved = candidate.resolve()
                discovered.setdefault(_path_identity(resolved), resolved)

    if not discovered:
        mode = "递归" if recursive else "当前层级"
        raise ValueError(f"批量输入中没有可执行的 YAML 测试规格（扫描模式：{mode}）")
    return sorted(discovered.values(), key=lambda item: item.as_posix().casefold())


def execute_batch(
    settings: AgentSettings,
    spec_paths: Sequence[Path],
    *,
    name: str = "test-agent-batch",
    fresh: bool = False,
    fail_fast: bool = False,
    engine_factory: EngineFactory = AgentEngine,
    reporter: BatchReportWriter | None = None,
    progress: ProgressCallback | None = None,
) -> BatchRunResult:
    """Run isolated test objectives sequentially and write aggregate reports."""

    if not spec_paths:
        raise ValueError("批量执行至少需要一个测试规格")

    started_at = datetime.now(UTC)
    batch_id = _new_batch_id(name, started_at)
    artifact_dir = settings.artifact_dir / batch_id
    cases: list[BatchCaseResult] = []
    planned = len(spec_paths)

    for index, source_path in enumerate(spec_paths, start=1):
        case_started_at = datetime.now(UTC)
        spec: TestSpec | None = None
        try:
            spec = load_test_spec(source_path)
            run_result = engine_factory(settings).run(spec, fresh=fresh)
            case = _case_from_run(index, source_path, run_result)
        except Exception as error:
            case_completed_at = datetime.now(UTC)
            case = BatchCaseResult(
                index=index,
                source_path=source_path,
                name=spec.name if spec is not None else source_path.stem,
                status=RunStatus.ERROR,
                summary=_redacted_error_summary(error, spec),
                started_at=case_started_at,
                completed_at=case_completed_at,
                duration_ms=_duration_ms(case_started_at, case_completed_at),
            )
        cases.append(case)
        if progress is not None:
            progress(index, planned, source_path, case)
        if fail_fast and case.status != RunStatus.PASSED:
            break

    completed_at = datetime.now(UTC)
    result = _build_batch_result(
        batch_id=batch_id,
        name=name,
        artifact_dir=artifact_dir,
        started_at=started_at,
        completed_at=completed_at,
        planned=planned,
        cases=cases,
    )
    (reporter or BatchReportWriter()).write(result)
    return result


def _case_from_run(
    index: int,
    source_path: Path,
    result: RunResult,
) -> BatchCaseResult:
    return BatchCaseResult(
        index=index,
        source_path=source_path,
        name=result.name,
        run_id=result.run_id,
        status=result.status,
        summary=result.summary,
        started_at=result.started_at,
        completed_at=result.completed_at,
        duration_ms=_duration_ms(result.started_at, result.completed_at),
        artifact_dir=result.artifact_dir,
        report_path=result.artifact_dir / "report.html",
        raw_result_path=result.artifact_dir / "run.json",
        model_calls=result.model_calls,
        replay_hits=result.replay_hits,
    )


def _build_batch_result(
    *,
    batch_id: str,
    name: str,
    artifact_dir: Path,
    started_at: datetime,
    completed_at: datetime,
    planned: int,
    cases: list[BatchCaseResult],
) -> BatchRunResult:
    passed = sum(case.status == RunStatus.PASSED for case in cases)
    failed = sum(case.status == RunStatus.FAILED for case in cases)
    errors = sum(case.status == RunStatus.ERROR for case in cases)
    executed = len(cases)
    skipped = planned - executed
    if errors:
        status = RunStatus.ERROR
    elif failed or skipped:
        status = RunStatus.FAILED
    else:
        status = RunStatus.PASSED
    summary = (
        f"{executed}/{planned} 个用例已执行：{passed} 通过，"
        f"{failed} 失败，{errors} 错误，{skipped} 跳过"
    )
    return BatchRunResult(
        batch_id=batch_id,
        name=name,
        status=status,
        summary=summary,
        started_at=started_at,
        completed_at=completed_at,
        artifact_dir=artifact_dir,
        planned=planned,
        executed=executed,
        passed=passed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        model_calls=sum(case.model_calls for case in cases),
        replay_hits=sum(case.replay_hits for case in cases),
        cases=cases,
    )


def _redacted_error_summary(error: Exception, spec: TestSpec | None) -> str:
    summary = f"{type(error).__name__}: {error}"
    if spec is not None:
        for secret in sorted(
            (value for value in spec.variables.values() if value),
            key=len,
            reverse=True,
        ):
            summary = summary.replace(secret, "[REDACTED]")
    return summary[:_MAX_ERROR_SUMMARY_LENGTH]


def _duration_ms(started_at: datetime, completed_at: datetime) -> int:
    return max(0, round((completed_at - started_at).total_seconds() * 1000))


def _path_identity(path: Path) -> str:
    return str(path).casefold()


def _new_batch_id(name: str, started_at: datetime) -> str:
    safe_name = _SAFE_LABEL_PATTERN.sub("-", name).strip("-")[:48] or "batch"
    timestamp = started_at.strftime("%Y%m%d-%H%M%S")
    return f"batch-{timestamp}-{safe_name}-{uuid.uuid4().hex[:8]}"
