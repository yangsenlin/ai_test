from datetime import UTC, datetime

from test_agent.coverage import (
    FinishCompileError,
    build_coverage,
    compile_finish,
    has_successful_deterministic_assertion,
)
from test_agent.schemas import (
    ActionSource,
    AgentDecision,
    ApiRequestAction,
    AssertAction,
    ClickAction,
    ElementTarget,
    FinishAction,
    LayerSnapshot,
    Observation,
    PageSnapshot,
    StartOutboundCallAction,
    StepRecord,
)


def _record(
    index: int,
    action: AssertAction | ClickAction | ApiRequestAction | StartOutboundCallAction | FinishAction,
    *,
    success: bool = True,
    message: str = "ok",
) -> StepRecord:
    now = datetime.now(UTC)
    return StepRecord(
        index=index,
        started_at=now,
        completed_at=now,
        decision=AgentDecision(rationale="test", action=action),
        observation=Observation(success=success, message=message),
    )


def test_coverage_marks_assertions_stale_after_side_effect() -> None:
    records = [
        _record(
            1,
            AssertAction(kind="assert", condition="text_visible", expected="Welcome"),
        ),
        _record(2, ClickAction(kind="click", target=ElementTarget(mark_id=1))),
    ]
    snapshot = PageSnapshot(
        url="https://example.test/home",
        title="Home",
        viewport={"width": 100, "height": 100},
        page_text="Welcome",
        elements=[],
        layers=[
            LayerSnapshot(id="dialog-1", kind="dialog", topmost=True),
        ],
    )

    coverage = build_coverage(records, snapshot)

    assert coverage.last_side_effect_id == 2
    assert coverage.fresh_assertion_ids == []
    assert coverage.can_finish_passed is False
    assert coverage.top_layer_id == "dialog-1"
    assert coverage.successful_assertions[0].fresh is False


def test_compile_finish_requires_fresh_citation_from_model() -> None:
    records = [
        _record(
            1,
            AssertAction(kind="assert", condition="text_visible", expected="Welcome"),
        ),
        _record(2, ClickAction(kind="click", target=ElementTarget(mark_id=1))),
    ]
    action = FinishAction(
        kind="finish",
        status="passed",
        summary="stale",
        basis_observation_ids=[1],
    )

    try:
        compile_finish(action, records, source=ActionSource.MODEL)
    except FinishCompileError as error:
        assert "必须先有成功" in str(error)
    else:
        raise AssertionError("expected FinishCompileError")


def test_compile_finish_rejects_empty_model_citations() -> None:
    records = [
        _record(
            1,
            AssertAction(kind="assert", condition="text_visible", expected="Welcome"),
        )
    ]
    action = FinishAction(kind="finish", status="passed", summary="no ids")

    try:
        compile_finish(action, records, source=ActionSource.MODEL)
    except FinishCompileError as error:
        assert "observation id" in str(error)
    else:
        raise AssertionError("expected FinishCompileError")


def test_compile_finish_replay_fills_fresh_assertion_ids() -> None:
    records = [
        _record(
            1,
            ApiRequestAction(
                kind="api_request",
                method="GET",
                url="/health",
                expected_status=200,
            ),
            message="200 healthy",
        )
    ]
    compiled = compile_finish(
        FinishAction(kind="finish", status="passed", summary="ok"),
        records,
        source=ActionSource.REPLAY,
    )

    assert compiled.basis_observation_ids == [1]
    assert has_successful_deterministic_assertion(records)


def test_coverage_tracks_outbound_quota_and_failures() -> None:
    records = [
        _record(
            1,
            StartOutboundCallAction(
                kind="start_outbound_call",
                target=ElementTarget(mark_id=3),
            ),
            success=False,
            message="blocked",
        ),
        _record(
            2,
            StartOutboundCallAction(
                kind="start_outbound_call",
                target=ElementTarget(mark_id=3),
            ),
        ),
    ]

    coverage = build_coverage(records)

    assert coverage.outbound_used is True
    assert coverage.recent_failures[0].observation_id == 1
    assert coverage.can_finish_passed is False
