# 系统架构

本文描述 Test Agent System 0.1.x 的实际实现、数据流、安全边界与扩展方式。项目仍处于
Alpha 阶段；本文只声明仓库当前具备的能力，不把选择器启发式或模型判断描述为确定性保证。

## 1. 设计目标

Test Agent System 将自然语言测试目标转换为受约束的结构化动作，并在真实浏览器或 HTTP
接口上执行。核心目标是：

- 使用 LLM/VLM 理解动态页面和业务目标，而不是把 YAML 变成固定步骤脚本。
- 所有动作先经过 Pydantic Schema 校验，再进入本地策略与工具层。
- 在每个动作后重新观察页面，失败时基于最新状态进行有限次数的自愈。
- 优先使用可验证、可重定位的语义动作；将外呼、发送、上传等高风险动作放入专用路径。
- 对已成功用例回放安全的确定性前缀，减少重复模型调用。
- 输出可审计的动作摘要、观察结果、截图和测试报告，不保存模型私有思维链。

非目标包括通用 RPA 录制器、任意代码执行器、浏览器网络沙箱、视觉基线平台和多租户执行
服务。

## 2. 总体结构

```mermaid
flowchart TB
    Spec[YAML 测试目标] --> Config[配置与变量解析]
    Config --> Engine[LangGraph ReAct Engine]
    Engine --> Perception[Perception / Grounding]
    Perception --> DOM[精简 DOM 与控件状态]
    Perception --> SOM[脱敏截图与 Set-of-Mark]
    DOM --> Brain[LLM / VLM Brain]
    SOM --> Brain
    Memory[(Chroma 检索记忆)] <--> Engine
    Trajectory[(版本化安全轨迹)] <--> Engine
    Brain --> Schema[Pydantic 结构化动作]
    Schema --> Policy[策略与变量本地替换]
    Policy --> Browser[Selenium Browser]
    Policy --> API[Requests API]
    Browser --> Observation[Observation]
    API --> Observation
    Observation --> Engine
    Engine --> Report[JSON / HTML / Allure]
```

每个 `AgentEngine` 按单个测试目标、单进程、同步方式执行。`batch` 命令会创建独立
Engine，按稳定顺序执行多个目标并聚合报告，不并发共享浏览器。Web 与 API 可以出现在
同一个目标中，但 Selenium 和 Requests 使用独立会话，不自动共享 Cookie 或认证状态。

## 3. 代码边界

### 配置与公共模型

- `src/test_agent/config.py`
  - 从 `TEST_AGENT_*` 环境变量和当前工作目录的 `.env` 加载运行配置。
  - 读取 YAML `TestSpec`，解析完整字符串形式的 `${ENV_VAR}`。
  - 解析受控上传 artifact 路径并构造允许主机集合。
- `src/test_agent/schemas.py`
  - 定义测试动作、目标、快照、观察、运行结果和轨迹格式。
  - `AgentDecision` 是 Brain 与执行层之间的唯一结构化协议。

### 编排与决策

- `src/test_agent/engine.py`
  - 创建运行目录和资源。
  - 构建 `perceive → decide → execute` LangGraph 状态机。
  - 管理步骤上限、连续失败、自愈、终止、记忆和轨迹学习。
- `src/test_agent/coverage.py`
  - 从本 run 记录编译有界覆盖投影：页面/弹层、成功断言 id、新鲜断言、副作用和高风险动作配额。
  - `compile_finish` 要求 `finish(passed)` 引用成功断言的 observation id；检索记忆不能作为证据。
- `src/test_agent/batch.py`
  - 从文件和目录稳定发现、排序并去重 YAML 规格。
  - 逐个创建隔离 Engine，支持失败继续和 fail-fast，并汇总批次状态。
- `src/test_agent/model.py`
  - 定义 `AgentBrain` 协议。
  - 适配 OpenAI-compatible、Anthropic 和阿里云百炼。
  - 把测试目标、变量名、覆盖投影、精简页面、最近步骤、检索记忆和 SoM 截图交给模型。
- `src/test_agent/perception.py`
  - 采集页面快照、脱敏截图并生成 Set-of-Mark 标注图。

### 策略与执行

- `src/test_agent/tools.py`
  - 在本地解析 `{{variable}}`，不把变量值加入模型上下文。
  - 分发浏览器动作和 API 请求。
  - 执行允许主机、上传来源、单次外呼、单次发送和富文本等策略。
- `src/test_agent/browser.py`
  - Selenium 浏览器生命周期、元素定位、语义动作、断言和快照实现。
  - 当前大部分组件兼容启发式集中在该文件，是主要维护热点。
- `src/test_agent/ui/context.py`
  - 按显式上下文链进入 iframe 和 open Shadow Root。
- `src/test_agent/ui/overlay.py`
  - 发现已知 dialog、drawer、listbox、menu 和 popup 的最上层可见弹层。
- `src/test_agent/ui/locator.py`
  - 在 document、element 和 shadow scope 中统一查询及去重。
- `src/test_agent/ui/adapters.py`
  - 定义 Native、Ant/Tinet、Element、Vant、Weiteng、Legacy select 家族选择器。

