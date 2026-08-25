from datetime import UTC, datetime
from pathlib import Path

import pytest

from test_agent.config import TestSpec as AgentTestSpec
from test_agent.schemas import (
    AgentDecision,
    ApiRequestAction,
    AssertAction,
    ClickAction,
    Coordinates,
    ElementSnapshot,
    ElementState,
    ElementTarget,
    Observation,
    PageSnapshot,
    ReplayTrace,
    SelectOptionAction,
    StartOutboundCallAction,
    TypeAction,
)
from test_agent.trajectory import (
    TRAJECTORY_VERSION,
    FileTrajectoryStore,
    build_replay_step,
    new_trace,
    observation_matches_post_state,
    rebind_replay_step,
    trajectory_key,
)


def _snapshot(
    *,
    mark_id: int = 3,
    title: str = "呼叫中心",
    url: str = "https://example.test/home?session=discarded",
    text: str = "拨打",
    css_hint: str = "#call",
) -> PageSnapshot:
    return PageSnapshot(
        url=url,
        title=title,
        viewport={"width": 800, "height": 600},
        page_text="完整页面正文不会进入轨迹",
        elements=[
            ElementSnapshot(
                mark_id=mark_id,
                tag="button",
                role="button",
                text=text,
                aria_label="拨打电话",
                bounds={"x": 10, "y": 20, "width": 80, "height": 30},
                css_hint=css_hint,
            )
        ],
    )


def test_trajectory_key_uses_variable_names_not_values() -> None:
    first = AgentTestSpec(
        name="login",
        goal="使用 {{password}} 登录",
        start_url="https://example.test/login",
        variables={"password": "first-secret"},
    )
    second = first.model_copy(
        update={"variables": {"password": "second-secret"}},
    )

    assert trajectory_key(first) == trajectory_key(second)
    assert "first-secret" not in trajectory_key(first)


def test_file_store_never_persists_secret_or_full_page_text(
    tmp_path: Path,
) -> None:
    secret = "super-secret-value"
    spec = AgentTestSpec(
        name="secure login",
        goal="填写 {{password}}",
        start_url="https://example.test/login",
        variables={"password": secret},
    )
    snapshot = PageSnapshot(
        url="https://example.test/login",
        title="登录",
        viewport={"width": 800, "height": 600},
        page_text=f"不会保存的正文 {secret}",
        elements=[
            ElementSnapshot(
                mark_id=9,
                tag="input",
                placeholder="密码",
                name="password",
                input_type="password",
                bounds={"x": 10, "y": 20, "width": 120, "height": 30},
                css_hint='input[name="password"]',
            )
        ],
    )
    decision = AgentDecision(
        rationale=f"使用变量占位符填写密码；历史值是 {secret}",
        action=TypeAction(
            kind="type",
            target=ElementTarget(mark_id=9),
            text="{{password}}",
        ),
    )
    step = build_replay_step(
        snapshot,
        decision,
        redact=lambda value: value.replace(secret, "[REDACTED]"),
    )

    assert step is not None
    store = FileTrajectoryStore(tmp_path)
    store.save(new_trace(spec, [step]))
    raw = next((tmp_path / "trajectories").glob("*.json")).read_text(
        encoding="utf-8"
    )

    assert secret not in raw
    assert "不会保存的正文" not in raw
    assert "{{password}}" in raw
    assert "[REDACTED]" in raw
    assert '"coordinates"' not in raw


def test_literal_secret_action_is_not_replayable() -> None:
    secret = "do-not-store"
    decision = AgentDecision(
        rationale="错误地直接使用了密钥",
        action=TypeAction(
            kind="type",
            target=ElementTarget(css="#password"),
            text=secret,
        ),
    )

    step = build_replay_step(
        _snapshot(css_hint="#password"),
        decision,
        redact=lambda value: value.replace(secret, "[REDACTED]"),
    )

    assert step is None


def test_unknown_click_action_is_not_replayable() -> None:
    decision = AgentDecision(
        rationale="点击呼叫按钮",
        action=ClickAction(
            kind="click",
            target=ElementTarget(mark_id=3),
        ),
    )
    step = build_replay_step(_snapshot(mark_id=3), decision)

    assert step is None


def test_page_drift_invalidates_replay_step() -> None:
    decision = AgentDecision(
        rationale="验证页面状态",
        action=AssertAction(
            kind="assert",
            condition="text_visible",
            expected="拨打",
        ),
    )
    step = build_replay_step(_snapshot(), decision)

    assert step is not None
    assert (
        rebind_replay_step(
            step,
            _snapshot(title="登录页面"),
            match_threshold=0.35,
        )
        is None
    )


