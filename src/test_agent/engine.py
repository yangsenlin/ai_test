"""LangGraph ReAct loop with self-healing retries and persistent memory."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from test_agent.browser import BrowserController, SeleniumBrowser
from test_agent.config import AgentSettings, TestSpec
from test_agent.memory import ChromaMemory, InMemoryStore, MemoryStore
from test_agent.model import AgentBrain, LangChainBrain
from test_agent.perception import Perception
from test_agent.report import ReportWriter
from test_agent.schemas import (
    ActionSource,
    AgentDecision,
    ApiRequestAction,
    AssertAction,
    FinishAction,
    NavigateAction,
    Observation,
    PageSnapshot,
    ReplayStep,
    RunResult,
    RunStatus,
    StepRecord,
    VisualAssertAction,
)
from test_agent.tools import AgentTools
from test_agent.trajectory import (
    FileTrajectoryStore,
    TrajectoryStore,
    build_replay_step,
    new_trace,
    observation_matches_post_state,
    rebind_replay_step,
    replay_risk,
    trajectory_key,
)

BrowserFactory = Callable[[AgentSettings], BrowserController]
_MAX_ERROR_SUMMARY_LENGTH = 2000


def _exception_summary(error: Exception) -> str:
    primary = str(error) or type(error).__name__
    root: BaseException = error
    seen: set[int] = set()
    while root.__cause__ is not None and id(root) not in seen:
        seen.add(id(root))
        root = root.__cause__
    if root is error:
        return primary[:_MAX_ERROR_SUMMARY_LENGTH]

    root_message = str(root) or type(root).__name__
    summary = f"{primary}；根因：{type(root).__name__}: {root_message}"
    return summary[:_MAX_ERROR_SUMMARY_LENGTH]


class RunState(TypedDict):
    spec: TestSpec
    run_dir: Path
    step_index: int
    records: list[StepRecord]
    snapshot: PageSnapshot | None
    memories: list[str]
    consecutive_failures: int
    status: RunStatus
    summary: str
    decision: NotRequired[AgentDecision]
    decision_source: ActionSource
    replay_steps: list[ReplayStep]
    replay_index: int
    replay_active: bool
    replay_hits: int
    model_calls: int
    learned_steps: list[ReplayStep]
    learning_closed: bool


class AgentEngine:
    def __init__(
        self,
        settings: AgentSettings | None = None,
        brain: AgentBrain | None = None,
        browser_factory: BrowserFactory = SeleniumBrowser,
        memory: MemoryStore | None = None,
        trajectory_store: TrajectoryStore | None = None,
        reporter: ReportWriter | None = None,
    ) -> None:
        self._settings = settings or AgentSettings()
        self._brain = brain
        self._browser_factory = browser_factory
        self._memory = memory
        self._trajectory_store = trajectory_store or FileTrajectoryStore(
            self._settings.memory_path
        )
        self._reporter = reporter or ReportWriter()

    def run(self, spec: TestSpec, *, fresh: bool = False) -> RunResult:
        started_at = datetime.now(UTC)
        run_id = self._new_run_id(spec.name, started_at)
        run_dir = self._settings.artifact_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        browser: BrowserController | None = None
        memory: MemoryStore | None = None
        tools: AgentTools | None = None
        records: list[StepRecord] = []
        status = RunStatus.RUNNING
        summary = ""
        model_calls = 0
        replay_hits = 0
        run_metrics = {"model_calls": 0, "replay_hits": 0}
        learned_steps: list[ReplayStep] = []
        trace_key = trajectory_key(spec)
        replay_steps: list[ReplayStep] = []
        if self._settings.trajectory_replay_enabled and not fresh:
            with suppress(Exception):
                trace = self._trajectory_store.load(trace_key)
                if trace is not None:
                    replay_steps = trace.steps

        try:
            memory = self._memory or self._build_memory()
            if spec.start_url is not None:
                browser = self._browser_factory(self._settings)
                browser.start()

            tools = AgentTools(self._settings, spec, browser, run_dir)
            if spec.start_url is not None:
                setup_record = self._open_start_url(tools, spec)
                records.append(setup_record)
                if not setup_record.observation.success:
                    status = RunStatus.ERROR
                    summary = f"初始页面打开失败：{setup_record.observation.message}"

            if status == RunStatus.RUNNING:
                perception = Perception(
                    max_elements=self._settings.dom_max_elements,
                    max_screenshot_width=self._settings.screenshot_max_width,
                    sensitive_values=list(spec.variables.values()),
                )
                graph = self._build_graph(
                    brain=self._brain,
                    tools=tools,
                    browser=browser,
                    memory=memory,
                    perception=perception,
                    run_metrics=run_metrics,
                )
                max_steps = spec.max_steps or self._settings.max_steps
                initial_state: RunState = {
                    "spec": spec,
                    "run_dir": run_dir,
                    "step_index": 0,
                    "records": records,
                    "snapshot": None,
                    "memories": [],
                    "consecutive_failures": 0,
                    "status": RunStatus.RUNNING,
                    "summary": "",
                    "decision_source": ActionSource.SYSTEM,
                    "replay_steps": replay_steps,
                    "replay_index": 0,
                    "replay_active": bool(replay_steps),
                    "replay_hits": 0,
                    "model_calls": 0,
                    "learned_steps": [],
                    "learning_closed": False,
                }
                final_state = graph.invoke(
                    initial_state,
                    config={"recursion_limit": max_steps * 4 + 10},
                )
                records = final_state["records"]
                status = final_state["status"]
                summary = final_state["summary"]
                model_calls = final_state["model_calls"]
                replay_hits = final_state["replay_hits"]
                learned_steps = final_state["learned_steps"]
        except Exception as error:
            status = RunStatus.ERROR
            raw_message = _exception_summary(error)
            summary = tools.redact(raw_message) if tools else raw_message
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception as close_error:
                    if status == RunStatus.RUNNING:
                        status = RunStatus.ERROR
                        summary = f"浏览器关闭失败：{close_error}"
            if memory is not None and self._memory is None:
                with suppress(Exception):
                    memory.close()

        if status == RunStatus.RUNNING:
            status = RunStatus.ERROR
            summary = summary or "Agent 未产生终止状态"

        model_calls = run_metrics["model_calls"]
        replay_hits = run_metrics["replay_hits"]

        if (
            status == RunStatus.PASSED
            and self._settings.trajectory_replay_enabled
            and self._has_successful_deterministic_assertion(records)
        ):
            with suppress(Exception):
                if len(learned_steps) >= self._settings.trajectory_min_steps:
                    self._trajectory_store.save(new_trace(spec, learned_steps))
                else:
                    self._trajectory_store.clear(trace_key)

        result = RunResult(
            run_id=run_id,
            name=spec.name,
            goal=spec.goal,
            status=status,
            summary=summary,
            started_at=started_at,
            completed_at=datetime.now(UTC),
            steps=records,
            artifact_dir=run_dir,
            model_calls=model_calls,
            replay_hits=replay_hits,
        )
        self._reporter.write(result, redact=tools.redact if tools else None)
        return result

    def _build_graph(
        self,
        brain: AgentBrain | None,
        tools: AgentTools,
        browser: BrowserController | None,
        memory: MemoryStore,
        perception: Perception,
        run_metrics: dict[str, int],
    ) -> Any:
        brain_instance = brain

        def perceive(state: RunState) -> dict[str, object]:
            snapshot: PageSnapshot | None = None
            if browser is not None:
                tools.ensure_browser_location_allowed()
                last_error: Exception | None = None
                for attempt in range(self._settings.perception_retries + 1):
                    try:
                        snapshot = perception.capture(
                            browser,
                            state["run_dir"],
                            state["step_index"] + 1,
                        )
                        break
                    except PermissionError:
                        raise
                    except Exception as error:
                        last_error = error
                        if attempt == self._settings.perception_retries:
                            raise RuntimeError(
                                "页面感知失败，重试已耗尽"
                            ) from error
                if snapshot is None and last_error is not None:
                    raise RuntimeError("页面感知未返回快照") from last_error
            query_parts = [state["spec"].goal]
            if snapshot is not None:
                query_parts.extend([snapshot.url, snapshot.title])
            if state["records"]:
                query_parts.append(state["records"][-1].observation.message)
            try:
                memories = memory.search(
                    tools.redact(" | ".join(query_parts)),
                    limit=3,
                )
            except Exception:
                memories = []
            return {"snapshot": snapshot, "memories": memories}

        def decide(state: RunState) -> dict[str, object]:
            nonlocal brain_instance

            replay_active = state["replay_active"]
            if replay_active:
                replay_index = state["replay_index"]
                if replay_index < len(state["replay_steps"]):
                    replay_decision = rebind_replay_step(
                        state["replay_steps"][replay_index],
                        state["snapshot"],
                        self._settings.trajectory_match_threshold,
                    )
                    if replay_decision is not None:
                        return {
                            "decision": replay_decision,
                            "decision_source": ActionSource.REPLAY,
                        }
                replay_active = False

            if brain_instance is None:
                brain_instance = LangChainBrain(self._settings)
            decision: AgentDecision | None = None
            last_error: Exception | None = None
            model_calls = state["model_calls"]
            for attempt in range(self._settings.decision_retries + 1):
                try:
                    model_calls += 1
                    run_metrics["model_calls"] += 1
                    decision = brain_instance.decide(
                        spec=state["spec"],
                        snapshot=state["snapshot"],
                        records=state["records"],
                        memories=[
                            *state["memories"],
                            *(
                                ["成功轨迹与当前页面不匹配，已停止回放并重新规划。"]
                                if state["replay_active"] and not replay_active
                                else []
                            ),
                        ],
                        step_index=state["step_index"] + 1,
                        variable_names=tools.variable_names,
                        redact=tools.redact,
                    )
                    break
                except Exception as error:
                    last_error = error
                    if attempt == self._settings.decision_retries:
                        raise RuntimeError(
                            "模型决策失败，重试已耗尽"
                        ) from error
            if decision is None:
                raise RuntimeError("模型决策未返回动作") from last_error
            return {
                "decision": decision,
                "decision_source": ActionSource.MODEL,
                "replay_active": False,
                "model_calls": model_calls,
            }

        def execute(state: RunState) -> dict[str, object]:
            decision = state["decision"]
            decision_source = state["decision_source"]
            step_index = state["step_index"] + 1
            action = decision.action
            started_at = datetime.now(UTC)

            if (
                isinstance(action, FinishAction)
                and action.status == RunStatus.PASSED.value
                and not self._has_fresh_successful_assertion(state["records"])
            ):
                observation = Observation(
                    success=False,
                    message="不能直接判定通过：必须先有成功的 Web、API 或视觉断言",
                )
            else:
                observation = tools.execute(action, step_index)
            if (
                decision_source == ActionSource.REPLAY
                and observation.success
                and state["replay_index"] < len(state["replay_steps"])
                and not observation_matches_post_state(
                    state["replay_steps"][state["replay_index"]].post_state,
                    observation,
                )
            ):
                observation = Observation(
                    success=False,
                    message="轨迹动作执行结果与学习到的后置状态不一致，停止回放",
                    data=observation.data,
                    duration_ms=observation.duration_ms,
                )

            if state["snapshot"] is not None:
                observation = observation.model_copy(
                    update={
                        "screenshot_path": state["snapshot"].marked_screenshot_path,
                    }
                )
            completed_at = datetime.now(UTC)
            record = StepRecord(
                index=step_index,
                started_at=started_at,
                completed_at=completed_at,
                decision=decision,
                observation=observation,
                page_url=state["snapshot"].url if state["snapshot"] else None,
                source=decision_source,
            )
            records = [*state["records"], record]
            if observation.success or decision_source == ActionSource.REPLAY:
                failures = 0
            else:
                failures = state["consecutive_failures"] + 1
            status = state["status"]
            summary = state["summary"]
            replay_index = state["replay_index"]
            replay_active = state["replay_active"]
            replay_hits = state["replay_hits"]
            if decision_source == ActionSource.REPLAY:
                replay_index += 1
                if observation.success:
                    replay_hits += 1
                    run_metrics["replay_hits"] += 1
                else:
                    replay_active = False

            learned_steps = state["learned_steps"]
            learning_closed = state["learning_closed"]
            if observation.success and not learning_closed:
                replay_step = build_replay_step(
                    state["snapshot"],
                    decision,
                    observation,
                    redact=tools.redact,
                )
                if replay_step is None:
                    learning_closed = True
                else:
                    learned_steps = [*learned_steps, replay_step]

            if isinstance(action, FinishAction) and observation.success:
                status = RunStatus(action.status)
                summary = action.summary
            elif failures >= self._settings.max_consecutive_failures:
                status = RunStatus.FAILED
                summary = (
                    f"连续 {failures} 次动作失败，自愈重试已耗尽："
                    f"{observation.message}"
                )

            max_steps = state["spec"].max_steps or self._settings.max_steps
            if status == RunStatus.RUNNING and step_index >= max_steps:
                status = RunStatus.FAILED
                summary = f"达到最大步骤数 {max_steps}，测试未完成"

            if (
                observation.success
                and decision_source == ActionSource.MODEL
                and not isinstance(action, FinishAction)
            ):
                self._remember_success(
                    memory=memory,
                    spec=state["spec"],
                    snapshot=state["snapshot"],
                    decision=decision,
                    observation=observation,
                    redact=tools.redact,
                )

            return {
                "step_index": step_index,
                "records": records,
                "consecutive_failures": failures,
                "status": status,
                "summary": summary,
                "replay_index": replay_index,
                "replay_active": replay_active,
                "replay_hits": replay_hits,
                "learned_steps": learned_steps,
                "learning_closed": learning_closed,
            }

        def route(state: RunState) -> str:
            return "end" if state["status"] != RunStatus.RUNNING else "continue"

        builder = StateGraph(RunState)
        builder.add_node("perceive", perceive)
        builder.add_node("decide", decide)
        builder.add_node("execute", execute)
        builder.add_edge(START, "perceive")
        builder.add_edge("perceive", "decide")
        builder.add_edge("decide", "execute")
        builder.add_conditional_edges(
            "execute",
            route,
            {"continue": "perceive", "end": END},
        )
        return builder.compile()

    @staticmethod
    def _open_start_url(tools: AgentTools, spec: TestSpec) -> StepRecord:
        action = NavigateAction(kind="navigate", url=str(spec.start_url))
        decision = AgentDecision(
            rationale="打开测试规格中声明的初始页面。",
            action=action,
        )
        started_at = datetime.now(UTC)
        observation = tools.execute(action, step_index=0)
        return StepRecord(
            index=0,
            started_at=started_at,
            completed_at=datetime.now(UTC),
            decision=decision,
            observation=observation,
            page_url=str(spec.start_url),
            source=ActionSource.SYSTEM,
        )

    @staticmethod
    def _has_successful_assertion(records: list[StepRecord]) -> bool:
        return any(
            (
                isinstance(
                    record.decision.action,
                    (AssertAction, VisualAssertAction),
                )
                or (
                    isinstance(record.decision.action, ApiRequestAction)
                    and (
                        record.decision.action.expected_status is not None
                        or record.decision.action.body_contains is not None
                    )
                )
            )
            and record.observation.success
            for record in records
        )

    @classmethod
    def _has_fresh_successful_assertion(cls, records: list[StepRecord]) -> bool:
        """Require an assertion after the latest state-changing operation."""

        last_side_effect = max(
            (
                index
                for index, record in enumerate(records)
                if cls._is_side_effect(record.decision.action)
                and record.observation.success
            ),
            default=-1,
        )
        return any(
            index >= last_side_effect
            and cls._is_assertion_record(record)
            and record.observation.success
            for index, record in enumerate(records)
        )

    @staticmethod
    def _is_assertion_record(record: StepRecord) -> bool:
        action = record.decision.action
        return (
            isinstance(action, (AssertAction, VisualAssertAction))
            or (
                isinstance(action, ApiRequestAction)
                and (
                    action.expected_status is not None
                    or action.body_contains is not None
                )
            )
        )

    @staticmethod
    def _is_side_effect(action: Any) -> bool:
        if isinstance(action, ApiRequestAction):
            return action.method not in {"GET", "HEAD", "OPTIONS"}
        return replay_risk(action) != "read"

    @staticmethod
    def _has_successful_deterministic_assertion(
        records: list[StepRecord],
    ) -> bool:
        return any(
            (
                isinstance(record.decision.action, AssertAction)
                or (
                    isinstance(record.decision.action, ApiRequestAction)
                    and (
                        record.decision.action.expected_status is not None
                        or record.decision.action.body_contains is not None
                    )
                )
            )
            and record.observation.success
            for record in records
        )

    @staticmethod
    def _remember_success(
        memory: MemoryStore,
        spec: TestSpec,
        snapshot: PageSnapshot | None,
        decision: AgentDecision,
        observation: Observation,
        redact: Callable[[str], str],
    ) -> None:
        page = (
            {"url": snapshot.url, "title": snapshot.title}
            if snapshot is not None
            else {}
        )
        text = redact(
            json.dumps(
                {
                    "goal": spec.goal,
                    "page": page,
                    "successful_action": decision.action.model_dump(exclude_none=True),
                    "observation": observation.message,
                },
                ensure_ascii=False,
            )
        )
        try:
            memory.remember(
                text,
                metadata={
                    "test_name": redact(spec.name),
                    "action": decision.action.kind,
                    "success": True,
                },
            )
        except Exception:
            return

    def _build_memory(self) -> MemoryStore:
        try:
            return ChromaMemory(self._settings.memory_path)
        except Exception:
            return InMemoryStore()

    @staticmethod
    def _new_run_id(name: str, started_at: datetime) -> str:
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-").lower()
        short_id = uuid.uuid4().hex[:8]
        timestamp = started_at.strftime("%Y%m%d-%H%M%S")
        return f"{timestamp}-{slug[:40] or 'test'}-{short_id}"
