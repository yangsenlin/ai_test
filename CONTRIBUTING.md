# 贡献指南

感谢参与 Test Agent System。项目仍处于 Alpha 阶段，优先接受可复现的问题、聚焦的修复、
组件契约和安全边界改进。

## 开发环境

需要 Python 3.12+。Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -e ".[dev]"
Copy-Item .env.example .env
```

Linux/macOS：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
pip install -e ".[dev]"
cp .env.example .env
```

只有运行真实 Agent 时才需要模型密钥。单元测试、静态检查和本地组件契约页不应依赖真实
业务凭据。

## 提交改动前

```powershell
ruff check .
mypy src
pytest --cov=test_agent
python -m build
```

真实 Chrome 契约测试：

```powershell
pytest tests/test_browser_contract.py
```

没有显式 ChromeDriver 时，可设置 `TEST_AGENT_RUN_BROWSER_CONTRACTS=1` 允许 Selenium
Manager 获取驱动。请不要让默认测试访问真实业务系统或触发外呼、发送、支付等副作用。

## 代码约定

- 导入统一放在模块顶部；只有明确记录的循环依赖例外。
- 公共数据结构使用 Pydantic 模型和显式类型，不把任意字典直接传过边界。
- 对枚举或判别联合做分支时保持穷尽处理。
- 优先增加语义动作和稳定 DOM 定位，不以屏幕坐标硬编码业务页面。
- 新增组件兼容必须提供最小契约夹具和失败场景测试。
- 错误信息应说明失败阶段和可操作原因，但不得包含秘密值。
- 不记录模型私有思维链，只保留简短、可审计的动作理由。

## 新增动作

新增 Agent 动作通常需要同时修改：

1. `src/test_agent/schemas.py`：动作模型与 `AgentAction` 联合。
2. `src/test_agent/model.py`：Brain 使用约束。
3. `src/test_agent/tools.py`：策略检查与执行分发。
4. `src/test_agent/browser.py`：浏览器协议及实现（适用时）。
5. `src/test_agent/trajectory.py`：风险与回放策略。
6. `tests/`：Schema、分发、失败和安全测试。
7. `tests/fixtures/ui-contract.html` 与浏览器契约测试（UI 动作）。
8. README、架构或兼容矩阵。

所有外部副作用动作必须默认不可回放，并提供防重复机制和动作后的确定性断言路径。

## Issue 与 Pull Request

- 先搜索已有 Issue，Bug 请提供最小复现、版本、操作系统和脱敏后的错误信息。
- 一个 Pull Request 聚焦一个问题，避免混入无关格式化。
- 说明行为变化、风险、测试证据和兼容性影响。
- UI 修复应说明目标 DOM 家族，不能只针对某个业务 URL 或临时 `mark_id`。
- 行为变化应补测试；无法测试时，请在 PR 中解释原因。

## 数据与隐私

禁止提交：

- `.env`、API Key、Cookie、令牌和登录凭据。
- 内部域名、客户名称、真实手机号或可识别个人的数据。
- `artifacts/` 报告、`.test-agent/` 记忆/轨迹和本地浏览器配置。
- 未经授权的网页截图、录音、附件或业务前端源代码。

安全漏洞请按 [SECURITY.md](SECURITY.md) 私密报告，不要先公开利用细节。

参与本项目即表示同意遵守 [Contributor Covenant](CODE_OF_CONDUCT.md)。
