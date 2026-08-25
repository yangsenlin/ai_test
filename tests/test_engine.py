from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image

from test_agent.config import AgentSettings
from test_agent.config import TestSpec as AgentTestSpec
from test_agent.coverage import CoverageProjection
from test_agent.engine import AgentEngine
from test_agent.memory import InMemoryStore
from test_agent.schemas import (
    ActionSource,
    AgentDecision,
    AssertAction,
    ClickAction,
    ElementSnapshot,
    ElementTarget,
    FinishAction,
    PageSnapshot,
    RunStatus,
    StepRecord,
    TypeAction,
)
from test_agent.trajectory import InMemoryTrajectoryStore, trajectory_key


def _passed_finish(coverage: CoverageProjection, summary: str) -> FinishAction:
    return FinishAction(
        kind="finish",
        status="passed",
        summary=summary,
        basis_observation_ids=list(coverage.fresh_assertion_ids),
    )


class ScriptedBrain:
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
                rationale="页面显示 Welcome，先做确定性文本断言。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        return AgentDecision(
            rationale="显式断言已经通过，结束测试。",
            action=_passed_finish(coverage, "登录结果符合预期"),
        )


class HealingBrain:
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
                rationale="先尝试 DOM 中的第一个候选按钮。",
                action=ClickAction(
                    kind="click",
                    target=ElementTarget(mark_id=0),
                ),
            )
        if self._calls == 2:
            return AgentDecision(
                rationale="第一个定位失败，改用最新快照中的替代标记。",
                action=ClickAction(
                    kind="click",
                    target=ElementTarget(mark_id=1),
                ),
            )
        if self._calls == 3:
            return AgentDecision(
                rationale="替代定位成功，验证结果文本。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        return AgentDecision(
            rationale="断言通过，结束测试。",
            action=_passed_finish(coverage, "自愈后测试通过"),
        )


class FailingBrain:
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
        del spec, snapshot, records, memories, step_index, variable_names, redact, coverage
        raise ValueError("provider returned malformed tool arguments")


class NeverCallBrain:
    def __init__(self) -> None:
        self.calls = 0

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
        del spec, snapshot, records, memories, step_index, variable_names, redact, coverage
        self.calls += 1
        raise AssertionError("轨迹完整命中时不应调用模型")


class ClickThenAssertBrain:
    def __init__(self) -> None:
        self.calls = 0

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
        self.calls += 1
        if self.calls == 1:
            return AgentDecision(
                rationale="点击唯一的呼叫按钮。",
                action=ClickAction(
                    kind="click",
                    target=ElementTarget(mark_id=5),
                ),
            )
        if self.calls == 2:
            return AgentDecision(
                rationale="验证呼叫后的状态。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        return AgentDecision(
            rationale="确定性断言已经通过。",
            action=_passed_finish(coverage, "点击流程通过"),
        )


