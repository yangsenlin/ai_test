# 前端组件兼容矩阵

本矩阵按运行时 DOM 家族描述 Test Agent 的能力。兼容性来自通用语义动作和结构识别，
不代表对某个业务页面做了硬编码；业务前端无需修改。

## 目标与上下文

- 已覆盖：CSS、文本、ARIA、label、placeholder、name、test-id、title、role 和快照 mark。
- 已覆盖：`within_css` 范围、严格唯一匹配、最上层 overlay、同源及允许主机 iframe、
  open Shadow Root，以及嵌套上下文。
- 已覆盖：value、checked、selected、expanded、disabled、readonly、focused、
  editable、hit-test 和 layer 状态感知。
- 限制：closed Shadow Root 无法穿透；跨域 iframe 必须在用例 allowlist 中，且浏览器
  安全策略仍可能限制访问。

## 选择器家族

### Native

- `<select>` 单选、多选、按 text/value/index 选择。
- 多选支持 replace/add/remove，并验证最终选中值。

### NG-Zorro / Tinet 11 与 14

- `nz-select`、`tinet-select`、Ant overlay、异步选项、搜索、多选和显式确认。
- 通过 `aria-controls` / `aria-owns` 绑定 opener 与 popup；支持虚拟滚动。
- 绑定电话等 input-group 组合控件使用真实组件结构，无页面 ID 硬编码。

### Element / Vant

- Element select/dropdown/cascader 与 Vant field/picker/action-sheet。
- 支持禁用项过滤、滚轮 picker、确认按钮和最终值验证。

### Weiteng / 旧 ng2-select

- `weiteng-select`、single/multi filter select、dropdown menu。
- 支持选中值读取、异步弹层和 add/remove。

## 高频语义动作

- 表单：`set_text`、`set_checked`、`select_radio`、`key`、`submit`。
- 树与级联：`choose_path` 按完整祖先路径展开、选择、勾选或取消。
- 日期时间：`set_datetime` 使用 ISO 值，覆盖 native、Ant/Tinet、Element、Vant、
  flatpickr 和 range。
- 虚拟列表：`scroll_until` 按容器逐段滚动并在每次滚动后重新定位。
- 上传：`upload_files` 只接受规格中声明的 artifact，直接操作隐藏 file input，
  验证队列、进度和成功文本。
- 编辑器：普通 contenteditable、CodeMirror、TinyMCE iframe 和 open Shadow Root。
- 聊天：`compose_chat` 后只允许一次 `send_chat`。
- 表格：`grid_cell` 按业务 row key/row text 与列名定位，覆盖固定列和虚拟行。
- 手势：hover、右键、双击、同上下文 drag/reorder。

## 断言与回放

- 断言覆盖：文本、URL、value、checked、selected、enabled、attribute、count、order、
  layer/frame、上传完成、编辑器内容和表格单元格。
- 所有断言支持 timeout；状态易抖动时可配置 `stable_for_ms`。
- 轨迹只回放 read/idempotent 安全前缀，并校验页面、上下文、唯一目标及前后状态。
- 外呼、发送、上传、修改型 API、裸 click、drag 和视觉断言不会自动回放。

## 首轮明确不做的专项控件

以下 P2 控件已保留新 action/adapter 的扩展位置，但没有宣称通用可操作：

- BPMN/流程设计器。
- 地图和地理围栏。
- Canvas/WebGL 图表中的数据点交互。
- 图片裁剪、复杂标注器。
- 音视频播放器的时间轴与媒体设备控制。

这些控件仍可做截图和视觉断言；需要确定性操作时，应增加独立 adapter 和专用契约夹具，
不能退回页面坐标硬编码。

## 验证依据

- 单元测试覆盖 schema、工具分发、风险分类、重绑定和故障注入。
- `tests/fixtures/ui-contract.html` 是无外部服务的本地契约页。
- `tests/test_browser_contract.py` 使用真实 Chrome/Selenium 验证 overlay 重复文本、
  六类 select、虚拟列表、iframe、Shadow DOM、隐藏上传、picker、树、CodeMirror、
  TinyMCE、表格和手势。
- 未配置 ChromeDriver 时契约测试会跳过；可设置
  `TEST_AGENT_RUN_BROWSER_CONTRACTS=1` 允许 Selenium Manager 获取驱动。
