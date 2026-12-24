# Aivela V3 — 全软件覆盖与通用桌面操作开发指导计划

版本：v1.0 · 日期：2026-12-24 · 角色：软件架构师 / 技术负责人  
适用范围：Aivela、Freefall Windows（共享 `freefall` 运行时模块）  
基线：Aivela `dev` @ `6b4ba85`，Freefall Windows `dev` @ `d7fc785`；V3 第一至第三轮已合入 `dev`（`main` 未改动）。

> 本文是开发指导计划，不是能力声明。所有对外表述以真实运行证据和 `docs/website-claims.md` 为准；未验证能力不得宣传为“已支持所有软件”。

---

## 1. 目标与原则

### 1.1 目标

让 Aivela / Freefall 在 **Windows 10/11** 上对尽量广泛的软件形成可验证、可回退、可扩展的桌面操作覆盖：

1. **结构化直连优先**：UIA、MSAA、Win32、COM、DOM、应用 API 能读能写就用它们；
2. **专用适配器补齐**：Office、浏览器、Electron/WebView2、Java/SAP、终端/文件等由插件化 Adapter 提供内容级能力；
3. **视觉兜底**：结构化信息不足或缺失时，按需截图 → 本地 UI 解析/OCR/grounding → Set-of-Marks → 坐标投影 → 受控动作 → 回读核验；
4. **统一安全与核验**：所有动作仍经过 Gateway 授权、attempt/scope/revision 栅栏、写前 Journal、确认、停止与结果核验；
5. **可量化覆盖**：每个软件/任务有 A/B/C/D 覆盖等级、测试记录、失败分类和降级行为，而不是口头“任意软件”。

### 1.2 不做的事（非目标）

- 不声称或承诺 100% 操作所有软件；UAC 安全桌面、锁屏、DRM/反作弊游戏、部分安全软件、反自动化策略和完全自绘且无辅助功能接口的程序必须明确降级/人工接管。
- 不绕过 Windows 安全边界、不注入受保护进程、不进行反检测/stealth/anti-bot 绕过、不规避第三方软件许可或服务条款。
- 不引入新的独立 Agent 框架替换现有 `TaskController` / `OpenCode` / `Gateway` / `Journal`；复用 Cua、Office COM、Playwright 等底层能力。
- 不把视觉模型输出当作权限；截图/上传云端视觉模型必须经过用户配置与明确授权，默认本地处理。
- 不默认打包大模型权重；第三方代码、模型权重、数据集分别核查许可证、版本、体积和硬件需求。

---

## 2. 现状与差距

### 2.1 已有基础（可直接复用）

| 能力 | 现有实现 | 状态 |
|---|---|---|
| 结构化桌面驱动 | 外部 `cua-driver` 0.82.1（MIT）：Win32/WPF/WinUI/UWP/Electron/Chromium、UIA/MSAA、合成输入 | 固定外部依赖，已验证部分 Windows 应用；需能力探测与批量/后台动作探测 |
| Gateway/安全 | `freefall.computer_use.gateway`：授权、写栅栏、最终派发栅栏、确认令牌、Journal、PresentationHub | 有单测与 V2 真机证据 |
| Office | `drivers/office.py`：COM STA worker、Excel/Word 读写/公式/段落/表格/保存；隔离真机冒烟通过 | 未接入 Gateway/MCP/Journal/确认/UI |
| 受管浏览器 | `drivers/browser.py`：Playwright 临时隔离 profile、DOM 结构化、`BrowserUrlPolicy` 授权域名策略 | 真机仅 localhost；真实外部站点未验证 |
| 连续语音/播报 | `audio/streaming.py`（EnergyVAD + sherpa-onnx 2.0.4 双语模型）、`audio/tts.py`（SAPI）、`LiveTurnController` | 真实麦克风已实测；未接入 UI/任务执行 |
| 上下文 | `context.py`：ContextProjection、指代解析、`sync_registry`；`presentation.py` 标注 `response_id` | 未接实时 WinEvent/Office/浏览器及 overlay 全链路 |
| 调度 | `resources.py`：读共享/写互斥/物理输入独占/未知资源串行 | 未接入 Gateway/生产并行任务 |
| 事件 | `events.py`：统一 envelope、seq、snapshot/resync、attempt_id 约束 | 未接入 TaskControl watch/PresentationHub 生产者 |
| 验证 | Aivela V3 + V2 回归 129 passed；Freefall 同步共享测试 92 passed；Office 隔离冒烟通过 | 缺真实跨应用/OSWorld/WindowsAgentArena 证据与大模型端到端 |

### 2.2 核心差距