class AssertThenClickFinishBrain:
    def __init__(self) -> None:
        self.calls = 0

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
        self.calls += 1
        if self.calls == 1:
            return AgentDecision(
                rationale="先验证旧状态。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        if self.calls == 2:
            return AgentDecision(
                rationale="断言后执行一次状态改变。",
                action=ClickAction(
                    kind="click",
                    target=ElementTarget(mark_id=5),
                ),
            )
        return AgentDecision(
            rationale="尝试使用过期断言结束。",
            action=FinishAction(
                kind="finish",
                status="passed",
                summary="不应通过",
                basis_observation_ids=[
                    item.observation_id for item in coverage.successful_assertions
                ],
            ),
        )


class AssertionFinishBrain:
    def __init__(self) -> None:
        self.calls = 0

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
        self.calls += 1
        if self.calls == 1:
            return AgentDecision(
                rationale="回放动作失败后重新验证当前状态。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        return AgentDecision(
            rationale="恢复后的确定性断言已通过。",
            action=_passed_finish(coverage, "回放失败后恢复成功"),
        )


class FailedRunBrain:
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
        del spec, snapshot, records, memories, step_index, variable_names, redact, coverage
        return AgentDecision(
            rationale="明确结束为失败。",
            action=FinishAction(
                kind="finish",
                status="failed",
                summary="故意失败",
            ),
        )


class SafePrefixBrain:
    def __init__(self, *, include_fields: bool) -> None:
        self.include_fields = include_fields
        self.calls = 0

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
        self.calls += 1
        offset = 0
        if self.include_fields:
            if self.calls == 1:
                return AgentDecision(
                    rationale="幂等填写用户名。",
                    action=TypeAction(
                        kind="type",
                        target=ElementTarget(css="#username"),
                        text="{{username}}",
                    ),
                )
            if self.calls == 2:
                return AgentDecision(
                    rationale="幂等填写密码。",
                    action=TypeAction(
                        kind="type",
                        target=ElementTarget(css="#password"),
                        text="{{password}}",
                    ),
                )
            offset = 2
        if self.calls == offset + 1:
            return AgentDecision(
                rationale="执行不可自动回放的登录点击。",
                action=ClickAction(
                    kind="click",
                    target=ElementTarget(css="#login"),
                ),
            )
        if self.calls == offset + 2:
            return AgentDecision(
                rationale="验证登录结果。",
                action=AssertAction(
                    kind="assert",
                    condition="text_visible",
                    expected="Welcome",
                ),
            )
        return AgentDecision(
            rationale="断言已通过。",
            action=_passed_finish(coverage, "安全前缀回放成功"),
        )


class FakeBrowser:
    def __init__(self) -> None:
        self._url = "about:blank"
        self.closed = False

    @property
    def current_url(self) -> str:
        return self._url

    def start(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def navigate(self, url: str) -> dict[str, Any]:
        self._url = url
        return {"url": url, "title": "Demo"}

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        return PageSnapshot(
            url=self._url,
            title="Demo",
            viewport={"width": 320, "height": 240},
            page_text="Welcome",
            elements=[],
        )

    def save_screenshot(
        self,
        path: Path,
        sensitive_values: list[str] | None = None,
    ) -> None:
        del sensitive_values
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (320, 240), "white").save(path)

    def click(self, target: ElementTarget) -> dict[str, Any]:
        return {"target": target.model_dump()}

    def type_text(
        self,
        target: ElementTarget,
        text: str,
        clear_first: bool,
    ) -> dict[str, Any]:
        return {"characters": len(text), "clear_first": clear_first}

    def press(self, key: str) -> dict[str, Any]:
        return {"key": key}

    def scroll(self, direction: str, amount: int) -> dict[str, Any]:
        return {"direction": direction, "amount": amount}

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
        del (
            target,
            attribute,
            row_text,
            row_key,
            row_key_attribute,
            column,
            timeout_seconds,
            stable_for_ms,
        )
        if condition != "text_visible" or expected_value != "Welcome":
            raise AssertionError("unexpected assertion")
        return {"condition": condition, "expected": expected_value}


class SelfHealingBrowser(FakeBrowser):
    def click(self, target: ElementTarget) -> dict[str, Any]:
        if target.mark_id == 0:
            raise RuntimeError("stale element")
        return {"mark_id": target.mark_id}


class FormPrefixBrowser(FakeBrowser):
    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        return PageSnapshot(
            url=self._url,
            title="Demo",
            viewport={"width": 320, "height": 240},
            page_text="Welcome",
            elements=[
                ElementSnapshot(
                    mark_id=1,
                    tag="input",
                    name="username",
                    bounds={"x": 10, "y": 10, "width": 100, "height": 20},
                    css_hint="#username",
                ),
                ElementSnapshot(
                    mark_id=2,
                    tag="input",
                    name="password",
                    input_type="password",
                    bounds={"x": 10, "y": 40, "width": 100, "height": 20},
                    css_hint="#password",
                ),
                ElementSnapshot(
                    mark_id=3,
                    tag="button",
                    text="登录",
                    bounds={"x": 10, "y": 70, "width": 100, "height": 20},
                    css_hint="#login",
                ),
            ],
        )


class TitleBrowser(FakeBrowser):
    def __init__(self, title: str) -> None:
        super().__init__()
        self.title = title

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        return PageSnapshot(
            url=self._url,
            title=self.title,
            viewport={"width": 320, "height": 240},
            page_text="Welcome",
            elements=[],
        )


class StableButtonBrowser(FakeBrowser):
    def __init__(self, *, fail_click: bool) -> None:
        super().__init__()
        self.fail_click = fail_click
        self.click_calls = 0

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        del max_elements, sensitive_values
        return PageSnapshot(
            url=self._url,
            title="Demo",
            viewport={"width": 320, "height": 240},
            page_text="Welcome",
            elements=[
                ElementSnapshot(
                    mark_id=5,
                    tag="button",
                    role="button",
                    text="拨打",
                    aria_label="拨打电话",
                    bounds={"x": 20, "y": 20, "width": 80, "height": 30},
                    css_hint="#call",
                )
            ],
        )

    def click(self, target: ElementTarget) -> dict[str, Any]:
        self.click_calls += 1
        if self.fail_click:
            raise RuntimeError("副作用按钮执行失败")
        return {"mark_id": target.mark_id}


def test_engine_runs_assertion_then_finish_and_writes_reports(tmp_path: Path) -> None:
    browser = FakeBrowser()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=5,
    )
    spec = AgentTestSpec(
        name="demo login",
        goal="确认登录后显示 Welcome",
        start_url="https://example.test/login",
    )
    engine = AgentEngine(
        settings=settings,
        brain=ScriptedBrain(),
        browser_factory=lambda _: browser,
        memory=InMemoryStore(),
    )

    result = engine.run(spec)

    assert result.status == RunStatus.PASSED
    assert result.summary == "登录结果符合预期"
    assert len(result.steps) == 3
    finish = result.steps[-1].decision.action
    assert isinstance(finish, FinishAction)
    assert finish.basis_observation_ids == [1]
    assert browser.closed
    assert (result.artifact_dir / "run.json").exists()
    assert (result.artifact_dir / "report.html").exists()
    assert list((result.artifact_dir / "allure-results").glob("*-result.json"))


