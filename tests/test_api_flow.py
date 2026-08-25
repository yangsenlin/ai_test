from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import requests

from test_agent.config import AgentSettings
from test_agent.config import TestSpec as AgentTestSpec
from test_agent.coverage import CoverageProjection
from test_agent.engine import AgentEngine
from test_agent.memory import InMemoryStore
from test_agent.schemas import (
    AgentDecision,
    ApiRequestAction,
    FinishAction,
    PageSnapshot,
    RunStatus,
    StepRecord,
)


class ApiBrain:
    def __init__(self) -> None:
        self._calls = 0

    def decide(
        self,
        spec: AgentTestSpec,
        snapshot: PageSnapshot | None,
        records: list[StepRecord],
        memories: list[str],
        step_index: int,
        variable_names: list[str],
        redact: Callable[[str], str],
        coverage: CoverageProjection,
    ) -> AgentDecision:
        del spec, snapshot, records, memories, step_index, variable_names, redact
        self._calls += 1
        if self._calls == 1:
            return AgentDecision(
                rationale="调用健康接口并执行状态码与正文断言。",
                action=ApiRequestAction(
                    kind="api_request",
                    method="GET",
                    url="/health",
                    expected_status=200,
                    body_contains="healthy",
                ),
            )
        return AgentDecision(
            rationale="API 确定性断言已经通过。",
            action=FinishAction(
                kind="finish",
                status="passed",
                summary="API 健康检查通过",
                basis_observation_ids=list(coverage.fresh_assertion_ids),
            ),
        )


def test_api_assertion_allows_successful_finish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_request(
        session: requests.Session,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> requests.Response:
        del session, method, url, kwargs
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"status":"healthy"}'
        response.headers["content-type"] = "application/json"
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=4,
    )
    spec = AgentTestSpec(
        name="api health",
        goal="验证健康接口",
        api_base_url="https://api.example.test",
    )

    result = AgentEngine(
        settings=settings,
        brain=ApiBrain(),
        memory=InMemoryStore(),
    ).run(spec)

    assert result.status == RunStatus.PASSED
    assert result.summary == "API 健康检查通过"
    assert len(result.steps) == 2