1. 没有统一的 **App Capability Profile** 与 adapter 插件协议；不同应用能力散落在 UIA/COM/浏览器/事件特殊分支。
2. Office 内容适配器、浏览器授权策略、上下文投影、语音/TTS 尚未贯通到模型工具面、Gateway/Journal/确认和 UI。
3. 缺少 **视觉兜底**：无 OmniParser/OCR/Set-of-Marks、无结构化↔视觉融合、无跨 DPI 坐标统一映射。
4. 真实用户软件矩阵与大规模自动化基准缺失；当前证据以单测/组件测试和小范围真机任务为主。
5. 事件流、资源调度、性能指标未接入生产 watch/UI；多任务并行（P1）未开放。
6. V3 UI（连续语音/字幕/任务多任务/Office/视觉状态/权限）尚未接入客户端；安装包尚未打包 ASR 模型。

---

## 3. 总体架构

### 3.1 分层架构

```text
                       ┌──────────────────────────────┐
 用户 (语音/文字/指向) →│ Aivela Rust/Tao/Wry UI + Live │
                       └──────────────┬───────────────┘
                                      │ 事件快照/增量 (EventStream)
                       ┌──────────────▼───────────────┐
                       │ LiveTurnController / OpenCode │  ← DeepSeek 文本规划
                       └──────────────┬───────────────┘
                                      │ 结构化工具调用（不绕过授权）
                       ┌──────────────▼───────────────┐
                       │ TaskControl / TaskController  │
                       │ 任务状态、revision、资源许可   │
                       └──────────────┬───────────────┘
                                      │
                       ┌──────────────▼───────────────┐
                       │ ComputerUseGateway            │
                       │ 授权·确认·Journal·栅栏·核验    │
                       └──────┬───────────────┬───────┘
                              │               │
              ┌───────────────▼───┐     ┌─────▼────────────────┐
              │ Adapter Router    │     │ ContextProjection     │
              │ AppProfile/Probe  │     │ / Reference Resolver  │
              └───────┬───────────┘     └──────────────────────┘
                      │
      ┌───────────────┼────────────────┬──────────────────┐
      ▼               ▼                ▼                  ▼
 L1 结构化适配     L2 专业适配器     L3 视觉兜底        L4 降级/接管
 Cua Driver        Office COM        OmniParser v3     明确原因/人工步骤
 UIA/MSAA/Win32    Browser CDP       OCR + SoM          不伪造成功
 WPF/WinUI/UWP     WebView2/Electron 可选 VLM grounding
```

### 3.2 覆盖等级与产品行为

| 等级 | 定义 | 判定依据 | 产品/文档行为 |
|---|---|---|---|
| **A · 结构化直连** | UIA/COM/DOM/API 完整可读写，可稳定核验 | AppProfile + 3 次以上真机/隔离运行通过 | 可标注“已验证支持”并附范围 |
| **B · 专用适配器** | 通过专用 Adapter（Office/WebView2/Java 等）获得内容级能力 | Adapter 契约测试 + 真实应用运行证据 | 标注适配器版本与适用应用版本 |
| **C · 视觉兜底** | 截图/OCR/grounding 可操作，置信度较低或需确认 | Grounding 评测 + 回读核验通过率 | 标注“视觉模式”，UI 提示可能需确认/更慢 |
| **D · 需人工接管** | 安全边界/无权限/自绘/DRM/反自动化等 | 探测或运行失败有明确原因 | 说明原因并给出人工操作步骤，不静默失败 |

**原则：不能把 D 级包装成 C 级或 A 级；同一软件不同任务可处于不同等级。**

### 3.3 统一 Adapter 协议

新增建议包：`src/freefall/computer_use/apps/`

```python
class AppAdapter(Protocol):
    app_id: str
    priority: int
    def probe(self, window: WindowInfo, driver_caps: dict) -> AppCapabilities: ...
    async def observe(self, ctx: TaskContext, window_id: str, *,
                      query: str | None = None) -> Observation: ...
    async def act(self, ctx: TaskContext, action: ActionSpec) -> ActionResult: ...
    async def verify(self, ctx: TaskContext, expect: VerifySpec) -> Verification: ...
    def invalidate(self, *, window_id: str | None = None,
                   document_id: str | None = None, reason: str = "") -> None: ...
```

要求：
- Adapter 只产出统一数据模型（plain data），不得跨线程传递 COM/Playwright/驱动对象；
- 所有写动作仍由 Gateway 完成授权、确认、Journal、最终派发栅栏；Adapter 不自行决定“成功”；
- Adapter 失败返回结构化原因（`unsupported` / `stale` / `disabled` / `ambiguous` / `timeout` / `policy_refused` / `unknown`）；
- Adapter 版本、适用应用版本、所需权限、配置写入 manifest，并由 `reuse-manifest.md` 记录来源/许可证。