def test_engine_reperceives_and_uses_alternative_locator_after_failure(
    tmp_path: Path,
) -> None:
    browser = SelfHealingBrowser()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=6,
        max_consecutive_failures=3,
    )
    engine = AgentEngine(
        settings=settings,
        brain=HealingBrain(),
        browser_factory=lambda _: browser,
        memory=InMemoryStore(),
    )

    result = engine.run(
        AgentTestSpec(
            name="self healing",
            goal="点击按钮并验证 Welcome",
            start_url="https://example.test",
        )
    )

    assert result.status == RunStatus.PASSED
    assert result.steps[1].observation.success is False
    assert result.steps[2].observation.success is True
    assert result.summary == "自愈后测试通过"


def test_finish_requires_assertion_after_latest_side_effect(tmp_path: Path) -> None:
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=5,
        max_consecutive_failures=1,
    )
    result = AgentEngine(
        settings=settings,
        brain=AssertThenClickFinishBrain(),
        browser_factory=lambda _: StableButtonBrowser(fail_click=False),
        memory=InMemoryStore(),
    ).run(
        AgentTestSpec(
            name="fresh assertion",
            goal="副作用后必须重新断言",
            start_url="https://example.test",
        )
    )

    assert result.status == RunStatus.FAILED
    assert "必须先有成功" in result.summary


def test_engine_reports_underlying_model_error(tmp_path: Path) -> None:
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        decision_retries=0,
    )
    engine = AgentEngine(
        settings=settings,
        brain=FailingBrain(),
        browser_factory=lambda _: FakeBrowser(),
        memory=InMemoryStore(),
    )

    result = engine.run(
        AgentTestSpec(
            name="model failure",
            goal="触发模型错误",
            start_url="https://example.test",
        )
    )

    assert result.status == RunStatus.ERROR
    assert result.model_calls == 1
    assert "模型决策失败，重试已耗尽" in result.summary
    assert "ValueError: provider returned malformed tool arguments" in result.summary


