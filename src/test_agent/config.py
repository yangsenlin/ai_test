"""Runtime settings and test specification loading."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import AliasChoices, BaseModel, Field, HttpUrl, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PATTERN = re.compile(r"^\$\{([A-Z_][A-Z0-9_]*)\}$")
_BAILIAN_WORKSPACE_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")


class AgentSettings(BaseSettings):
    """Process-level settings, loaded from TEST_AGENT_* environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="TEST_AGENT_",
        extra="ignore",
        populate_by_name=True,
    )

    model_provider: Literal[
        "openai_compatible",
        "anthropic",
        "aliyun_bailian",
    ] = "openai_compatible"
    model_name: str = "gpt-4o"
    model_api_key: str | None = None
    model_base_url: str | None = None
    bailian_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "TEST_AGENT_BAILIAN_API_KEY",
            "DASHSCOPE_API_KEY",
        ),
    )
    bailian_workspace_id: str | None = None
    bailian_region: Literal[
        "cn-beijing",
        "cn-hongkong",
        "ap-southeast-1",
        "ap-northeast-1",
        "us-east-1",
    ] = "cn-beijing"
    model_temperature: float = 0.0
    model_timeout_seconds: float = Field(default=60.0, ge=1.0, le=600.0)
    model_max_retries: int = Field(default=2, ge=0, le=10)
    structured_output_method: Literal[
        "function_calling",
        "json_schema",
        "json_mode",
    ] = "function_calling"
    decision_retries: int = Field(default=2, ge=0, le=10)
    perception_retries: int = Field(default=1, ge=0, le=10)

    browser: Literal["chrome", "firefox", "edge"] = "chrome"
    browser_driver_path: Path | None = None
    headless: bool = True
    page_load_timeout_seconds: float = 30.0
    action_timeout_seconds: float = 10.0
    api_timeout_seconds: float = 20.0
    upload_max_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
        le=5 * 1024 * 1024 * 1024,
    )

    max_steps: int = Field(default=20, ge=1, le=200)
    max_consecutive_failures: int = Field(default=3, ge=1, le=20)
    dom_max_elements: int = Field(default=200, ge=10, le=1000)
    screenshot_max_width: int = Field(default=1440, ge=320, le=3840)

    artifact_dir: Path = Path("artifacts")
    memory_path: Path = Path(".test-agent/memory")
    trajectory_replay_enabled: bool = True
    trajectory_match_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    trajectory_min_steps: int = Field(default=2, ge=1, le=200)

    def require_model_key(self) -> str:
        if self.model_provider == "aliyun_bailian":
            api_key = (
                self.bailian_api_key
                or self.model_api_key
                or os.getenv("DASHSCOPE_API_KEY")
            )
            if not api_key:
                raise ValueError(
                    "缺少百炼 API Key：请设置 TEST_AGENT_BAILIAN_API_KEY、"
                    "DASHSCOPE_API_KEY 或 TEST_AGENT_MODEL_API_KEY。"
                )
            return api_key
        if self.model_api_key:
            return self.model_api_key
        raise ValueError(
            "缺少模型密钥：请设置 TEST_AGENT_MODEL_API_KEY 或在 .env 中配置。"
        )

    def effective_model_base_url(self) -> str | None:
        if self.model_base_url:
            return self.model_base_url.rstrip("/")
        if self.model_provider != "aliyun_bailian":
            return None

        workspace_id = (self.bailian_workspace_id or "").strip()
        if not workspace_id:
            raise ValueError(
                f"百炼地域 {self.bailian_region} 需要配置 "
                "TEST_AGENT_BAILIAN_WORKSPACE_ID，或直接设置 "
                "TEST_AGENT_MODEL_BASE_URL。"
            )
        if not _BAILIAN_WORKSPACE_PATTERN.fullmatch(workspace_id):
            raise ValueError("百炼业务空间 ID 只能包含字母、数字和连字符")
        return (
            f"https://{workspace_id}.{self.bailian_region}."
            "maas.aliyuncs.com/compatible-mode/v1"
        )


class TestSpec(BaseModel):
    """One natural-language test objective."""

    name: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    start_url: HttpUrl | None = None
    api_base_url: HttpUrl | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    variables: dict[str, str] = Field(default_factory=dict)
    artifacts: dict[str, Path] = Field(default_factory=dict)
    max_steps: int | None = Field(default=None, ge=1, le=200)
    allow_visual_assertions: bool = True
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_target(self) -> TestSpec:
        if self.start_url is None and self.api_base_url is None:
            raise ValueError("start_url 与 api_base_url 至少需要填写一个")
        return self

    def effective_allowed_hosts(self) -> set[str]:
        hosts = {host.lower().strip(".") for host in self.allowed_hosts if host.strip()}
        for url in (self.start_url, self.api_base_url):
            if url is not None and url.host:
                hosts.add(url.host.lower().strip("."))
        return hosts


def _resolve_environment_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _resolve_environment_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_environment_value(item) for item in value]
    if not isinstance(value, str):
        return value

    match = _ENV_PATTERN.fullmatch(value)
    if not match:
        return value
    variable_name = match.group(1)
    try:
        return os.environ[variable_name]
    except KeyError as error:
        raise ValueError(f"环境变量 {variable_name} 未设置") from error


def load_test_spec(path: Path) -> TestSpec:
    """Load a YAML test specification and resolve exact ${ENV_VAR} values."""

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"测试规格必须是 YAML 对象：{path}")
    resolved = _resolve_environment_value(raw)
    artifacts = resolved.get("artifacts")
    if isinstance(artifacts, dict):
        resolved["artifacts"] = {
            name: (
                str((path.parent / artifact_path).resolve())
                if not Path(str(artifact_path)).is_absolute()
                else str(artifact_path)
            )
            for name, artifact_path in artifacts.items()
        }
    return TestSpec.model_validate(resolved)


def is_url_allowed(url: str, allowed_hosts: set[str]) -> bool:
    """Restrict browser/API traffic to explicitly declared HTTP(S) hosts."""

    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower().strip(".")
    if parsed.scheme not in {"http", "https"} or not hostname:
        return False
    return any(hostname == host or hostname.endswith(f".{host}") for host in allowed_hosts)