### 3.4 App Capability Profile

```json
{
  "app_id": "excel",
  "executable": "EXCEL.EXE",
  "framework": "office-com",
  "coverage": "B",
  "adapters": ["office-excel", "cua-uia", "visual-fallback"],
  "capabilities": ["read_range", "read_formula", "write_formula", "save", "selection"],
  "probe": {
    "uia_nodes": 0,
    "msaa": false,
    "com_progid": "Excel.Application",
    "cdp": false,
    "custom_drawn_ratio": 0.0
  },
  "verified_on": "2026-12-24",
  "verified_evidence": "docs/v3/runs/v3-office-com-2026-12-24.json",
  "known_limits": ["not wired to Gateway/MCP yet", "no PPT/PDF adapter"],
  "fallback_order": ["office-excel", "cua-uia", "visual-fallback", "handoff"]
}
```

Profile 持久化在 `docs/v3/app-profiles.json`（或用户本地 `%APPDATA%\Aivela\profiles.json` 的覆盖层）；运行时优先用用户/版本探测结果，不假设静态表永远有效。

### 3.5 坐标与实体模型

- 统一 `entity_id`：窗口 + 文档/标签页/导航身份 + 应用实体指纹；窗口关闭、文档切换、导航、身份复用时失效。
- 坐标空间：`global_physical_px` / `global_dip` / `window_viewport` / `document_logical` / `browser_viewport`；跨空间必须提供显式变换（已有 `context.project_bounds` 约束）。
- 视觉候选与结构化实体通过 `entity_id ↔ bbox` 融合：`merged_candidate = {entity_id, source, revision, bbox, coordinate_space, confidence, validity}`。
- 多屏/混合 DPI：进入动作前统一转换到目标窗口物理像素，并用新鲜观测核对；无法确认缩放时返回 `reobserve`，不猜测。

---

## 4. 工作流与模块开发计划

### WP-A：能力探测与 Adapter 路由（P0）

**目标**：任何窗口在操作前先回答“用什么方式操作、覆盖等级、失败怎么降级”。

**新增/修改**：
- `src/freefall/computer_use/apps/profile.py`：`AppCapabilities`、`AppProfile`、等级计算；
- `src/freefall/computer_use/apps/registry.py`：`AdapterRegistry`（按 app_id/executable/framework 匹配，优先级 fallback）；
- `src/freefall/computer_use/apps/probe.py`：`CapabilityProbe`（UIA/MSAA 节点统计、COM ProgID、CDP/WebView2/Electron 检测、密码/自绘特征、管理员/安全桌面提示）；
- `scripts/acceptance/v3_app_probe.py`：输出 `docs/v3/app-coverage.json`；
- `docs/v3/app-profiles.json` 初始表：Notepad、Calculator、Explorer、Settings、Edge/Chrome、Excel、Word、VS Code、VLC、Paint、一个 Electron 应用、一个自绘/WebView2 测试窗口。

**验收**：
- 对 10+ 应用输出 A/B/C/D 等级、可用 adapter、阻塞原因；
- 探测不打开用户文档、不提交写操作、不读取密码字段值；
- 应用窗口切换/版本变化后能力缓存失效。

### WP-B：结构化适配器补齐与工具面接入（P0）

**目标**：把已有专用能力真正接入模型可用的 Gateway/MCP/Journal/确认/UI。

**任务**：
1. **Office Adapter 接入**
   - 在 `task_control.py` / `mcp.py` 增加封闭枚举工具（如 `desktop_office_read`、`desktop_office_act`，禁止 shell/任意 COM 调用）；
   - 经 Gateway `authorize_write`、`on_prepare` Journal、`needs_confirmation`（保存/覆盖/发送等）、最终派发栅栏；
   - Excel：选区/范围值+公式、写值/公式、保存、只读拒绝；Word：段落/标题/表格读取、替换段落、插入表格、保存；
   - 接入 `ContextProjection`：Excel 选区/单元格作为 `selection`/`focus` 源，支持“这个公式”指代；
   - 真实用户测试文档（合成）E2E + 回读核验；不关闭用户 Office 进程。
2. **浏览器真实站点策略**
   - 保留 `BrowserUrlPolicy` 默认 loopback；用户显式授权域名/标签页后支持真实测试站点；
   - DOM 绑定 `frame/tab/document revision`，导航/重定向/弹窗/下载/上传重新检查；
   - 用 Playwright 现有适配器；参考 browser-use/Stagehand 的观察-执行-回读模式，避免引入 AGPL 代码；
   - 用测试账号/公开无害测试页验证，不做真实支付/发送。
