# Test Agent System

[![CI](https://github.com/yangsenlin/ai_test/actions/workflows/ci.yml/badge.svg)](https://github.com/yangsenlin/ai_test/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**YAML in. Real browser and API out.** Constrained actions, deterministic
asserts, replayable traces — not an unconstrained GUI agent.

用自然语言写测试目标，在真实浏览器和 HTTP 上执行**封闭语义动作**；必须断言通过，
第二次运行可回放安全前缀、少调模型。面向 Ant Design / Element / Vant 一类企业组件，
而不是开放 Shell 的通用点击机器人。

[![YAML goal to constrained hand, assertions, replay, and reports](docs/images/flow.svg)](docs/architecture.md)

> **Alpha。** 能驱动真实浏览器、HTTP、外呼和消息发送。只在隔离环境使用专用账号；
> 运行前阅读[安全策略](SECURITY.md)。

[5 分钟：无需密钥](#5-分钟无需模型密钥) · [配置模型](#配置模型并运行-agent) ·
[架构](docs/architecture.md) · [组件兼容](docs/component-compatibility.md) ·
[贡献](CONTRIBUTING.md)

## 和现有方案差在哪

| | Playwright 脚本 | 通用 GUI Agent | 本项目 |
| --- | --- | --- | --- |
| 怎么写 | 逐步选择器 | 开放工具 / 自由点击 | YAML **目标** + 语义动作 |
| 怎么算过 | 你写的断言 | 模型说做完了 | 确定性断言，且 `finish` 必须引用观察 id |
| 第二次 | 还是脚本 | 再烧 token | 精确索引的成功轨迹回放 |
| 安全 | 测试代码可控 | 容易越权 | 主机白名单、无 Shell、密钥不进模型 |

**不做：** 通用 RPA 录制、任意代码执行、像素基线平台、多租户云测服务。

本地契约页（弹层、Ant/Element/Vant 下拉、树、上传、虚拟列表）见
[`tests/fixtures/ui-contract.html`](tests/fixtures/ui-contract.html)，浏览器契约测试不需要模型密钥。

![本地 UI 契约页：最上层弹窗覆盖背景上的重复操作按钮](docs/images/ui-contract.png)

## 已实现能力

- **多模态 Brain**：支持 OpenAI-compatible 模型（OpenAI、Qwen 兼容网关等）和
  Anthropic；每轮输出经过 Pydantic 动作 Schema 校验。
- **Web Hand**：Selenium 驱动 Chrome、Firefox 或 Edge，提供 overlay/iframe/open
  Shadow DOM 感知，以及表单、树、picker、上传、编辑器、表格和手势语义动作。
- **API Hand**：Requests 执行 HTTP 请求，可断言状态码与响应正文。
- **Perception / Grounding**：浏览器内提取跨上下文精简 DOM，优先采集最上层弹层和
  viewport 控件；记录 value/checked/selected/expanded/disabled 等状态；给可交互元素
  分配 `mark_id` 并生成 Set-of-Mark 标注截图。
- **闭环与自愈**：LangGraph 按“感知 → 决策 → 执行 → 观察”循环；失败后把新 DOM、
  截图和错误重新交给模型，要求更换定位或策略；模型结构化输出和页面感知也有有限重试；
  连续失败达到阈值后安全停止。
- **双层记忆**：Chroma 使用本地词元 feature hashing 检索历史定位经验、业务规则和
  已知缺陷；独立的版本化成功轨迹按用例精确索引，命中时直接回放，页面漂移或动作失败
  才回退模型。
- **安全边界**：顶层导航、点击跳转和 API 只允许访问测试规格声明的主机；页面内容按
  不可信数据处理；测试变量只向模型暴露变量名，真实值在工具执行前本地替换，并在
  DOM、模型文本、截图表单/文本、记忆及报告中做最佳努力脱敏。外呼、发送和上传有专用
  动作与一次性/受控策略。
- **报告**：每次运行生成原始 JSON、引用本地截图的 HTML、截图序列和
  Allure-compatible results。

## 架构

```text
YAML 测试目标
      │
      ▼
 LangGraph ReAct Engine ──────── Chroma 检索记忆
      │       ▲                    成功轨迹 JSON
      ▼       │ observation
 LLM/VLM Brain
      │ structured action
      ▼
 Policy + Tool Executor
   ├── Selenium Browser
   └── Requests API
      │
      ▼
 精简 DOM + SoM 截图 + 断言结果 ──── HTML / JSON / Allure
```

完整模块边界、运行时序、风险分类和扩展方式见[系统架构](docs/architecture.md)。

## 5 分钟：无需模型密钥

要求 Python 3.12+，本机安装 Chrome、Firefox 或 Edge 之一。Selenium Manager 会按需管理驱动；
受限网络中可通过 `TEST_AGENT_BROWSER_DRIVER_PATH` 指定预装驱动。

Windows PowerShell：

```powershell
git clone https://github.com/yangsenlin/ai_test.git
Set-Location ai_test
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -e ".[dev]"
test-agent doctor --check-browser
python -m http.server 8765 --directory tests/fixtures
```

Linux/macOS：

```bash
git clone https://github.com/yangsenlin/ai_test.git
cd ai_test
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
pip install -e ".[dev]"
test-agent doctor --check-browser
python -m http.server 8765 --directory tests/fixtures
```

浏览器打开 <http://127.0.0.1:8765/ui-contract.html>，即可看到 Hand 要对的组件契约页。
另开一个终端，用真浏览器跑语义动作（仍不需要 API Key）：

```powershell
$env:TEST_AGENT_RUN_BROWSER_CONTRACTS=1
pytest tests/test_browser_contract.py
```

```bash
TEST_AGENT_RUN_BROWSER_CONTRACTS=1 pytest tests/test_browser_contract.py
```

`doctor --check-browser` 在未配置模型密钥时会给出黄色提示并继续检查浏览器；直接运行
`test-agent doctor` 仍会因缺少密钥失败。

## 配置模型并运行 Agent

复制环境模板并填写密钥：

```powershell
Copy-Item .env.example .env
```

```bash
cp .env.example .env
```

编辑 `.env`：

```dotenv
TEST_AGENT_MODEL_PROVIDER=openai_compatible
TEST_AGENT_MODEL_NAME=gpt-4o
TEST_AGENT_MODEL_API_KEY=your-key
# 使用 OpenAI-compatible 网关时填写
TEST_AGENT_MODEL_BASE_URL=
TEST_AGENT_MODEL_TIMEOUT_SECONDS=60
# Qwen/vLLM 等网关通常先用 function_calling；原生支持时可改 json_schema
TEST_AGENT_STRUCTURED_OUTPUT_METHOD=function_calling
```

Anthropic：

```dotenv
TEST_AGENT_MODEL_PROVIDER=anthropic
TEST_AGENT_MODEL_NAME=claude-3-5-sonnet-latest
TEST_AGENT_MODEL_API_KEY=your-key
```

阿里云百炼（Qwen3-VL 多模态）：

```dotenv
TEST_AGENT_MODEL_PROVIDER=aliyun_bailian
TEST_AGENT_MODEL_NAME=qwen3-vl-plus
TEST_AGENT_BAILIAN_API_KEY=sk-xxx
TEST_AGENT_BAILIAN_WORKSPACE_ID=你的业务空间ID
TEST_AGENT_BAILIAN_REGION=cn-beijing
TEST_AGENT_STRUCTURED_OUTPUT_METHOD=function_calling
```

`DASHSCOPE_API_KEY` 也可替代 `TEST_AGENT_BAILIAN_API_KEY`。系统会根据业务空间和地域
生成以 `/compatible-mode/v1` 结尾的 OpenAI-compatible 地址；也可以直接通过
`TEST_AGENT_MODEL_BASE_URL` 覆盖。支持的地域值为 `cn-beijing`、`cn-hongkong`、
`ap-southeast-1`、`ap-northeast-1` 和 `us-east-1`。API Key、业务空间和地域必须匹配。
端点和模型以[百炼 Qwen-VL OpenAI 兼容文档](https://help.aliyun.com/zh/model-studio/qwen-vl-compatible-with-openai)为准。

检查环境并运行公开示例（需要模型密钥）：

```powershell
test-agent doctor --check-browser
test-agent run examples/login.yaml
test-agent run examples/api.yaml
```

本地无副作用的 Agent 契约（先保持上面的 `http.server` 在跑）：

```powershell
test-agent run examples/component-contract.yaml --fresh
```

调试时显示浏览器：

```powershell
test-agent run examples/login.yaml --headed
```

已有成功轨迹但需要强制重新规划时：

```powershell
test-agent run examples/login.yaml --fresh
```

## 批量执行与聚合报告

`batch` 可以接收多个 YAML 文件、目录或两者组合。目录默认只扫描当前层级，发现结果会按
路径排序并去重，然后逐个隔离执行：

```powershell
# 指定多个用例
test-agent batch examples/login.yaml examples/api.yaml --name smoke

# 执行目录当前层级内全部 .yaml/.yml
test-agent batch examples --name regression

# 递归扫描；首个失败或启动错误后停止
test-agent batch suites --recursive --fail-fast --name nightly
```

`--headed`、`--model` 和 `--fresh` 会应用到批次中的全部用例。默认遇到失败仍继续执行后续
用例；使用 `--fail-fast` 时，未执行的用例会计入“跳过”。当前批量调度有意采用顺序执行，
避免浏览器、模型额度和本地轨迹/记忆并发写入冲突。

每个用例仍保留自己的 `report.html`、`run.json` 和 Allure 结果，同时额外生成：

```text
artifacts/batch-<timestamp>-<name>-<id>/
├── batch.json
├── report.html
└── allure-results/
```

聚合 HTML 提供批次通过/失败/错误/跳过统计，并链接到每个用例的详细报告。安装 Allure CLI
后，可直接打开命令输出的聚合结果目录：

```powershell
allure serve artifacts\<batch-id>\allure-results
```

全部用例通过时退出码为 `0`；任一用例失败、错误或因 fail-fast 跳过时为 `1`；输入发现、
配置或聚合报告生成失败时为 `2`。

## 编写测试规格

测试规格描述的是**自然语言目标与安全边界**，不是按行确定执行的步骤 DSL。模型会根据每轮
页面状态规划一个动作；对顺序、副作用和成功条件有严格要求时，应在 `goal` 中明确写出，
并用确定性断言结束。

```yaml
name: staging-login
goal: >
  使用 username 和 password 登录，明确断言首页出现“欢迎回来”。
start_url: https://staging.example.com/login
allowed_hosts:
  - api.staging.example.com
variables:
  username: ${E2E_USERNAME}
  password: ${E2E_PASSWORD}
artifacts:
  avatar: fixtures/avatar.png
max_steps: 15
tags: [smoke, login]
```

`start_url` 与 `api_base_url` 至少填写一个。二者的主机会自动加入 allowlist；
跨主机资源必须显式写入 `allowed_hosts`。

该 allowlist 约束顶层浏览器地址和 Agent 发起的 API 请求，不是网络沙箱，无法阻止页面加载
第三方图片、脚本等子资源。测试不可信站点时应再配合容器、代理或 CI 网络策略做域名级出站限制。

测试目标只应引用变量名。模型会看到 `username`、`password`，但看不到值；它会生成
`{{username}}` 之类的占位符，工具层在本地替换。YAML 中 `${ENV_NAME}` 仅在整个字符串
就是该占位符时解析，避免意外展开。

文本节点和常规表单字段会在截图前遮盖；若站点把秘密绘制进 Canvas、视频或图片像素，
通用 DOM 遮盖无法识别，应在隔离环境中使用专用测试凭据。

仓库提供公共登录/API 示例、本地无副作用组件契约，以及
[`call-center-outbound.template.yaml`](examples/call-center-outbound.template.yaml)
外呼脱敏模板。模板中的保留域名不能直接运行；请复制到被 Git 忽略的
`examples/private/`，再替换成你的受控测试环境。不要提交内部域名、真实号码或业务凭据。

## Agent 动作空间

- 基础：`navigate`、`click`、`wait`、`screenshot`。`click` 仅用于没有专用语义动作的
  普通控件。
- 表单：`set_text`、`set_checked`、`select_radio`、`key`、`submit`；旧 `type/press`
  仍保留兼容，但不能操作 file input 或绕过状态控件。
- 下拉：`select_option` 支持 native、NG-Zorro/Tinet、Element、Vant、Weiteng 和旧
  ng2-select，覆盖 text/value、搜索、异步、虚拟列表、多选 add/remove 及确认。
- 树和 picker：`choose_path`、`set_datetime`、`scroll_until`。
- 文件和编辑器：`upload_files`、`set_contenteditable`、`set_rich_text`。
  `file_refs` 只能使用 `artifacts` 中声明的名称，例如 `artifact:avatar`。
- 聊天：先 `compose_chat`，再且只能执行一次 `send_chat`。
- 表格和手势：`grid_cell`、`hover`、`context_click`、`double_click`、`drag_drop`。
- 外呼：`start_outbound_call` 接受号码输入框或号码所在行/容器，每次运行最多尝试一次。
- 验证：`assert`、`visual_assert`、`api_request`、`finish`。

target 可组合 `mark_id`、CSS、文本、ARIA、label、placeholder、name、test-id、title 和
role；还可用 `within_css`、`layer`、严格唯一匹配，以及 frame/open-shadow `context`
限定范围。坐标只作为没有 DOM 定位线索时的最后手段。

`assert` 覆盖文本/URL、value、checked、selected、enabled、attribute、count、order、
layer/frame、上传状态、编辑器内容和表格单元格；支持 timeout 与 `stable_for_ms`。
多个可接受文本状态可使用 `text_any_visible`，并用 `|` 分隔候选值。

系统不接受自由代码或 Shell 动作。在 `finish(passed)` 前，最后一个副作用动作之后必须
出现新的成功 Web/API 确定性断言，或置信度不低于 0.8 且提供截图证据的视觉断言；
`finish(passed)` 还须把这些断言的步骤 index 写入 `basis_observation_ids`。
视觉断言默认可用，可在测试规格中设置 `allow_visual_assertions: false` 禁用；能用
DOM/API 验证时应优先使用确定性断言。视觉 verdict、证据和 confidence 由当前 Brain
基于截图给出，不是独立视觉裁判或像素基线对比。

## 成功轨迹记忆回放

第一次运行仍由模型逐步规划。只有最终状态为 `PASSED`、存在成功的确定性 Web/API
断言，而且动作能够稳定重定位时，系统才会原子保存安全轨迹前缀。第二次运行同一用例会先
校验 route/query/hash、页面与 layer 特征、上下文、目标唯一性和前置状态，并把历史目标
重新绑定到当前 DOM 的 `mark_id`；匹配的步骤直接执行，不调用模型。

轨迹使用“格式版本、用例名称、目标、起始地址、允许主机和变量名”的哈希精确索引，不做
向量相似匹配，因此不会把相似但不同的用例混用。轨迹只保存变量占位符、无查询参数 URL、
哈希化 query/hash、页面特征、元素签名、动作及脱敏后的前后状态，不保存变量值、完整页面
正文或点击坐标。外呼、发送、上传、修改型 API、裸 click、drag、坐标动作和视觉断言不会
被确定性回放；安全前缀之后由模型继续规划。

页面或目标失配、回放动作失败时，剩余轨迹立即停用，当前快照和已有执行记录交回模型自愈。
每个回放步骤一次运行最多执行一次；失败运行不会覆盖已有成功轨迹，回退后再次通过则刷新
轨迹。报告中的每一步会标记 `system`、`model` 或 `replay` 来源，并汇总模型调用数和回放
命中数。

默认配置：

```dotenv
TEST_AGENT_TRAJECTORY_REPLAY_ENABLED=true
TEST_AGENT_TRAJECTORY_MATCH_THRESHOLD=0.35
TEST_AGENT_TRAJECTORY_MIN_STEPS=2
```

轨迹默认存放在 `.test-agent/memory/trajectories`。配置变化或页面大改时可用 `--fresh`
临时跳过旧轨迹；本次成功后会学习并覆盖新轨迹。

## 检索长期记忆

成功动作会自动写入 Chroma。也可以预置业务知识、缺陷模板或历史定位经验：

```powershell
test-agent remember "结算页的提交按钮在灰度环境可能显示为「确认订单」" --kind locator
test-agent remember "BUG-142：Safari 下优惠券弹窗偶发遮挡支付按钮" --kind defect
```

数据默认以明文存放在 `.test-agent/memory`。当前 embedding 是 384 维本地词元 feature
hashing，适合词汇相似经验检索，不等同于神经语义 embedding。`remember` 不做规格变量
脱敏，禁止写入密码、令牌或个人数据。

## 运行产物

```text
artifacts/<run-id>/
├── run.json
├── report.html
├── screenshots/
│   ├── step-001-raw.png
│   └── step-001-som.png
└── allure-results/
```

安装 Allure CLI 后可查看：

```powershell
allure serve artifacts\<run-id>\allure-results
```

报告保存的是简短、可审计的决策摘要，不要求或记录模型私有思维链。步骤截图在动作执行前
采集，HTML 会引用同一运行目录中的截图文件；移动报告时应保留完整运行目录。

## 开发验证

```powershell
ruff check .
mypy src
pytest --cov=test_agent
python -m build
```

真实浏览器契约页覆盖 overlay 重复文本、Tinet/Ant、Element/Vant、Weiteng/ng2-select、
虚拟列表、iframe、Shadow DOM、隐藏上传、picker、树、CodeMirror、TinyMCE、表格和手势：

```powershell
pytest tests/test_browser_contract.py
```

若没有显式 ChromeDriver，可设置 `TEST_AGENT_RUN_BROWSER_CONTRACTS=1` 允许 Selenium
Manager 获取驱动。完整覆盖范围与 P2 限制见
[前端组件兼容矩阵](docs/component-compatibility.md)。契约页与无密钥浏览器验证见
[5 分钟：无需模型密钥](#5-分钟无需模型密钥)；带模型的本地 Agent 契约见
[配置模型并运行 Agent](#配置模型并运行-agent)。

仓库内的 GitHub Actions 会执行相同的静态检查与单元测试。真实 VLM 与浏览器测试应在
具备 API Key、浏览器和受控测试环境的独立 CI job 中运行，避免对 Pull Request
默认开放密钥。

## 已知限制

- 组件兼容是 DOM 家族级启发式兼容，不代表对每个框架版本完成认证。
- closed Shadow Root、Canvas/WebGL、地图、BPMN、复杂媒体和图片裁剪没有通用确定性
  操作适配。
- `allowed_hosts` 约束 Agent 顶层导航和 API 请求，但不能拦截页面自身的子资源、XHR、
  WebSocket、新窗口或下载。
- Chrome 合成契约页是默认真实浏览器验证范围；Firefox/Edge 启动支持不代表等价覆盖。
- API Hand 不共享浏览器 Cookie，目前只提供状态码和正文包含断言。
- 轨迹、长期记忆和报告是本地明文数据，没有加密、签名、保留策略或并发写锁。
- 批次当前顺序执行各目标，不提供分布式调度、并发执行或 LangGraph checkpoint 恢复。

更多实现边界见[系统架构的已知限制](docs/architecture.md#11-已知架构限制)。

## 参与项目

- 提交 Bug、功能建议或 Pull Request 前，请阅读[贡献指南](CONTRIBUTING.md)。
- 安全问题请按[安全策略](SECURITY.md)私密报告，不要公开凭据或利用细节。
- 社区互动遵循[行为准则](CODE_OF_CONDUCT.md)。
- GitHub 仓库 About 建议描述：`YAML-driven AI test agent for real browsers and APIs`；
  Topics 建议：`ai-testing`、`e2e`、`gui-agent`、`langgraph`、`selenium`、`vlm`。

本项目采用 [MIT License](LICENSE)。