### 状态、记忆与报告

- `src/test_agent/memory.py`
  - 使用 384 维 feature hashing 和 Chroma 余弦距离保存本地检索记忆。
  - 这是基于词元的相似检索，不是外部神经网络 embedding。
- `src/test_agent/trajectory.py`
  - 保存版本化成功轨迹、安全风险分类、页面签名、目标重绑定及前后状态校验。
- `src/test_agent/report.py`
  - 生成单用例 `run.json`、HTML 和 Allure-compatible 结果。
  - 生成批次 `batch.json`、聚合 HTML，并合并各用例 Allure 结果。
- `src/test_agent/cli.py`
  - 暴露 `run`、`batch`、`remember` 和 `doctor` 命令。

## 4. 一次运行的生命周期

```mermaid
sequenceDiagram
    participant CLI
    participant Engine
    participant Trajectory
    participant Perception
    participant Brain
    participant Tools
    participant Target as Browser/API
    participant Report

    CLI->>Engine: TestSpec + Settings
    Engine->>Trajectory: 按精确 key 加载安全轨迹
    opt 存在 start_url
        Engine->>Target: system navigate
    end
    loop 未终止且未超过限制
        Engine->>Perception: capture
        Perception-->>Engine: DOM + 状态 + 脱敏 SoM
        alt 轨迹页面与目标仍匹配
            Engine->>Trajectory: rebind replay step
            Trajectory-->>Engine: replay decision
        else 无有效回放
            Engine->>Brain: 目标 + 变量名 + 页面 + 最近记录
            Brain-->>Engine: schema-validated decision
        end
        Engine->>Tools: execute(action)
        Tools->>Tools: 策略检查 + 本地变量替换
        Tools->>Target: 语义动作或 HTTP 请求
        Target-->>Tools: 执行结果
        Tools-->>Engine: Observation
    end
    Engine->>Trajectory: 通过时保存可回放安全前缀
    Engine->>Report: RunResult + StepRecord
    Report-->>CLI: JSON / HTML / Allure
```

具体过程：

1. `load_test_spec()` 校验目标并解析环境变量；`start_url` 和 `api_base_url` 至少存在一个。
2. Engine 创建 `artifacts/<run-id>`，按规格内容计算轨迹 key。
3. Web 目标启动浏览器，并把打开初始地址记录为 `system` 动作。
4. Perception 在动作前采集页面；因此步骤报告关联的截图表示该动作执行前的状态。
5. `decide` 优先重绑定安全轨迹，无法匹配时才调用 Brain，并传入确定性覆盖投影。
6. Brain 每轮只能返回一个 Schema 中声明的动作。
7. Tools 在本地解析秘密变量并执行策略检查；异常转成失败 Observation。`finish(passed)` 必须引用本 run 中、且位于最新成功副作用之后的成功断言 observation id；旧轨迹回放可按新鲜断言自动补全引用。
8. 失败 Observation 和新页面进入下一轮。连续失败或总步骤达到阈值后安全终止。
9. 最终通过且存在成功确定性断言时，系统才会保存满足条件的轨迹前缀。
10. 浏览器和内部创建的记忆资源关闭后生成报告。

### 批量生命周期

`test-agent batch` 先展开输入文件和目录，只接受 `.yaml`/`.yml`，按规范化路径排序并去重。
每个规格通过新的 `AgentEngine` 顺序执行，因此单用例浏览器和运行目录保持隔离，本地记忆
与安全轨迹则通过配置路径持续复用。

默认单个用例失败或启动错误不会阻断后续用例；`--fail-fast` 会停止调度并把剩余规格记为
跳过。批次状态按“错误优先于失败，失败/跳过优先于通过”汇总。最后写入批次 JSON、带单
用例链接的 HTML，并把每个运行目录中的 UUID Allure 文件复制到批次结果目录；没有产生
单用例 Allure 文件的启动错误会生成一个 synthetic `broken` 结果。

## 5. 感知、定位与组件适配

页面快照记录 URL、标题、viewport、可见交互元素、活动弹层和有限深度的上下文。元素可包含
文本、ARIA、label、placeholder、value、checked、selected、expanded、disabled、
readonly、focused、editable、hit-test、bounds 和 `mark_id`。

`ElementTarget` 可以组合：

- `mark_id`、CSS、文本、ARIA、label、placeholder、name、test-id、title、role。
- `within_css` 局部范围与 strict 唯一匹配。
- `layer=auto|top|any` 弹层策略。
- frame/open-shadow 上下文链。
- 只在没有稳定 DOM 线索时使用的坐标。

选择器之外的复杂控件使用语义动作，例如 `select_option`、`choose_path`、`set_datetime`、
`upload_files`、`set_rich_text` 和 `grid_cell`。这些兼容性依据 DOM 家族和契约页验证，
不是对任意框架版本的认证。详细范围见
[前端组件兼容矩阵](component-compatibility.md)。

## 6. 动作、风险与终止

动作大致分为：

