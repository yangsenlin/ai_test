"""Command-line entry point for local and CI execution."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from test_agent.browser import SeleniumBrowser
from test_agent.config import AgentSettings, load_test_spec
from test_agent.engine import AgentEngine
from test_agent.memory import ChromaMemory
from test_agent.schemas import RunStatus

app = typer.Typer(
    name="test-agent",
    help="LLM/VLM 驱动的执行式 Web 与 API 自动化测试 Agent",
    no_args_is_help=True,
)


@app.command("run")
def run_test(
    spec_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="YAML 测试规格路径",
        ),
    ],
    headed: Annotated[
        bool,
        typer.Option("--headed", help="显示浏览器窗口"),
    ] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help="临时覆盖模型名称"),
    ] = None,
    fresh: Annotated[
        bool,
        typer.Option("--fresh", help="本次跳过成功轨迹回放并重新学习"),
    ] = False,
) -> None:
    """Execute one test objective and produce JSON/HTML/Allure artifacts."""

    try:
        spec = load_test_spec(spec_path)
        settings = AgentSettings()
        updates: dict[str, object] = {}
        if headed:
            updates["headless"] = False
        if model:
            updates["model_name"] = model
        if updates:
            settings = settings.model_copy(update=updates)

        result = AgentEngine(settings=settings).run(spec, fresh=fresh)
    except Exception as error:
        typer.secho(f"启动失败：{error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from error

    color = typer.colors.GREEN if result.status == RunStatus.PASSED else typer.colors.RED
    typer.secho(f"{result.status.value.upper()} · {result.summary}", fg=color, bold=True)
    typer.echo(
        f"模型调用：{result.model_calls} · 轨迹回放命中：{result.replay_hits}"
    )
    typer.echo(f"报告：{(result.artifact_dir / 'report.html').resolve()}")
    typer.echo(f"原始结果：{(result.artifact_dir / 'run.json').resolve()}")
    if result.status != RunStatus.PASSED:
        raise typer.Exit(code=1)


@app.command("remember")
def remember(
    text: Annotated[
        str,
        typer.Argument(help="业务规则、已知缺陷或历史定位经验"),
    ],
    kind: Annotated[
        str,
        typer.Option(help="memory / defect / locator / knowledge"),
    ] = "knowledge",
) -> None:
    """Seed reusable business knowledge or a known-defect template."""

    settings = AgentSettings()
    memory = ChromaMemory(settings.memory_path)
    try:
        memory.remember(text, metadata={"kind": kind, "source": "cli"})
    finally:
        memory.close()
    typer.secho("长期记忆已写入。", fg=typer.colors.GREEN)


@app.command("doctor")
def doctor(
    check_browser: Annotated[
        bool,
        typer.Option(
            "--check-browser",
            help="实际启动一次浏览器（可能触发 Selenium Manager 下载驱动）",
        ),
    ] = False,
) -> None:
    """Validate model configuration and optionally the local browser."""

    settings = AgentSettings()
    problems: list[str] = []
    try:
        settings.require_model_key()
    except ValueError as error:
        problems.append(str(error))
    try:
        base_url = settings.effective_model_base_url()
    except ValueError as error:
        problems.append(str(error))
        base_url = None
    typer.echo(f"模型：{settings.model_provider} / {settings.model_name}")
    if base_url:
        typer.echo(f"模型端点：{base_url}")

    if check_browser:
        browser = SeleniumBrowser(settings)
        try:
            browser.start()
            typer.echo(f"浏览器：{settings.browser} 可启动")
        except Exception as error:
            problems.append(f"浏览器启动失败：{error}")
        finally:
            browser.close()

    if problems:
        for problem in problems:
            typer.secho(f"✗ {problem}", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("环境检查通过。", fg=typer.colors.GREEN)


if __name__ == "__main__":
    app()