def test_select_option_action_rebinds_combobox_mark() -> None:
    step = build_replay_step(
        _snapshot(mark_id=3, text="", css_hint="#bound-phone"),
        AgentDecision(
            rationale="选择第一个可用绑定电话",
            action=SelectOptionAction(
                kind="select_option",
                target=ElementTarget(mark_id=3),
                option_index=0,
            ),
        ),
    )

    assert step is not None
    assert step.page is not None
    assert step.page.url == "https://example.test/home"
    assert "discarded" not in step.page.model_dump_json()
    rebound = rebind_replay_step(
        step,
        _snapshot(mark_id=21, text="", css_hint="#bound-phone"),
        match_threshold=0.35,
    )
    assert rebound is not None
    assert isinstance(rebound.action, SelectOptionAction)
    assert rebound.action.target.mark_id == 21


def test_outbound_action_is_not_replayable() -> None:
    original = PageSnapshot(
        url="https://example.test/home",
        title="首页",
        viewport={"width": 800, "height": 600},
        page_text="",
        elements=[
            ElementSnapshot(
                mark_id=1,
                tag="input",
                placeholder="输入电话号码外呼",
                bounds={"x": 100, "y": 10, "width": 160, "height": 30},
                css_hint='input[name="callee"]',
                name="callee",
            )
        ],
    )
    step = build_replay_step(
        original,
        AgentDecision(
            rationale="发起一次外呼",
            action=StartOutboundCallAction(
                kind="start_outbound_call",
                target=ElementTarget(mark_id=1),
            ),
        ),
    )
    assert step is None


def test_mutating_api_action_is_not_replayable() -> None:
    step = build_replay_step(
        None,
        AgentDecision(
            rationale="修改业务数据",
            action=ApiRequestAction(
                kind="api_request",
                method="POST",
                url="/records",
                json_body={"name": "example"},
                expected_status=201,
            ),
        ),
    )

    assert step is None


def test_coordinate_only_action_is_not_replayable() -> None:
    step = build_replay_step(
        _snapshot(),
        AgentDecision(
            rationale="仅凭坐标点击",
            action=ClickAction(
                kind="click",
                target=ElementTarget(coordinates=Coordinates(x=50, y=60)),
            ),
        ),
    )

    assert step is None


def test_store_rejects_and_ignores_incompatible_versions(tmp_path: Path) -> None:
    spec = AgentTestSpec(
        name="versioned",
        goal="验证版本失效",
        start_url="https://example.test",
    )
    key = trajectory_key(spec)
    store = FileTrajectoryStore(tmp_path)
    incompatible = ReplayTrace(
        version=TRAJECTORY_VERSION + 1,
        key=key,
        test_name=spec.name,
        created_at=datetime.now(UTC),
        steps=[],
    )

    with pytest.raises(ValueError, match="不支持的轨迹版本"):
        store.save(incompatible)

    path = tmp_path / "trajectories" / f"{key}.json"
    path.parent.mkdir(parents=True)
    path.write_text(incompatible.model_dump_json(), encoding="utf-8")
    assert store.load(key) is None


def test_query_or_fragment_drift_invalidates_replay() -> None:
    step = build_replay_step(
        _snapshot(),
        AgentDecision(
            rationale="验证页面",
            action=AssertAction(
                kind="assert",
                condition="text_visible",
                expected="拨打",
            ),
        ),
    )

    assert step is not None
    assert (
        rebind_replay_step(
            step,
            _snapshot(url="https://example.test/home?session=changed"),
            match_threshold=0.35,
        )
        is None
    )


def test_ambiguous_equal_score_target_falls_back_to_model() -> None:
    original = _snapshot(mark_id=3, text="", css_hint="#bound-phone")
    step = build_replay_step(
        original,
        AgentDecision(
            rationale="选择绑定电话",
            action=SelectOptionAction(
                kind="select_option",
                target=ElementTarget(mark_id=3),
            ),
        ),
    )
    duplicate = original.elements[0].model_copy(update={"mark_id": 9})
    current = original.model_copy(
        update={"elements": [original.elements[0], duplicate]},
    )

    assert step is not None
    assert rebind_replay_step(step, current, match_threshold=0.35) is None


def test_truncated_snapshot_never_replays() -> None:
    step = build_replay_step(
        _snapshot(),
        AgentDecision(
            rationale="验证页面",
            action=AssertAction(
                kind="assert",
                condition="text_visible",
                expected="拨打",
            ),
        ),
    )

    assert step is not None
    assert (
        rebind_replay_step(
            step,
            _snapshot().model_copy(update={"truncated": True}),
            match_threshold=0.35,
        )
        is None
    )


def test_replay_post_state_mismatch_is_detected() -> None:
    expected = ElementState(value="已选择")

    assert observation_matches_post_state(
        expected,
        Observation(
            success=True,
            message="ok",
            data={"selected": "其他值"},
        ),
    ) is False
    assert observation_matches_post_state(
        expected,
        Observation(
            success=True,
            message="ok",
            data={"selected": "已选择"},
        ),
    ) is True