3. **Cua 能力矩阵与补充 Adapter**
   - 固定 Cua 0.82.1，探测并记录：结构化观测、窗口 watch、后台语义动作、批量动作、虚拟指针、CDP 标签页绑定、结果核验；
   - UWP/Electron/WebView2/Java/WinForms 等缺口按需补 worker；避免两个驱动同时注入同一窗口；
   - 批量动作逐项授权/检查版本/可停止，失败返回部分成功，不把整批当黑盒。
4. **Office/浏览器/视觉统一错误语义**：`unsupported/stale/ambiguous/needs_confirmation/policy_refused/unknown`。

**验收**：V306、V307、V309、V310 相关自动证据；模型工具面只有封闭工具，无 shell；Journal 对每个写动作有 prepared/terminal；用户文档不被适配器私自关闭。

### WP-C：视觉兜底管线（P0/P1）

**目标**：在结构化信息不足时，让“常规自绘/无 UIA 窗口”也能被操作，并保持可审计与可拒绝。

**模块**：`src/freefall/computer_use/visual/`（或 `drivers/visual.py` + `apps/fusion.py`）
- `capture.py`：授权截图（保持 capture exclusion/最小区域/黑屏窗口策略），DPI/多屏元数据；
- `detector.py`：OmniParser v3（**只用 MIT `icon_detect_v3`** + Florence-2 captioner；禁止旧 AGPL `icon_detect`），输出 interactable regions + captions；
- `ocr.py`：本地 OCR（PaddleOCR Apache-2.0 或 RapidOCR，接入前核对许可证/模型体积），输出文本+bbox+置信度；
- `marks.py`：Set-of-Marks 叠加、限制数量、去重、过滤密码/敏感区域；
- `fusion.py`：视觉 mark ↔ 结构化实体融合；结构化优先，视觉补充；
- `coords.py`：五类坐标空间转换与校验（物理像素/DIP/window/document/browser）；
- `grounding.py`：可选本地 VLM grounding 后端接口（默认关闭；候选 UI-TARS-1.5-7B / OpenCUA-7B / Agent-S 仅作为评估候选，须单独核查权重许可证/硬件/量化后体积）。

**流程**：
1. 探测到结构化不完整/缺失/多次定位失败，且用户授权视觉 → 局部截图；
2. 本地 OmniParser v3 + OCR → 候选 marks；
3. 与 L1 实体匹配；候选冲突 → 追问/确认；安全字段（密码/支付/验证码）不输出文本；
4. 动作仍通过 Gateway（`source="visual"`，置信度/截图区域/坐标空间写入 Journal 证据，不写原始像素内容）；
5. 动作后重新观测+读回核验；无法核验 → `unknown`，不宣称成功；
6. 视觉失败 → 清晰降级提示，记录失败分类供 Profile 更新。

**验收**：一个无 UIA 的自绘测试窗口（如自绘画布/定制控件）上完成“定位→点击/输入→读数回验”最小闭环；错误候选必须触发确认或拒绝；不默认上传任何截图到云端。

### WP-D：运行时、事件与并行调度（P1）

1. **EventStream 接入**：在 TaskControl/PresentationHub/Gateway 关键事件上发布统一 envelope；`attempt_id` 必填执行事件；watch 支持 snapshot + since_seq，缺口自动 resync；UI 重连不丢状态。
2. **ResourceScheduler 接入**：Gateway 根据实际目标推导 window/document/tab/physical/unknown 资源；先接入写互斥与物理输入独占，再开放最多 2 个独立任务并行的配置开关（默认关闭，验证后再开）。
3. **上下文事件化**：WinEvent/焦点/选区/指针/导航/文档切换驱动 `ContextProjection`；Office/Browser adapter 提供 document/tab revision；失效与标注 `response_id` 清理联动。
4. **性能可观测**：按指南记录 audio_first_partial / intent_ready / first_observation / first_dispatch / first_verified / overlay_painted / stop→fence 等；无数据写 `not_measured`，禁止估算冒充实测。

### WP-E：客户端 UI 与设置（P0/P1）

1. 悬浮窗接入 V3 连续会话：明确麦克风开关/波形/临时字幕/final、barge-in、设备错误、静音即停止采集；`running + listening` 同时可见。
2. 多任务折叠列表；任务进度/未知结果/需确认状态；停止/Esc×2 始终可达。
3. 设置：本地 ASR 模型选择/下载/健康检查、音频输入设备、TTS 开关/音量、Office/浏览器授权域名、视觉兜底开关与授权、主题/语言/减少动画/高对比度/DPI。
4. 首次启动：模型密钥配置、连接测试、权限说明、设备检查。
5. 客户端轻量化：隐藏时停止无意义渲染；按需创建设置/历史窗口；同机复测工作集/进程数。
6. 打包：ASR 模型/资源去重与压缩；不把大模型/VLM 默认塞进安装包；模型下载需校验哈希。

