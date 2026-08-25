"""Command-line entry point for local and CI execution."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from test_agent.batch import discover_spec_paths, execute_batch
from test_agent.browser import SeleniumBrowser
from test_agent.config import AgentSettings, load_test_spec
from test_agent.engine import AgentEngine
from test_agent.memory import ChromaMemory
from test_agent.schemas import BatchCaseResult, RunStatus

app = typer.Typer(
    name="test-agent",
    help="YAML 目标驱动的 Web/API 测试 Agent：封闭动作、确定性断言、成功轨迹回放",
    no_args_is_help=True,
)


def _settings_with_overrides(headed: bool, model: str | None) -> AgentSettings:
    settings = AgentSettings()
    updates: dict[str, object] = {}
    if headed:
        updates["headless"] = False
    if model:
        updates["model_name"] = model
    return settings.model_copy(update=updates) if updates else settings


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
        settings = _settings_with_overrides(headed, model)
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


@app.command("batch")
def run_batch(
    inputs: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            readable=True,
            help="一个或多个 YAML 文件/目录；目录默认扫描当前层级",
        ),
    ],
    recursive: Annotated[
        bool,
        typer.Option("--recursive", "-r", help="递归发现目录中的 .yaml/.yml"),
    ] = False,
    name: Annotated[
        str,
        typer.Option("--name", help="批次名称，用于聚合报告"),
    ] = "test-agent-batch",
    headed: Annotated[
        bool,
        typer.Option("--headed", help="逐个显示浏览器窗口"),
    ] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help="临时覆盖所有用例的模型名称"),
    ] = None,
    fresh: Annotated[
        bool,
        typer.Option("--fresh", help="所有用例跳过成功轨迹回放并重新学习"),
    ] = False,
    fail_fast: Annotated[
        bool,
        typer.Option("--fail-fast", help="首个失败或错误后停止后续用例"),
    ] = False,
) -> None:
    """Execute YAML objectives sequentially and aggregate JSON/HTML/Allure reports."""

    try:
        spec_paths = discover_spec_paths(inputs, recursive=recursive)
        settings = _settings_with_overrides(headed, model)
        typer.echo(f"批次：{name} · 发现 {len(spec_paths)} 个测试规格")

        def show_progress(
            index: int,
            total: int,
            source_path: Path,
            case: BatchCaseResult,
        ) -> None:
            del source_path
            color = (
                typer.colors.GREEN
                if case.status == RunStatus.PASSED
                else typer.colors.RED
            )
            typer.secho(
                f"[{index}/{total}] {case.status.value.upper()} · "
                f"{case.name} · {case.summary}",
                fg=color,
            )

        result = execute_batch(
            settings,
            spec_paths,
            name=name,
            fresh=fresh,
            fail_fast=fail_fast,
            progress=show_progress,
        )
    except Exception as error:
        typer.secho(f"批量执行启动失败：{error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from error

    color = typer.colors.GREEN if result.status == RunStatus.PASSED else typer.colors.RED
    typer.secho(
        f"{result.status.value.upper()} · {result.summary}",
        fg=color,
        bold=True,
    )
    typer.echo(
        f"模型调用：{result.model_calls} · 轨迹回放命中：{result.replay_hits}"
    )
    typer.echo(f"聚合报告：{(result.artifact_dir / 'report.html').resolve()}")
    typer.echo(f"批次结果：{(result.artifact_dir / 'batch.json').resolve()}")
    typer.echo(f"Allure 结果：{(result.artifact_dir / 'allure-results').resolve()}")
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
        if check_browser:
            typer.secho(
                f"注意：{error} 跑 Agent 前需要配置密钥；浏览器检查可以继续。",
                fg=typer.colors.YELLOW,
            )
        else:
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
