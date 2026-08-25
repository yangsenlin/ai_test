from pathlib import Path

import pytest

from test_agent.config import AgentSettings, is_url_allowed, load_test_spec
from test_agent.config import TestSpec as AgentTestSpec


def test_allowed_hosts_include_declared_targets_and_subdomains() -> None:
    spec = AgentTestSpec(
        name="API",
        goal="检查健康接口",
        api_base_url="https://api.example.com",
        allowed_hosts=["example.net"],
    )

    hosts = spec.effective_allowed_hosts()

    assert is_url_allowed("https://api.example.com/health", hosts)
    assert is_url_allowed("https://staging.example.net/path", hosts)
    assert not is_url_allowed("https://example.net.evil.test/path", hosts)
    assert not is_url_allowed("file:///etc/passwd", hosts)


def test_load_spec_resolves_exact_environment_placeholders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_PASSWORD", "secret-value")
    path = tmp_path / "spec.yaml"
    path.write_text(
        """
name: login
goal: test login
start_url: https://example.test
variables:
  password: ${DEMO_PASSWORD}
""".strip(),
        encoding="utf-8",
    )

    spec = load_test_spec(path)

    assert spec.variables["password"] == "secret-value"


def test_load_spec_rejects_missing_environment_variable(tmp_path: Path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_text(
        """
name: login
goal: test login
start_url: https://example.test
variables:
  password: ${NOT_DEFINED_FOR_TEST_AGENT_TEST}
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="NOT_DEFINED_FOR_TEST_AGENT_TEST"):
        load_test_spec(path)


def test_load_spec_resolves_artifacts_relative_to_spec(tmp_path: Path) -> None:
    fixture = tmp_path / "fixtures" / "upload.txt"
    fixture.parent.mkdir()
    fixture.write_text("upload", encoding="utf-8")
    path = tmp_path / "spec.yaml"
    path.write_text(
        """
name: upload
goal: upload a declared fixture
start_url: https://example.test
artifacts:
  sample: fixtures/upload.txt
""".strip(),
        encoding="utf-8",
    )

    spec = load_test_spec(path)

    assert spec.artifacts["sample"] == fixture.resolve()


def test_bailian_builds_workspace_endpoint() -> None:
    settings = AgentSettings(
        _env_file=None,
        model_provider="aliyun_bailian",
        model_name="qwen3-vl-plus",
        bailian_api_key="sk-test",
        bailian_workspace_id="ws-123",
        bailian_region="cn-beijing",
    )

    assert settings.require_model_key() == "sk-test"
    assert settings.effective_model_base_url() == (
        "https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )


def test_bailian_builds_us_workspace_endpoint() -> None:
    settings = AgentSettings(
        _env_file=None,
        model_provider="aliyun_bailian",
        model_name="qwen3-vl-plus",
        bailian_api_key="sk-test",
        bailian_workspace_id="ws-usa",
        bailian_region="us-east-1",
    )

    assert settings.effective_model_base_url() == (
        "https://ws-usa.us-east-1.maas.aliyuncs.com/compatible-mode/v1"
    )


def test_bailian_requires_workspace_for_beijing() -> None:
    settings = AgentSettings(
        _env_file=None,
        model_provider="aliyun_bailian",
        model_name="qwen3-vl-plus",
        bailian_api_key="sk-test",
        bailian_workspace_id="",
        bailian_region="cn-beijing",
    )

    with pytest.raises(ValueError, match="TEST_AGENT_BAILIAN_WORKSPACE_ID"):
        settings.effective_model_base_url()


def test_bailian_accepts_official_dashscope_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-from-dashscope")
    settings = AgentSettings(
        _env_file=None,
        model_provider="aliyun_bailian",
        model_name="qwen3-vl-plus",
        bailian_workspace_id="ws-test",
    )

    assert settings.require_model_key() == "sk-from-dashscope"
