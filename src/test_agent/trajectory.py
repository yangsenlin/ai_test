"""Versioned successful-trajectory storage and deterministic action rebinding."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from test_agent.config import TestSpec
from test_agent.schemas import (
    AgentAction,
    AgentDecision,
    AssertAction,
    ChoosePathAction,
    ClickAction,
    ComposeChatAction,
    ElementSignature,
    ElementSnapshot,
    ElementState,
    ElementTarget,
    Observation,
    PageSignature,
    PageSnapshot,
    ReplayStep,
    ReplayTrace,
    SelectOptionAction,
    SelectRadioAction,
    SetCheckedAction,
    SetContentEditableAction,
    SetDateTimeAction,
    SetRichTextAction,
    SetTextAction,
    StartOutboundCallAction,
    TypeAction,
    VisualAssertAction,
)

TRAJECTORY_VERSION = 2
_KEY_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_MAX_PAGE_FINGERPRINTS = 64
_MAX_TARGET_TEXT_LENGTH = 160


class TrajectoryStore(Protocol):
    def load(self, key: str) -> ReplayTrace | None: ...

    def save(self, trace: ReplayTrace) -> None: ...

    def clear(self, key: str) -> None: ...


class FileTrajectoryStore:
    """Exact-key JSON trajectory store with atomic replacement."""

    def __init__(self, memory_path: Path) -> None:
        self._path = memory_path / "trajectories"

    def load(self, key: str) -> ReplayTrace | None:
        path = self._trace_path(key)
        try:
            trace = ReplayTrace.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if trace.version != TRAJECTORY_VERSION or trace.key != key:
            return None
        return trace

    def save(self, trace: ReplayTrace) -> None:
        if trace.version != TRAJECTORY_VERSION:
            raise ValueError(f"不支持的轨迹版本：{trace.version}")
        path = self._trace_path(trace.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(
                trace.model_dump_json(indent=2, exclude_none=True),
                encoding="utf-8",
            )
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def clear(self, key: str) -> None:
        self._trace_path(key).unlink(missing_ok=True)

    def _trace_path(self, key: str) -> Path:
        if not _KEY_PATTERN.fullmatch(key):
            raise ValueError("轨迹键格式无效")
        return self._path / f"{key}.json"


class InMemoryTrajectoryStore:
    """Test double for deterministic replay."""

    def __init__(self) -> None:
        self.entries: dict[str, ReplayTrace] = {}

    def load(self, key: str) -> ReplayTrace | None:
        trace = self.entries.get(key)
        return trace.model_copy(deep=True) if trace is not None else None

    def save(self, trace: ReplayTrace) -> None:
        self.entries[trace.key] = trace.model_copy(deep=True)

    def clear(self, key: str) -> None:
        self.entries.pop(key, None)


def trajectory_key(spec: TestSpec) -> str:
    """Create an exact cache key without including variable values."""

    payload = {
        "version": TRAJECTORY_VERSION,
        "name": spec.name,
        "goal": spec.goal.strip(),
        "start_url": str(spec.start_url) if spec.start_url else None,
        "api_base_url": str(spec.api_base_url) if spec.api_base_url else None,
        "allowed_hosts": sorted(spec.effective_allowed_hosts()),
        "variable_names": sorted(spec.variables),
        "artifact_names": sorted(spec.artifacts),
        "allow_visual_assertions": spec.allow_visual_assertions,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def new_trace(spec: TestSpec, steps: list[ReplayStep]) -> ReplayTrace:
    return ReplayTrace(
        version=TRAJECTORY_VERSION,
        key=trajectory_key(spec),
        test_name=spec.name,
        created_at=datetime.now(UTC),
        steps=steps,
    )


def build_replay_step(
    snapshot: PageSnapshot | None,
    decision: AgentDecision,
    observation: Observation | None = None,
    redact: Callable[[str], str] | None = None,
) -> ReplayStep | None:
    """Convert a successful decision to a secret-free, stably locatable replay step."""

    risk = replay_risk(decision.action)
    if isinstance(decision.action, VisualAssertAction) or risk in {
        "conditional",
        "external",
    }:
        return None

    target = _action_target(decision.action)
    target_signature: ElementSignature | None = None
    element: ElementSnapshot | None = None
    replay_decision = decision.model_copy(
        update={
            "rationale": redact(decision.rationale) if redact else decision.rationale
        },
        deep=True,
    )
    if target is not None:
        element = _find_source_element(snapshot, target)
        stable_target = _stable_target(target, element)
        if stable_target is None:
            return None
        target_signature = (
            _element_signature(element)
            if element is not None
            else _target_signature(stable_target)
        )
        replay_decision = replay_decision.model_copy(
            update={
                "action": _replace_action_target(
                    replay_decision.action,
                    stable_target,
                )
            },
            deep=True,
        )

    step = ReplayStep(
        decision=replay_decision,
        page=build_page_signature(snapshot),
        target=target_signature,
        risk=risk,
        pre_state=_element_state(element),
        post_state=_post_state(observation),
    )
    if redact is not None:
        serialized = step.model_dump_json()
        if redact(serialized) != serialized:
            return None
    return step


def build_page_signature(snapshot: PageSnapshot | None) -> PageSignature | None:
    if snapshot is None:
        return None
    fingerprints = sorted(
        {
            _element_fingerprint(_element_signature(element))
            for element in snapshot.elements
        }
    )[:_MAX_PAGE_FINGERPRINTS]
    parsed = urlsplit(snapshot.url)
    route = parsed.path.rstrip("/") or "/"
    query = _url_component_signature(_normalize_query(parsed.query))
    fragment = _url_component_signature(parsed.fragment)
    origin = urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), "", "", "")
    ).rstrip("/")
    return PageSignature(
        url=_normalize_url(snapshot.url),
        origin=origin,
        route=route,
        query=query,
        fragment=fragment,
        title=_normalize_text(snapshot.title),
        element_fingerprints=fingerprints,
        layer_fingerprints=sorted(
            {
                f"{layer.kind}:{layer.css_hint or ''}:{layer.context}"
                for layer in snapshot.layers
            }
        ),
        truncated=snapshot.truncated,
    )


def rebind_replay_step(
    step: ReplayStep,
    snapshot: PageSnapshot | None,
    match_threshold: float,
) -> AgentDecision | None:
    """Validate the page and bind a stored stable target to the current mark ID."""

    if not page_matches(step.page, snapshot, match_threshold):
        return None

    target = _action_target(step.decision.action)
    if target is None:
        return step.decision.model_copy(deep=True)
    if snapshot is None or step.target is None:
        return None

    element = _find_matching_element(snapshot, step.target)
    if element is None:
        return None
    if not _pre_state_matches(step.pre_state, element):
        return None
    rebound_target = target.model_copy(
        update={
            "mark_id": element.mark_id,
            "coordinates": None,
        }
    )
    return step.decision.model_copy(
        update={
            "action": _replace_action_target(
                step.decision.action,
                rebound_target,
            )
        },
        deep=True,
    )


def page_matches(
    expected_page: PageSignature | None,
    snapshot: PageSnapshot | None,
    match_threshold: float,
) -> bool:
    if expected_page is None:
        return snapshot is None
    if snapshot is None:
        return False
    parsed = urlsplit(snapshot.url)
    current_origin = urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), "", "", "")
    ).rstrip("/")
    current_route = parsed.path.rstrip("/") or "/"
    if expected_page.origin:
        if expected_page.origin != current_origin:
            return False
        if expected_page.route != current_route:
            return False
        if expected_page.query != _url_component_signature(
            _normalize_query(parsed.query)
        ):
            return False
        if expected_page.fragment != _url_component_signature(parsed.fragment):
            return False
    elif expected_page.url and expected_page.url != _normalize_url(snapshot.url):
        return False

    current_title = _normalize_text(snapshot.title)
    if expected_page.title and current_title and expected_page.title != current_title:
        return False

    expected_fingerprints = set(expected_page.element_fingerprints)
    if not expected_fingerprints:
        return True
    current_fingerprints = {
        _element_fingerprint(_element_signature(element))
        for element in snapshot.elements
    }
    if not current_fingerprints:
        return False
    overlap = len(expected_fingerprints & current_fingerprints) / len(
        expected_fingerprints
    )
    expected_layers = set(expected_page.layer_fingerprints)
    current_layers = {
        f"{layer.kind}:{layer.css_hint or ''}:{layer.context}"
        for layer in snapshot.layers
    }
    if expected_layers != current_layers:
        return False
    if expected_page.truncated or snapshot.truncated:
        return False
    return overlap >= match_threshold


def replay_risk(
    action: AgentAction,
) -> Literal["read", "idempotent", "conditional", "external"]:
    """Classify replay risk locally; model-provided labels are never trusted."""

    if action.kind in {"assert", "wait", "screenshot", "finish"}:
        return "read"
    if isinstance(action, TypeAction):
        return "idempotent" if action.clear_first else "external"
    if isinstance(
        action,
        (
            SetTextAction,
            SetContentEditableAction,
            ComposeChatAction,
            SetCheckedAction,
            SelectRadioAction,
            SelectOptionAction,
            ChoosePathAction,
            SetDateTimeAction,
            SetRichTextAction,
        ),
    ):
        return "idempotent"
    if action.kind == "navigate":
        return "conditional"
    if action.kind == "api_request":
        method = getattr(action, "method", "")
        has_assertion = bool(
            getattr(action, "expected_status", None) is not None
            or getattr(action, "body_contains", None) is not None
        )
        return "read" if method in {"GET", "HEAD", "OPTIONS"} and has_assertion else "external"
    if action.kind in {"hover", "scroll_until"}:
        return "conditional"
    return "external"


def _action_target(action: AgentAction) -> ElementTarget | None:
    if isinstance(
        action,
        (
            ClickAction,
            TypeAction,
            SetTextAction,
            SetContentEditableAction,
            ComposeChatAction,
            SetCheckedAction,
            SelectRadioAction,
            SelectOptionAction,
            ChoosePathAction,
            SetDateTimeAction,
            SetRichTextAction,
            StartOutboundCallAction,
        ),
    ):
        return action.target
    if isinstance(action, AssertAction):
        return action.target
    return None


def _replace_action_target(
    action: AgentAction,
    target: ElementTarget,
) -> AgentAction:
    if isinstance(
        action,
        (
            ClickAction,
            TypeAction,
            SetTextAction,
            SetContentEditableAction,
            ComposeChatAction,
            SetCheckedAction,
            SelectRadioAction,
            SelectOptionAction,
            ChoosePathAction,
            SetDateTimeAction,
            SetRichTextAction,
            StartOutboundCallAction,
            AssertAction,
        ),
    ):
        return action.model_copy(update={"target": target}, deep=True)
    raise TypeError(f"动作不包含元素目标：{action.kind}")


def _find_source_element(
    snapshot: PageSnapshot | None,
    target: ElementTarget,
) -> ElementSnapshot | None:
    if snapshot is None:
        return None
    if target.mark_id is not None:
        return next(
            (
                element
                for element in snapshot.elements
                if element.mark_id == target.mark_id
            ),
            None,
        )

    ranked = sorted(
        (
            (_target_element_score(target, element), element)
            for element in snapshot.elements
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    return ranked[0][1] if ranked and ranked[0][0] > 0 else None


def _target_element_score(
    target: ElementTarget,
    element: ElementSnapshot,
) -> int:
    score = 0
    for expected, actual, weight in (
        (target.css, element.css_hint, 8),
        (target.name, element.name, 7),
        (target.aria_label, element.aria_label, 7),
        (target.label, element.label, 7),
        (target.test_id, element.test_id, 10),
        (target.placeholder, element.placeholder, 7),
        (target.title, element.title, 6),
        (target.role, element.role, 3),
    ):
        if expected and actual and expected == actual:
            score += weight
    if target.text and element.text and target.text in element.text:
        score += 6
    if target.context and target.context == element.context:
        score += 10
    return score


def _stable_target(
    target: ElementTarget,
    element: ElementSnapshot | None,
) -> ElementTarget | None:
    css = target.css if _is_stable_css(target.css) else None
    if css is None and element is not None and _is_stable_css(element.css_hint):
        css = element.css_hint

    text = target.text or (element.text if element is not None else None)
    if text in {"", "[REDACTED]"} or (
        text is not None and len(text) > _MAX_TARGET_TEXT_LENGTH
    ):
        text = None

    aria_label = target.aria_label or (
        element.aria_label if element is not None else None
    )
    placeholder = target.placeholder or (
        element.placeholder if element is not None else None
    )
    name = target.name or (element.name if element is not None else None)
    if not any(
        (
            css,
            text,
            aria_label,
            placeholder,
            name,
            target.title,
            target.role,
            target.test_id or (element.test_id if element is not None else None),
            target.label or (element.label if element is not None else None),
        )
    ):
        return None
    return ElementTarget(
        css=css,
        text=text,
        aria_label=aria_label,
        placeholder=placeholder,
        name=name,
        title=target.title or (element.title if element is not None else None),
        role=target.role or (element.role if element is not None else None),
        label=target.label or (element.label if element is not None else None),
        test_id=target.test_id or (
            element.test_id if element is not None else None
        ),
        within_css=target.within_css,
        context=target.context or (element.context if element is not None else []),
        layer=target.layer,
        strict=True,
    )


def _is_stable_css(css: str | None) -> bool:
    if not css or "data-test-agent-id" in css:
        return False
    return bool(
        css.startswith("#")
        or re.search(
            r"\[(?:data-testid|data-test|data-cy|name|aria-label|"
            r"formcontrolname|id|data-[\w-]+)=",
            css,
        )
    )


def _element_signature(element: ElementSnapshot) -> ElementSignature:
    return ElementSignature(
        tag=element.tag,
        role=element.role or None,
        text=_normalize_text(element.text),
        aria_label=_normalize_optional(element.aria_label),
        label=_normalize_optional(element.label),
        placeholder=_normalize_optional(element.placeholder),
        name=_normalize_optional(element.name),
        test_id=_normalize_optional(element.test_id),
        title=_normalize_optional(element.title),
        layer_id=element.layer_id,
        context=element.context,
        input_type=element.input_type or None,
        css_hint=element.css_hint if _is_stable_css(element.css_hint) else None,
    )


def _target_signature(target: ElementTarget) -> ElementSignature:
    return ElementSignature(
        tag="*",
        text=_normalize_text(target.text or ""),
        aria_label=_normalize_optional(target.aria_label),
        label=_normalize_optional(target.label),
        placeholder=_normalize_optional(target.placeholder),
        name=_normalize_optional(target.name),
        test_id=_normalize_optional(target.test_id),
        title=_normalize_optional(target.title),
        context=target.context,
        css_hint=target.css if _is_stable_css(target.css) else None,
    )


def _find_matching_element(
    snapshot: PageSnapshot,
    signature: ElementSignature,
) -> ElementSnapshot | None:
    ranked = sorted(
        (
            (_signature_match_score(signature, element), element)
            for element in snapshot.elements
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    if not ranked or ranked[0][0] < 5:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 3:
        return None
    return ranked[0][1]


def _signature_match_score(
    signature: ElementSignature,
    element: ElementSnapshot,
) -> int:
    if signature.tag != "*" and signature.tag != element.tag:
        return -1
    if signature.context and signature.context != element.context:
        return -1

    score = 1
    for expected, actual, weight in (
        (signature.css_hint, element.css_hint, 9),
        (signature.name, element.name, 8),
        (signature.aria_label, element.aria_label, 8),
        (signature.label, element.label, 8),
        (signature.test_id, element.test_id, 10),
        (signature.placeholder, element.placeholder, 8),
        (signature.title, element.title, 7),
        (signature.text, _normalize_text(element.text), 6),
        (signature.role, element.role, 2),
        (signature.input_type, element.input_type, 2),
        (signature.layer_id, element.layer_id, 3),
    ):
        if expected and actual and expected == actual:
            score += weight
    return score


def _element_fingerprint(signature: ElementSignature) -> str:
    payload = signature.model_dump(exclude_none=True)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _element_state(element: ElementSnapshot | None) -> ElementState | None:
    if element is None:
        return None
    return ElementState(
        value=element.value,
        text=_normalize_optional(element.text),
        checked=element.checked,
        selected=element.selected,
        expanded=element.expanded,
        disabled=element.disabled,
        readonly=element.readonly,
        layer_id=element.layer_id,
        context=element.context,
    )


def _post_state(observation: Observation | None) -> ElementState | None:
    if observation is None or not observation.success:
        return None
    data = observation.data
    raw_value = next(
        (
            data[key]
            for key in ("after", "selected", "value")
            if isinstance(data.get(key), str)
        ),
        None,
    )
    if raw_value is None and isinstance(data.get("display_values"), list):
        raw_value = ", ".join(
            str(item) for item in data["display_values"] if item is not None
        )
    checked = data.get("checked")
    return (
        ElementState(
            value=str(raw_value) if raw_value is not None else None,
            checked=checked if isinstance(checked, bool) else None,
        )
        if raw_value is not None or isinstance(checked, bool)
        else None
    )


def _pre_state_matches(
    expected_state: ElementState | None,
    element: ElementSnapshot,
) -> bool:
    if expected_state is None:
        return True
    if expected_state.context and expected_state.context != element.context:
        return False
    if expected_state.layer_id and expected_state.layer_id != element.layer_id:
        return False
    if expected_state.disabled is not None and expected_state.disabled != element.disabled:
        return False
    return not (
        expected_state.readonly is not None
        and expected_state.readonly != element.readonly
    )


def observation_matches_post_state(
    expected_state: ElementState | None,
    observation: Observation,
) -> bool:
    """Validate replayed semantic outcomes against the learned post-state."""

    if expected_state is None:
        return observation.success
    actual = _post_state(observation)
    if actual is None:
        return False
    if expected_state.value is not None and expected_state.value != actual.value:
        return False
    return not (
        expected_state.checked is not None
        and expected_state.checked != actual.checked
    )


def _normalize_url(url: str) -> str:
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            "",
        )
    )


def _normalize_query(query: str) -> str:
    return urlencode(sorted(parse_qsl(query, keep_blank_values=True)), doseq=True)


def _url_component_signature(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def _normalize_optional(value: str | None) -> str | None:
    normalized = _normalize_text(value or "")
    return normalized or None


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).strip()[:_MAX_TARGET_TEXT_LENGTH]