def test_second_run_replays_success_trace_without_model_calls(
    tmp_path: Path,
) -> None:
    store = InMemoryTrajectoryStore()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=5,
    )
    spec = AgentTestSpec(
        name="replay login",
        goal="确认登录后显示 Welcome",
        start_url="https://example.test/login",
    )

    learned = AgentEngine(
        settings=settings,
        brain=ScriptedBrain(),
        browser_factory=lambda _: FakeBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    replay_brain = NeverCallBrain()
    replayed = AgentEngine(
        settings=settings,
        brain=replay_brain,
        browser_factory=lambda _: FakeBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)

    assert learned.status == RunStatus.PASSED
    assert learned.model_calls == 2
    assert store.load(trajectory_key(spec)) is not None
    assert replayed.status == RunStatus.PASSED
    assert replayed.model_calls == 0
    assert replayed.replay_hits == 2
    assert replay_brain.calls == 0
    assert [record.source for record in replayed.steps] == [
        ActionSource.SYSTEM,
        ActionSource.REPLAY,
        ActionSource.REPLAY,
    ]
    report = (replayed.artifact_dir / "report.html").read_text(encoding="utf-8")
    assert "2 次轨迹命中" in report
    assert ">replay<" in report


def test_page_drift_falls_back_to_model_and_refreshes_trace(
    tmp_path: Path,
) -> None:
    store = InMemoryTrajectoryStore()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=5,
    )
    spec = AgentTestSpec(
        name="drifting page",
        goal="确认页面显示 Welcome",
        start_url="https://example.test/home",
    )
    AgentEngine(
        settings=settings,
        brain=ScriptedBrain(),
        browser_factory=lambda _: TitleBrowser("旧版页面"),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)

    drift_brain = ScriptedBrain()
    refreshed = AgentEngine(
        settings=settings,
        brain=drift_brain,
        browser_factory=lambda _: TitleBrowser("新版页面"),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    updated_trace = store.load(trajectory_key(spec))

    assert refreshed.status == RunStatus.PASSED
    assert refreshed.replay_hits == 0
    assert refreshed.model_calls == 2
    assert updated_trace is not None
    assert updated_trace.steps[0].page is not None
    assert updated_trace.steps[0].page.title == "新版页面"

    replay_brain = NeverCallBrain()
    replayed = AgentEngine(
        settings=settings,
        brain=replay_brain,
        browser_factory=lambda _: TitleBrowser("新版页面"),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    assert replayed.status == RunStatus.PASSED
    assert replayed.replay_hits == 2
    assert replay_brain.calls == 0


def test_unknown_side_effect_click_is_not_stored_or_replayed(
    tmp_path: Path,
) -> None:
    store = InMemoryTrajectoryStore()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=6,
        max_consecutive_failures=1,
    )
    spec = AgentTestSpec(
        name="single side effect",
        goal="只点击一次副作用按钮并验证结果",
        start_url="https://example.test/home",
    )
    learned = AgentEngine(
        settings=settings,
        brain=ClickThenAssertBrain(),
        browser_factory=lambda _: StableButtonBrowser(fail_click=False),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    assert learned.status == RunStatus.PASSED
    assert store.load(trajectory_key(spec)) is None

    failing_browser = StableButtonBrowser(fail_click=True)
    fallback_brain = AssertionFinishBrain()
    result = AgentEngine(
        settings=settings,
        brain=fallback_brain,
        browser_factory=lambda _: failing_browser,
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)

    assert result.status == RunStatus.PASSED
    assert failing_browser.click_calls == 0
    assert fallback_brain.calls == 2
    assert result.steps[1].source == ActionSource.MODEL


def test_failed_fresh_run_does_not_overwrite_success_trace(
    tmp_path: Path,
) -> None:
    store = InMemoryTrajectoryStore()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=5,
    )
    spec = AgentTestSpec(
        name="preserve trace",
        goal="失败运行不能污染轨迹",
        start_url="https://example.test",
    )
    AgentEngine(
        settings=settings,
        brain=ScriptedBrain(),
        browser_factory=lambda _: FakeBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    key = trajectory_key(spec)
    before = store.load(key)

    failed = AgentEngine(
        settings=settings,
        brain=FailedRunBrain(),
        browser_factory=lambda _: FakeBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec, fresh=True)

    assert failed.status == RunStatus.FAILED
    assert failed.replay_hits == 0
    assert failed.model_calls == 1
    assert store.load(key) == before


def test_safe_prefix_is_replayed_before_unsafe_model_action(
    tmp_path: Path,
) -> None:
    store = InMemoryTrajectoryStore()
    settings = AgentSettings(
        artifact_dir=tmp_path / "artifacts",
        memory_path=tmp_path / "memory",
        max_steps=8,
        trajectory_min_steps=2,
    )
    spec = AgentTestSpec(
        name="safe prefix",
        goal="填写凭据、登录并验证",
        start_url="https://example.test/login",
        variables={"username": "alice", "password": "secret"},
    )
    first = AgentEngine(
        settings=settings,
        brain=SafePrefixBrain(include_fields=True),
        browser_factory=lambda _: FormPrefixBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)
    trace = store.load(trajectory_key(spec))
    fallback = SafePrefixBrain(include_fields=False)
    second = AgentEngine(
        settings=settings,
        brain=fallback,
        browser_factory=lambda _: FormPrefixBrowser(),
        memory=InMemoryStore(),
        trajectory_store=store,
    ).run(spec)

    assert first.status == RunStatus.PASSED
    assert trace is not None
    assert len(trace.steps) == 2
    assert second.status == RunStatus.PASSED
    assert second.replay_hits == 2
    assert second.model_calls == 3
    assert fallback.calls == 3