- 读取/验证：等待、截图、确定性断言。
- 幂等写入：设置文本、复选框、单选、下拉、日期和部分编辑器内容。
- 条件动作：普通点击、提交、导航、上传、拖拽等。
- 外部副作用：聊天发送、外呼和修改型 API。

风险分类用于控制轨迹回放，并不证明业务后端真实幂等。外部副作用动作不会进入确定性回放。
`finish(passed)` 必须引用本 run 成功断言的 `basis_observation_ids`（步骤 index），且至少一条引用发生在最新成功副作用之后。视觉断言由当前
Brain 根据截图给出判断，不是独立视觉裁判或像素基线对比；可使用
`allow_visual_assertions: false` 禁用。检索记忆只作为定位提示，不能写入 finish 证据。

## 7. 两类记忆

### 检索记忆

成功模型动作和 `test-agent remember` 写入 Chroma。查询采用本地词元 feature hashing，
适合复用定位经验、业务规则和缺陷提示。Chroma 初始化失败时，Engine 会退化到本次运行的
内存存储。

### 成功轨迹

轨迹使用规格格式版本、名称、目标、URL、允许主机、变量名、artifact 名等生成精确 key，
不包含变量值。回放前会检查页面 URL 组成、页面/弹层特征、上下文、目标唯一性和部分前置
状态，再把历史目标绑定到当前 `mark_id`。

轨迹只保存安全前缀。页面漂移、目标歧义、动作失败或后置状态不符时，剩余回放立即停用并
回到模型。轨迹是本地明文可信状态，当前没有签名、加密或跨进程写锁。

## 8. 安全与信任边界

当前硬约束：

- 顶层浏览器 URL 和 Agent 发起的 API 请求必须属于规格允许主机。
- API 请求不自动跟随重定向。
- 模型只接收变量名，变量值在 Tools 中替换，并对常见文本、截图和报告做最佳努力脱敏。
- 上传只能引用规格声明的 artifact，并受文件存在性和大小限制。
- 外呼和聊天发送使用专用动作及单次尝试策略。
- 系统没有自由 Shell、Python 或 JavaScript 动作。

当前限制：

- 主机 allowlist 不是网络沙箱，不能拦截页面自身的子资源、XHR、WebSocket、新窗口或下载。
- 页面内容“不可信”的处理主要依赖系统提示，不能提供完整的提示注入隔离。
- Canvas、图片、视频和 CSS 渲染内容中的秘密无法由普通 DOM 遮盖可靠识别。
- `remember` 的输入会明文进入本地 Chroma，调用者必须自行避免写入秘密。
- 轨迹、记忆和报告默认以本地明文存储。

运行不可信页面或真实副作用测试时，应使用隔离账号、容器/虚拟机、代理或 CI 出站策略，
并限制模型供应商、测试数据和 artifact 的访问范围。漏洞报告方式见
[安全策略](../SECURITY.md)。

## 9. 扩展方式

现有构造注入点包括：

- `AgentBrain`：接入新的结构化模型适配器。
- `BrowserController` / `browser_factory`：替换浏览器执行层或注入测试替身。
- `MemoryStore`：替换长期记忆实现。
- `TrajectoryStore`：替换轨迹存储。
- `ReportWriter`：替换报告输出。
- select family 选择器映射：增加新的下拉 DOM 家族。

新增动作通常需要同步更新：

1. `schemas.py` 的动作模型和判别联合。
2. `model.py` 的动作使用约束。
3. `tools.py` 的策略与分发。
4. `BrowserController` 协议和具体实现（若为 Web 动作）。
5. `trajectory.py` 的风险分类。
6. 单元测试、真实浏览器契约页和兼容矩阵。

当前没有 Python entry point 或运行时插件发现机制。tree、picker、editor、grid 等适配仍在
`SeleniumBrowser` 内部；将其拆分为独立 adapter 是后续可维护性工作的重点。

## 10. 验证结构

- 单元测试覆盖 Schema、工具策略、Engine、批量调度/聚合、自愈、脱敏、轨迹和 UI 定位
  辅助。
- `tests/fixtures/ui-contract.html` 提供不依赖业务系统的合成组件契约页。
- `tests/test_browser_contract.py` 使用真实 Chrome/Selenium 验证高频组件交互。
- GitHub Actions 默认执行 Ruff、MyPy、单元测试和包构建。

契约页模拟常见 DOM 结构，但不加载所有真实框架版本。Firefox、Edge、真实模型、真实外部
API、Chroma 并发和真实业务 E2E 不在默认公开 CI 的保证范围内。

## 11. 已知架构限制

- 批次只提供顺序调度，没有并发/分布式执行、检查点恢复或取消 API。
- closed Shadow Root、Canvas/WebGL、地图、BPMN、复杂媒体和图像裁剪缺少确定性适配。
- overlay 发现依赖已知选择器，未知框架或跨上下文 z-index 可能需要专用 adapter。
- API 断言仅覆盖状态码和正文包含，不支持 JSONPath、Schema、响应字段提取或动态变量。
- `timezone` 当前只记录在结果中，不执行日期时区换算。
- HTML 报告引用同目录截图，不是可脱离附件独立分发的单文件报告。
- 本地状态没有加密、保留策略和并发写锁。