### WP-F：评测与验收体系（P0，贯穿）

1. **基准**：
   - 外部：WindowsAgentArena（154 任务、12 类）选核心子集；OSWorld 跨平台参考；ScreenSpot-Pro 用于 grounding 评测（使用前核对仓库/评测版本）；
   - 内部跨应用矩阵：Notepad、Calculator、Explorer、Settings、Edge/Chrome、Excel、Word、VS Code、VLC、Paint、Electron 测试应用、自绘/WebView2 测试窗口、命令行/文件 API。
2. **每场景至少 3 次独立运行**，保留失败；隔离 VM/Windows Sandbox/临时 profile；不污染用户真实文档/账号。
3. **指标**：
   - 任务成功率（按 App/任务类别，pass@3）；
   - A/B/C/D 覆盖等级与证据链接；
   - 结构化比例、视觉兜底触发率、截图字节/图像块数；
   - 首有效反馈延迟 P50/P95、停止到派发栅栏延迟；
   - 误操作/需人工接管/unknown 比例、确认合规率、Journal 完整性；
   - 失败分类：找不到目标、过期、权限/焦点、输入无效、弹窗/导航、超时、模型计划错误、策略拒绝。
4. **负例**：ASR 反转/否定句、重复 final、窗口 ID 复用、选区变化、提示注入、未授权域名、密码字段、COM 不可用、模型超时、音频设备断开、双屏不同 DPI、取消与重启。
5. **发布门槛**：未达 A/B 且无证据的软件只能标 `best-effort / needs verification`；不得进入网站“已验证支持”。

---

## 5. 里程碑与验收门槛

### Phase 0：基线与能力清单（约 1–2 周）
- 完成 `CapabilityProbe` / `AppProfile` 原型、`AppAdapter` 协议草稿；
- 跑当前 10 应用矩阵基线（Aivela 现有 V3 129 测试作为单元回归底线）；
- 输出 `docs/v3/app-profiles.json`、`docs/v3/app-coverage.json`、WindowsAgentArena 子集运行脚本与基线报告。

**退出条件**：每个目标应用有明确等级/阻塞原因/证据路径；团队确认第一批优先应用（Office、浏览器、Electron、自绘测试窗）。

### Phase 1：结构化补强 + 视觉兜底 MVP（约 3–4 周）
- Office 工具面接入 Gateway/MCP/Journal/确认/UI；Excel 选区上下文 + Word 保存核验；
- 浏览器真实授权域名策略 + 测试页 E2E（测试账号）；
- OmniParser v3 + OCR + Set-of-Marks + 坐标投影最小闭环（自绘测试窗口）；
- EventStream 接入 TaskControl watch，视觉事件/Journal 证据采集。

**退出条件**：V306/V307/V308/V309/V310 至少达到部分或全部真实应用证据；视觉兜底无误点越权；Office 写操作 100% 有 Journal + 确认/拒绝路径测试。

### Phase 2：通用性与可靠性（约 4–6 周）
- Adapter SDK/Plugin manifest、UWP/Electron/WebView2/Java/SAP 等缺口 Adapter；
- 可选本地 grounding 模型评估（UI-TARS-1.5-7B / OpenCUA-7B / Agent-S；仅评估后按硬件/许可证决定是否提供下载，不默认打包）；
- ResourceScheduler 接 Gateway，双任务并行开关（默认关闭，证据达标后再开）；
- V3 UI 全面接入（语音/字幕/Office/视觉模式/权限/设置/首次启动）；
- 完整跨应用矩阵 + WindowsAgentArena 子集 3 次重复。

**退出条件**：A/B 覆盖应用无明显回归；C 级应用视觉兜底有准确率/回退曲线；D 级应用明确提示人工接管；性能/失败指标有实测 CSV。

### Phase 3：持续演进（长期）
- 公共 CI/周期性 VM 评测；应用版本升级回归；
- 社区 Adapter/Profile 贡献与审核；SBOM/许可证台账更新；
- 网站/README 仅发布经证据核验的覆盖矩阵；持续把失败分类反馈到 Probe/Adapter/视觉模型选择。

---

## 6. 任务拆解与文件所有权（建议）

