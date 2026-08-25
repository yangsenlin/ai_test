from pathlib import Path

import pytest
from typer.testing import CliRunner

from test_agent.cli import app


class FakeBrowser:
    def __init__(self, settings: object) -> None:
        self.settings = settings

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_doctor_requires_model_key_without_browser_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "TEST_AGENT_MODEL_API_KEY",
        "TEST_AGENT_BAILIAN_API_KEY",
        "DASHSCOPE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    result = CliRunner().invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "缺少模型密钥" in result.stdout


def test_doctor_check_browser_allows_missing_model_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "TEST_AGENT_MODEL_API_KEY",
        "TEST_AGENT_BAILIAN_API_KEY",
        "DASHSCOPE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("test_agent.cli.SeleniumBrowser", FakeBrowser)

    result = CliRunner().invoke(app, ["doctor", "--check-browser"])

    assert result.exit_code == 0
    assert "注意" in result.stdout
    assert "浏览器" in result.stdout
