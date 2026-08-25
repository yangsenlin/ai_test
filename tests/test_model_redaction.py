from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from test_agent.config import AgentSettings
from test_agent.config import TestSpec as AgentTestSpec
from test_agent.coverage import CoverageProjection
from test_agent.model import LangChainBrain
from test_agent.schemas import AgentDecision, FinishAction, PageSnapshot, TypeAction


class CapturingStructuredModel:
    def __init__(self) -> None:
        self.messages: list[Any] = []

    def invoke(self, messages: list[Any]) -> AgentDecision:
        self.messages = messages
        return AgentDecision(
            rationale="测试捕获",
            action=FinishAction(
                kind="finish",
                status="failed",
                summary="capture only",
            ),
        )


class BailianStringActionModel:
    def invoke(self, messages: list[Any]) -> dict[str, Any]:
        del messages
        return {
            "raw": AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "AgentDecision",
                        "args": {
                            "rationale": "企业编号输入框清晰可见。",
                            "action": (
                                '{"kind":"type","target":{"mark_id":0},'
                                '"text":"{{enterprise_code}}","clear_first":true}'
                            ),
                        },
                        "id": "call-test",
                        "type": "tool_call",
                    }
                ],
            ),
            "parsed": None,
            "parsing_error": ValueError("action was returned as a JSON string"),
        }


def test_model_payload_redacts_secrets_from_all_text_state() -> None:
    secret = "top-secret-value"
    brain = LangChainBrain(
        AgentSettings(
            model_provider="openai_compatible",
            model_api_key="fake-key",
            model_timeout_seconds=5,
        )
    )
    capture = CapturingStructuredModel()
    brain._structured_model = capture
    spec = AgentTestSpec(
        name="secret test",
        goal=f"never expose {secret}",
        start_url=f"https://example.test/?token={secret}",
        variables={"token": secret},
    )
    snapshot = PageSnapshot(
        url=f"https://example.test/?token={secret}",
        title=f"Account {secret}",
        viewport={"width": 100, "height": 100},
        page_text=f"Visible value: {secret}",
        elements=[],
    )

    brain.decide(
        spec=spec,
        snapshot=snapshot,
        records=[],
        memories=[f"old memory {secret}"],
        step_index=1,
        variable_names=["token"],
        redact=lambda value: value.replace(secret, "[REDACTED]"),
        coverage=CoverageProjection(
            page_url=f"https://example.test/?token={secret}",
            page_title=f"Account {secret}",
        ),
    )

    assert isinstance(capture.messages[1], HumanMessage)
    payload = str(capture.messages[1].content)
    assert secret not in payload
    assert "[REDACTED]" in payload


def test_bailian_multimodal_adapter_can_be_constructed() -> None:
    brain = LangChainBrain(
        AgentSettings(
            model_provider="aliyun_bailian",
            model_name="qwen3-vl-plus",
            bailian_api_key="sk-test",
            bailian_workspace_id="ws-test",
            bailian_region="cn-beijing",
            structured_output_method="function_calling",
        )
    )

    assert brain._structured_model is not None


def test_bailian_repairs_json_encoded_nested_action() -> None:
    brain = LangChainBrain(
        AgentSettings(
            model_provider="aliyun_bailian",
            model_name="qwen3.5-plus",
            bailian_api_key="sk-test",
            model_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
    )
    brain._structured_model = BailianStringActionModel()
    spec = AgentTestSpec(
        name="bailian repair",
        goal="填写企业编号",
        start_url="https://example.test/signin",
    )

    decision = brain.decide(
        spec=spec,
        snapshot=None,
        records=[],
        memories=[],
        step_index=1,
        variable_names=["enterprise_code"],
        redact=lambda value: value,
        coverage=CoverageProjection(),
    )

    assert isinstance(decision.action, TypeAction)
    assert decision.action.target.mark_id == 0
    assert decision.action.text == "{{enterprise_code}}"