| 工作流 | 主要目录/文件 | 交付 |
|---|---|---|
| 架构与 Adapter 协议 | `src/freefall/computer_use/apps/*`、`tests/test_v3_apps*` | Profile/Probe/Registry/Adapter 接口、10 应用矩阵 |
| Office 工具面 | `drivers/office.py`、`gateway.py`、`task_control.py`、`mcp.py`、`tests/test_v3_office*` | 封闭办公工具、Journal/确认/回读 E2E |
| 浏览器真实站点 | `drivers/browser.py`、`gateway.py`、`tests/test_v3_browser*` | 授权域名/标签页/下载上传策略、真实测试页证据 |
| 视觉兜底 | `computer_use/visual/*`、`apps/fusion.py`、`tests/test_v3_visual*` | OmniParser v3+OCR+SoM、坐标映射、自绘窗闭环 |
| 事件/调度/上下文 | `events.py`、`resources.py`、`context.py`、`task_control.py` | EventStream watch、revision/lease 接生产、上下文事件化 |
| 客户端/设置/打包 | `clients/windows-app/ui/*`、`src/*`、`packaging/*` | 连续语音 UI、Office/视觉/权限设置、模型打包 |
| 评测/证据 | `scripts/acceptance/*`、`docs/v3/*` | 基准脚本、结果 JSON/CSV、验收矩阵、失败分类 |

> 协作规则：Gateway 公共接口由架构负责人统一评审；每个 Adapter 独立测试夹具与 manifest；禁止多个分支同时改同一公共文件；先合 Aivela，再同步 Freefall 共享模块（品牌/上游历史不改）。

---

## 7. 安全与合规检查清单（每个 Adapter/视觉功能必须满足）

- [ ] 所有写动作经过 Gateway `authorize_write`、确认（高风险/敏感）、最终派发栅栏、Journal prepared/terminal；
- [ ] 密码/验证码/支付/密钥字段不进入模型上下文、日志、视觉输出、EventStream payload 或 Journal evidence；
- [ ] 浏览器仅真实授权域名/标签页；loopback 默认；导航/重定向/弹窗/下载/上传重校验；页面内容视为不可信输入；
- [ ] 视觉截图默认本地、按需、最小区域；上传云端需用户开启并说明接收方；截图不持久化进仓库；
- [ ] Office 不关闭/不修改未授权用户文档；不绕过 UAC/安全桌面；不执行任意 shell/宏；
- [ ] 第三方依赖固定版本、记录许可证/模型权重/哈希；OmniParser 仅 v3 MIT 检测器；不使用 Skyvern AGPL 代码；新模型单独核查；
- [ ] 失败有可诊断原因和人工接管路径；不伪造成功、不静态重放未知写入；
- [ ] 停止/Esc×2/用户接管可撤销相关 lease/确认，已派发动作记录 in-flight/unknown。

---

## 8. 对外口径与文档要求

1. `docs/website-claims.md` / README 只能写有证据的能力；每个“支持”附证据路径、测试日期、应用版本、限制。
2. 覆盖等级 A/B/C/D 写入 App Profile 与官网/文档支持矩阵；C 级必须标注“视觉模式/可能需确认/较慢”，D 级列明人工步骤。
3. 性能数据只写实测；无数据写 `not_measured`，不用估计冒充实测；不承诺“任意软件都能操作”。
4. 新增第三方依赖/模型时更新 `docs/v3/reuse-manifest.md`、`THIRD_PARTY_NOTICES.md`、SBOM（发布时）。

---

## 9. 主要风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 安全桌面/UAC/DRM/反自动化限制 | 部分软件根本无法自动化 | 探测即标记 D 级；不绕过；给人工步骤 |
| 自绘/WebView2/Electron 无 UIA 树 | 结构化失败 | Cua 补充 + OmniParser v3/OCR 视觉兜底 + WebView2/Electron CDP Adapter |
| 视觉模型误点/提示注入 | 误操作/安全隐患 | 敏感字段屏蔽、候选确认、回读核验、授权与 Journal、置信度门槛 |
| 坐标/DPI/多屏错误 | 点错位置 | 统一坐标模型、显式 transform、动前新鲜观测、reobserve |
| 第三方许可证/权重/体积 | 合规/发布风险 | 固定版本哈希、逐项许可审查；大模型不默认打包；OmniParser v3 only |
| 真实软件版本差异/UI 改版 | 适配器失效 | Profile 版本记录、探测/回归、失败分类、视觉 fallback、3 次重复测试 |
| 并行任务写冲突 | 数据损坏 | ResourceScheduler 固定排序/互斥/取消不泄漏；默认串行直到证据达标 |
| 性能与成本（VLM/OCR/截图） | 延迟/费用 | 结构化优先、局部截图、本地推理、按需模型、指标观测 |
| 评测偏差 | 虚假覆盖 | WindowsAgentArena/OSWorld 子集 + 内部矩阵 + 保留失败 + 公开证据 |

---

## 10. 参考开源项目与初步选型结论

