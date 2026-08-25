"""Deterministic coverage projection and finish-evidence compilation."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from test_agent.schemas import (
    ActionSource,
    AgentAction,
    ApiRequestAction,
    AssertAction,
    ComposeChatAction,
    FinishAction,
    PageSnapshot,
    SendChatAction,
    StartOutboundCallAction,
    StepRecord,
    VisualAssertAction,
)
from test_agent.trajectory import replay_risk


class FinishCompileError(ValueError):
    """Raised when finish(passed) does not cite eligible assertion evidence."""


class CoveredAssertion(BaseModel):
    observation_id: int
    kind: str
    message: str
    fresh: bool


class RecentFailure(BaseModel):
    observation_id: int
    kind: str
    message: str


class CoverageProjection(BaseModel):
    page_url: str | None = None
    page_title: str | None = None
    top_layer_id: str | None = None
    layer_ids: list[str] = Field(default_factory=list)
    successful_assertions: list[CoveredAssertion] = Field(default_factory=list)
    fresh_assertion_ids: list[int] = Field(default_factory=list)
    last_side_effect_id: int | None = None
    compose_chat_used: bool = False
    send_chat_used: bool = False
    outbound_used: bool = False
    can_finish_passed: bool = False
    finish_hint: str = ""
    recent_failures: list[RecentFailure] = Field(default_factory=list)

    def compact(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


def is_assertion_record(record: StepRecord) -> bool:
    action = record.decision.action
    return isinstance(action, (AssertAction, VisualAssertAction)) or (
        isinstance(action, ApiRequestAction)
        and (
            action.expected_status is not None
            or action.body_contains is not None
        )
    )


def is_successful_assertion(record: StepRecord) -> bool:
    return is_assertion_record(record) and record.observation.success


def is_side_effect(action: AgentAction) -> bool:
    if isinstance(action, ApiRequestAction):
        return action.method not in {"GET", "HEAD", "OPTIONS"}
    return replay_risk(action) != "read"


def last_successful_side_effect_id(records: list[StepRecord]) -> int | None:
    for record in reversed(records):
        if record.observation.success and is_side_effect(record.decision.action):
            return record.index
    return None


def fresh_assertion_ids(records: list[StepRecord]) -> list[int]:
    last_side_effect = last_successful_side_effect_id(records)
    threshold = last_side_effect if last_side_effect is not None else -1
    return [
        record.index
        for record in records
        if is_successful_assertion(record) and record.index >= threshold
    ]


def has_successful_deterministic_assertion(records: list[StepRecord]) -> bool:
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


def build_coverage(
    records: list[StepRecord],
    snapshot: PageSnapshot | None = None,
) -> CoverageProjection:
    last_side_effect_id = last_successful_side_effect_id(records)
    threshold = last_side_effect_id if last_side_effect_id is not None else -1
    assertions: list[CoveredAssertion] = []
    fresh_ids: list[int] = []
    for record in records:
        if not is_successful_assertion(record):
            continue
        fresh = record.index >= threshold
        assertions.append(
            CoveredAssertion(
                observation_id=record.index,
                kind=record.decision.action.kind,
                message=record.observation.message,
                fresh=fresh,
            )
        )
        if fresh:
            fresh_ids.append(record.index)

    layers = snapshot.layers if snapshot is not None else []
    top_layer = next((layer.id for layer in layers if layer.topmost), None)
    can_finish = bool(fresh_ids)
    if can_finish:
        finish_hint = (
            "finish(passed) 必须把 basis_observation_ids 设为 fresh_assertion_ids "
            "中的成功断言 observation id。"
        )
    else:
        finish_hint = (
            "不要 finish(passed)：最新副作用之后还没有成功的 Web、API 或视觉断言。"
        )

    failures = [
        RecentFailure(
            observation_id=record.index,
            kind=record.decision.action.kind,
            message=record.observation.message,
        )
        for record in records
        if not record.observation.success
    ][-4:]

    return CoverageProjection(
        page_url=snapshot.url if snapshot is not None else None,
        page_title=snapshot.title if snapshot is not None else None,
        top_layer_id=top_layer,
        layer_ids=[layer.id for layer in layers],
        successful_assertions=assertions,
        fresh_assertion_ids=fresh_ids,
        last_side_effect_id=last_side_effect_id,
        compose_chat_used=any(
            isinstance(record.decision.action, ComposeChatAction)
            and record.observation.success
            for record in records
        ),
        send_chat_used=any(
            isinstance(record.decision.action, SendChatAction)
            and record.observation.success
            for record in records
        ),
        outbound_used=any(
            isinstance(record.decision.action, StartOutboundCallAction)
            and record.observation.success
            for record in records
        ),
        can_finish_passed=can_finish,
        finish_hint=finish_hint,
        recent_failures=failures,
    )


def compile_finish(
    action: FinishAction,
    records: list[StepRecord],
    *,
    source: ActionSource,
) -> FinishAction:
    """Validate finish(passed) citations; replay may fill ids from fresh assertions."""

    if action.status != "passed":
        return action

    cited = list(action.basis_observation_ids)
    fresh_ids = fresh_assertion_ids(records)
    if not cited and source is ActionSource.REPLAY:
        cited = list(fresh_ids)
    if not cited:
        raise FinishCompileError(
            "不能直接判定通过：finish(passed) 必须引用本 run 成功断言的 observation id"
        )

    by_id = {record.index: record for record in records}
    for observation_id in cited:
        record = by_id.get(observation_id)
        if record is None:
            raise FinishCompileError(
                f"不能直接判定通过：未知 observation id {observation_id}"
            )
        if not is_successful_assertion(record):
            raise FinishCompileError(
                f"不能直接判定通过：observation id {observation_id} 不是成功的断言"
            )

    if not any(observation_id in set(fresh_ids) for observation_id in cited):
        raise FinishCompileError(
            "不能直接判定通过：必须先有成功的 Web、API 或视觉断言"
        )

    return action.model_copy(update={"basis_observation_ids": cited})