| 项目 | 用途 | 初步结论 |
|---|---|---|
| [trycua/cua](https://github.com/trycua/cua) | 主桌面驱动/沙箱 | 继续使用；关注组件级许可证与 Windows 后台输入探测 |
| [Microsoft UFO](https://github.com/microsoft/UFO) | Windows UIA+COM 混合 Agent 参考 | 参考 Office/COM 与 Windows 适配设计 |
| [Microsoft OmniParser](https://github.com/microsoft/OmniParser) | 截图 UI 元素检测/图标语义 | 接入 v3 MIT 检测器 + Florence-2；禁用旧 AGPL 检测器 |
| [UI-TARS](https://github.com/bytedance/UI-TARS) / [UI-TARS Desktop](https://github.com/bytedance/UI-TARS-desktop) | GUI grounding/Agent 参考 | 可选视觉 grounding 后端评估，权重/体积单独核查 |
| [OpenCUA](https://github.com/xlang-ai/OpenCUA) | CUA 开放模型/AgentNet 数据 | 参考数据采集与评测；模型/数据许可证分开核对 |
| [Agent-S](https://github.com/simular-ai/Agent-S) | 通用 GUI Agent 框架 | 参考视觉规划/失败恢复；不替换现有安全运行时 |
| [WindowsAgentArena](https://github.com/microsoft/WindowsAgentArena) / [OSWorld](https://github.com/xlang-ai/OSWorld) | 自动化基准 | 纳入评测体系，用子集做回归 |
| [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) / [Windows-Use](https://github.com/Jeomon/Windows-Use) | UIA MCP/Windows Agent 参考 | 参考 UIA 快照/工具面设计 |
| [FlaUI](https://github.com/FlaUI/FlaUI) / [pywinauto](https://github.com/pywinauto/pywinauto) | UIA/Win32 补充库 | 仅作缺口 Adapter/worker，避免双驱动争抢 |
| [browser-use](https://github.com/browser-use/browser-use) / [Stagehand](https://github.com/browserbase/stagehand) | 浏览器 Agent/动作 SDK | 参考 DOM 快照/自愈定位；避免 Skyvern AGPL 代码 |
| [Playwright](https://github.com/microsoft/playwright) | 受管浏览器底层 | 继续使用，扩展授权真实站点策略 |
| [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) / RapidOCR | 本地 OCR | 视觉兜底候选，先做体积/延迟/许可证评估 |

---

## 11. 完成定义（Definition of Done）

一个应用/能力要计入“已支持”，必须同时满足：

1. `AppProfile` 有 A/B（或 C，并明确标注）等级，记录应用版本、Windows 版本、适配器版本和限制；
2. 至少 3 次独立运行证据（隔离环境/测试账号/合成文档），保留失败记录；
3. 写操作有确认/拒绝路径、Journal prepared+terminal、读回核验；
4. 负例（密码字段、过期实体、未授权域名/窗口、DPI/坐标、取消/停止）测试通过；
5. 无密钥/私有数据泄露；不关闭用户应用；不绕过 UAC/安全桌面；
6. 单元/组件测试 + 回归通过；`docs/v3/acceptance-matrix.md` 与 `docs/v3/reuse-manifest.md` 同步；
7. 网站/README 文案与证据一致，未验证能力保持 `best-effort / needs verification`。

> 总结：把“操作所有软件”从宣传口号变成工程体系——**结构化优先、视觉兜底、Adapter 扩展、Gateway 统一治理、真实评测闭环**。任何单点模型或单库都不能替代这套体系。

## 执行进度（2026-12-24 更新）

- Phase 0 WP-A：已完成（AppProfile/Probe/Registry，`docs/v3/app-profiles.json`、`app-coverage.json`）。
- Round 5：EventStream 接入 TaskControl（`events_snapshot`/`events_since`，presentation action attempt_id）。
- Phase 1 WP-B1 Office 工具面：已完成——`office_tools.py` 封闭契约、Gateway `office_read`/`office_act`（授权/写门/租约/预写 Journal/保存一次性确认/派发栅栏/回读核验）、`ContextProjection.sync_office`（“这个公式”指代）、MCP `desktop_office_read`/`desktop_office_act`、TaskControl 入口、真实隔离 Gateway 冒烟证据（`docs/v3/runs/v3-office-gateway-2026-12-24.json`）；Aivela 回归 158 passed，Freefall 共享 101 passed。
- Round 7 WP-B2（部分）：浏览器策略用户配置（`AIVELA_BROWSER_POLICY_FILE` / `<data_dir>/browser-policy.json`，默认仍仅 loopback）、动作后导航越界检查与会话重置、真实 `example.com` Gateway 冒烟（授权打开/DOM 观察/越界跳转拒绝并重置/重开）；Aivela 160 passed，Freefall 共享 103 passed。
- Round 8 WP-C（部分/OCR MVP）：`freefall.computer_use.visual`（授权局部截图、本地 RapidOCR + 敏感脱敏、Set-of-Marks、结构化融合、Win32 命中校验点击、TTL/revision 会话）、Gateway `visual_locate`/`visual_act`（默认关闭、Journal 仅元数据、栅栏、OCR 回读）、MCP/TaskControl 接入；真实自绘 Tk Canvas 冒烟通过（零 UIA → OCR → 点击 → OCR 回读 verified）；`custom-drawn-test` 画像 C→C isolated-verified；Aivela 171 passed，Freefall 共享 111 passed。OmniParser v3 图标检测权重未安装。
- Round 9 WP-D（部分）：Gateway 写入动作按实际目标推导 window/document/office/browser/physical 资源并在机器输入锁之前获取资源租约；冲突返回 `resource_busy` 拒绝且不写 Journal/不派发；默认保持原机器锁行为，`AIVELA_PARALLEL_SCHEDULING` 可选仅物理输入动作持有机器锁；修复可重入租约按 id 释放；Aivela 176 passed，Freefall 共享 116 passed。
- Round 10 WP-E（部分/设置）：桌面设置高级页新增视觉兜底开关（默认关）、浏览器授权域名输入（精确域名、逗号分隔、无通配符、空=仅 loopback）、实验性并行资源调度开关（默认关）；Rust 校验并随环境变量传给 brain，变更触发重启；界面中英文案已加；Rust 测试 133 passed，release 重建；Python 浏览器策略环境变量域名列表测试通过；Aivela 176 / Freefall 116。
- Round 11（并行子智能体）：① 视觉输入 `visual_type`（Unicode SendInput + OCR 回读 + 仅长度入日志）真实 Tk Canvas 冒烟通过；② 浏览器 document/tab/frame revision 绑定、同源 iframe、跨源拒绝、上传拒绝、下载策略/临时目录、弹窗关闭；真实本地 fixture 冒烟与 13 项测试通过；③ 设置页 UI 截图 E2E 11/11+2/2 通过（EN/zh 截图），修复 Rust 原子校验与前端域名校验/内联错误/aria-label；④ 真实 DeepSeek `deepseek-flash` + OpenCode 1.19.6 + 受限 MCP + Office 隐藏合成工作簿读→写→回读 E2E 通过（3 次工具调用、独立 COM 回读一致、无密钥泄漏）；⑤ MIT OmniParser v3 `icon_detect_v3` 权重校验下载、CPU 推理探针通过（5 个图标区域，冷 7.8s/热 4.3s），可选接入 VisualFallback 与 `AIVELA_OMNIPARSER_V3=1`，Florence-2 captioner 未下载；⑥ 便携包以 `[browser,visual]` 重打包（668MB），第三方声明更新。Aivela 189 / Freefall 129 / Rust 133 passed。
- Round 12（并行子智能体）：① 可切换界面风格（Apple Glass / Google Material，Settings 外观选择器，EN/zh/明暗/浮窗/确认卡/引导，18/18 必选+19 截图）；② V3 语音/字幕/事件流 UI（Rust EventStream snapshot/since/resync/脱敏/上限60，浮窗字幕条+Running·Listening/Interrupted，主窗口转录与事件活动区，16/16 UI 检查+7 Rust 测试）；③ 浏览器多标签同源采纳+open/focus/close_tab+跨标签 token 拒绝+可选子资源过滤，真实本地夹具 + 公开练习站 demo 登录通过（15 测试）；④ 跨进程按资源写互斥（Windows 命名互斥量 Local\AivelaRes_<sha256>，真实双进程证据，41 测试）；⑤ 并行任务 origin 重构（<base>#task:<token> 绑定/控制/入口/队列默认关闭前置门控 + OpenCode 1.19.6 单 MCP 子进程阻塞探针，生产保持串行）；⑥ OmniParser 纯图标检测成功定位（m2 置信度 0.349，中心误差 1.1px）但点击投递被当前桌面输入抑制阻塞（诚实 blocked）；Florence-2 icon_caption 真实下载（1.09GB 外部缓存）+ CPU 描述探针通过（含敏感脱敏，25 测试）；⑦ 设置页新增 OmniParser 开关 + Rust 测试 138 passed；Aivela Python 288 / Freefall 162 passed；最终便携包/发布说明重建。
- 仍未完成：生产并行任务（OpenCode 1.19.6 单 MCP 子进程无 session id，需要运行时/服务器改造或独立任务服务器 + selflock 单写者重构）；真实麦克风/AEC 与本地 sherpa 连续 ASR 后端→UI 接线；纯图标控件正常输入桌面端到端点击与真实第三方自绘应用；跨源 iframe 读取；真实个人站点账号；签名 MSI/自动更新/多平台；Office 实时选区监听→LiveTurnController；WP-F 性能/完整矩阵。
