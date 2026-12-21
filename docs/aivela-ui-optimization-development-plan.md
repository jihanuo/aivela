# Aivela UI / 前端优化开发更改方案

> 输入依据：`docs/aivela-product-ui-review.md`  
> 基线版本：Aivela `main` @ `daa442f`（2026-12-21，帆船图标已合入）  
> 目标：把 Aivela 从“功能跑通的工程 Beta”升级为“可信、顺手、愿意推荐”的桌面 Agent 产品，并在体验上形成对标 Skydive 的核心差异。  
> 范围：Aivela Windows 桌面客户端（Manager / Onboarding / Settings / History / Floating / Overlay / Confirm / Consent）+ Aivela 官网与 README 的 UI 相关部分。  
> 非目标：不更换 Agent/模型/任务数据库架构，不引入 Electron，不新增第二套任务锁或第二套任务库，不取消安全门禁。

---

## 1. 总体策略与发布节奏

采用“先质量、后结构、再增长”的三段式发布，避免在基础 UI 缺陷尚未修完时堆叠新功能：

| 阶段 | 目标 | 预计周期 | 核心交付 |
|---|---|---|---|
| R0 / P0 | 修复影响信任的可见缺陷 | 3–5 个工作日 | Logo、深色主题、Quick Panel 入口、Overlay 去重/可读标签、文案清理、键盘可达性、截图回归 |
| R1 / P1-A | 重构首页为任务工作区 | 5–8 个工作日 | Task Run View（Run Header + Step Timeline + Evidence + Result）、模式/权限表达升级 |
| R2 / P1-B | 完成首次体验与任务闭环 | 8–12 个工作日 | Onboarding 重做、Settings 重构、History/任务回执、重启恢复 UI、系统通知 |
| R3 / P2 | 差异化与增长能力 | 2–4 周（按优先级拆小步） | 场景模板、语音协同强化、隐私/审计中心、i18n、设计系统组件化 |

发布门槛：
- R0 完成前不对外演示“完成版 UI”。
- R1 完成前不做大规模官网宣传截图更新。
- 所有阶段保持现有安全门禁、read-only 控制入口 token/origin 校验、无密钥 CI 测试。

---

## 2. 工作流与详细变更项

### 2.1 R0 / P0：质量修复包

#### UI-01 Logo 空白修复（P0，0.5 天）

**现状与根因**
- Home 的 `.hero-avatar img`、左侧 `.rail-avatar img`、Onboarding `.hero-brand img`、回答卡 `.answer-avatar img` 对完整渐变 PNG 使用 `filter: brightness(0) invert(1)`，把整块图标洗成白色方块。
- 新帆船图标为完整渐变圆角 tile；在这些位置需要的是“白色帆船 mark”，不是整张 tile。

**变更方案**
1. 在 `clients/windows-app/ui/index.html` 增加与 `floating.css` 对齐的 `--brand-mark`（纯白/透明底帆船 SVG data URL 或 CSS mask），定义 `.brand-mark` 通用类。
2. 将以下位置由 `<img src=S.icon>` 改为 `<span class="brand-mark">`：
   - `#railLogo`（rail 底部头像）
   - `#heroLogo`（hero 头像）
   - `#onbLogo`（Onboarding 左上品牌）
   - 回答卡 `.answer-avatar`
3. 顶栏品牌 `#logo` 保留完整彩色 `S.icon`，不使用滤镜。
4. 保留 `S.icon` 为完整品牌图标（用于标题栏/系统通知/分享图等需要完整 tile 的位置）。
5. 可选：提供 `clients/windows-app/assets/brand-mark.svg` 作为单一来源，由 build.rs 或脚本内联。

**涉及文件**
- `clients/windows-app/ui/index.html`
- 如新增资源：`clients/windows-app/assets/brand-mark.svg`、`clients/windows-app/build.rs`

**验收**
- 亮/暗主题下 Home、Rail、Onboarding、Answer 卡都显示白色帆船标志，不再是白色圆角空块。
- 不再出现 `filter: brightness(0) invert(1)` 作用于完整图标 PNG。
- 截图回归基线更新。

---

#### UI-02 深色主题与主题设置修复（P0，0.5–1 天）

**现状与根因**
- 前端 `saveTheme()` 发送 `{cmd:'save_settings', theme}`，但 Rust `clients/windows-app/src/main.rs::apply_settings` 未读取 `theme`，导致：
  - 点击侧栏主题按钮下次快照被重置回旧值；
  - Settings 中 Light/Dark/System 选择不生效、不持久化。

**变更方案**
1. 在 `Settings` 结构中保留 `theme` 字段（已有），`apply_settings` 增加：
   - 校验值只能为 `system` / `light` / `dark`，非法值返回可读错误或忽略并保留原值（建议返回错误）；
   - 更新 `settings.theme`；
   - **不要把 theme 放入 `before/after` 的 brain 重启判断 tuple**，主题变化不重启 brain；
   - 保存 settings 文件（由外层 save_settings 处理器完成）。
2. UI 的 `render()` 继续以 `S.settings.theme` 为唯一真相；修复 `saveTheme()` 后，快照回推不会回退。
3. 清理 `themeMode` 与本地缓存逻辑，确保 system 模式跟随 `prefers-color-scheme`。
4. 检查所有表面：Manager 首页、Settings、History、Onboarding、Consent/Drive/Revise 弹窗、Confirm 卡、Floating icon/capsule/quick、Overlay 文本对比度。

**涉及文件**
- `clients/windows-app/src/main.rs`
- `clients/windows-app/ui/index.html`（如调整主题按钮/设置提交）
- `clients/windows-app/ui/floating.css` / `overlay.html`（暗色对比度检查）
- 测试：`clients/windows-app/src/main.rs` 的 `apply_settings_*` 单测

**验收**
- 点击主题按钮立即切换，并在重新推送快照、重启应用后保持。
- Settings 的 System/Light/Dark 生效且持久化。
- Rust 单测覆盖：theme 更新返回 `brain_changed=false`，provider 变化才返回 true。
- 亮/暗截图对比度检查通过。

---

#### UI-03 主窗口与浮窗 IPC 统一，修复 `open_quick`（P0，1 天）

**现状与根因**
- `index.html` 的“Open quick panel”发送 `open_quick`，`main.rs` 只在 `MainMsg::IpcFloating` 分支处理；`MainMsg::Ipc`（主窗口）没有 `open_quick`，按钮点击无效果。
- 两个 webview 各自维护一份近似命令处理逻辑，容易再次遗漏。

**变更方案**
1. 抽取共享的 IPC 命令处理函数（例如 `handle_shell_ipc(cmd, v, &mut ...)`），统一处理：
   - `open_quick`、`hide_quick`、`quick_closed`、`open_manager`
   - `submit` / `stop` / `pause` / `resume` / `cancel` / `revise` / `ptt_start` / `ptt_stop`
   - `live`、`set_mode`、`set_private`、`set_drive_consent`、`settings` / `save_settings`
   - `confirm_answer`、`consent_accept`、`consent_decline`
2. 主窗口 `MainMsg::Ipc` 和浮窗 `MainMsg::IpcFloating` 都调用共享 handler；保留各 webview 特有的 `ready` / `floating_ready` / `jserror` 处理。
3. `open_quick` 处理顺序固定为：
   - `interaction.reduce_at(Open(QuickPanel))`
   - `apply_effects(... ShowQuick ...)` 创建/显示懒加载 Quick 窗口
   - `place_quick_panel(&main_window)` + `position_quick(...)`
   - 确保 Quick 窗口获得键盘焦点并激活输入框。
4. Quick 窗口关闭/失焦后再次打开不重复创建窗口；窗口销毁后重建路径保持可用。
5. 补充测试：主窗口 IPC 触发 Quick 打开；Quick 输入提交后回主窗口任务流；Esc/失焦关闭；`open_manager` 从 Quick 回到 Manager。

**涉及文件**
- `clients/windows-app/src/main.rs`
- `clients/windows-app/src/floating.rs`
- `clients/windows-app/ui/floating.js`、`ui/index.html`
- 验收脚本：`vg_e15.py` 扩展或新增 `vendor` 测试

**验收**
- 点击 Manager “Open quick panel” 能出现真实 480×280 Quick 窗口（125% DPI 下按物理像素缩放），焦点进入输入框。
- 真机验证打开→输入→提交→关闭→再次打开。

---

#### UI-04 Overlay 标注去重与可读标签（P0，1–2 天）

**现状与根因**
- 真机 E04 同时出现 `target-oc_1` 与 `a-1` 两条相同 rect 的标注，视觉上可能重叠。
- `target` 标注 label 使用 `target_app:freefall-fixture:...` 这类内部 window key。
- 用户看到内部 key 既不美观也降低信任。

**变更方案**
1. Python 侧 `src/aivela/integration/task_control.py::_status`：
   - 在 `target` 中增加 `annotation_id`、`entity_id`、`label`（控件名/窗口可读名）；
   - 保留 `window` 作为内部字段，但 label 绝不使用内部 key；
   - 若无 follow 条目则 `valid=false`，不生成假目标。
2. `src/aivela/integration/production.py` / `follow.py`：
   - `Scope` 增加可读 display name（如窗口标题/应用名），若暂无法从 Session 拿到真实窗口标题，至少使用 `target_app` 的用户可读大写/首字母形式而不是 scope key；
   - 规划后续在 Session 表/窗口信息中传递真实窗口标题（与 E07 真实目标身份一并解决）。
3. Rust 侧 `clients/windows-app/src/control_bridge.rs`：
   - 以 `annotation_id` 作为唯一键发布 target 标注；
   - poller 维护已发布 annotation 集合，watch 的 follow 事件与 target 同 id 时只更新一次，不再重复绘制；
   - 无 follow 状态时避免同时输出 legacy target 标注。
4. `clients/windows-app/src/session.rs::publish_annotation`：
   - label 使用 `target.label`，空时使用任务标题/应用名，不回落内部 window key；
   - `overlay.html` 绘制层增加同 rect+label 去重保护（防御性，不替代上游去重）。
5. 新增/更新测试：
   - Python `status` 返回 label/annotation_id 与去重规则；
   - Rust poller 多次 poll 不重复发布；
   - 真机 E04 验证屏幕只显示一条标注且 label 为 `Press me` 之类的控件名。

**涉及文件**
- `src/aivela/integration/task_control.py`
- `src/aivela/integration/follow.py`
- `src/aivela/integration/production.py`
- `clients/windows-app/src/control_bridge.rs`
- `clients/windows-app/src/session.rs`
- `clients/windows-app/ui/overlay.html`
- 测试：`tests/aivela/test_task_control_v12.py`、Rust control_bridge 单测

**验收**
- 真机 follow 标注只有一个对象；标注 label 为人类可读名称；窗口移动仍正确更新；任务结束清空。

---

#### UI-05 文案、术语与状态锚点清理（P0，1 天）

**现状与问题**
- Settings API key placeholder 为 `DEEPSEEK_API_KEY` 等环境变量名；
- `Planner runtime` / `OpenCode agent runtime (recommended)` / “1.19.6 executable” 等工程术语直达用户；
- Home 同时出现 `Waiting for you`、`Waiting for you · ready when you are`、`Ready when you are` 重复状态；
- 文案声称 UI 语言跟随 Speech language，但当前并无本地化。

**变更方案**
1. Settings：
   - API key placeholder 改为 `Paste your DeepSeek API key`；
   - 链接 `Get a key` 指向对应 provider 页面；
   - Runtime 用户文案改为 `Smart agent engine (recommended)` / `Legacy local planner`；OpenCode 1.19.6 说明和路径移到 `Advanced`；
   - 增加 `Test connection` 按钮（先做本地配置校验，后续 R2 接真实探测）。
2. Home 空态：
   - 只保留一个主标题（如 `Ready when you are`）与一句价值说明；
   - 删除 hero-sub 内重复的 “ready when you are”；
   - 顶栏状态只表达当前运行状态（`Ready` / `Working…` / `Needs approval` / `Paused` / `Done` / `Error`）。
3. 修正本地化说明：要么本期移除“界面语言跟随 Speech language”的承诺，要么在 R2 做 i18n 切换；不允许保留不实提示。
4. 统一英文文案风格：短句、动词开头、面向用户结果，不写内部组件名。
5. 更新截图回归基线。

**涉及文件**
- `clients/windows-app/ui/index.html`
- `clients/windows-app/src/settings.rs`（如 provider hint 字段调整）
- `clients/windows-app/src/main.rs`（如错误文案拼接）

**验收**
- 用户界面不再出现环境变量名/版本号/内部 runtime 名称（Advanced 折叠区除外）。
- 首页空态只出现一处主要状态文案。

---

#### UI-06 键盘可达性、焦点与弹窗体验（P0–P1，1–2 天）

**变更方案**
1. 为所有弹窗/确认卡实现统一焦点管理：
   - 打开时焦点进入第一个可操作按钮/输入框；
   - Tab / Shift+Tab 在弹窗内循环（focus trap）；
   - Esc 触发 Cancel/Deny（需区分全局停止与普通关闭）；
   - Enter 在单输入框弹窗提交；
   - 关闭后焦点回到触发按钮。
2. `aria-live="polite"` 覆盖状态 pill、任务阶段、确认卡摘要；按钮补充 `aria-label`/`aria-pressed`；`title` 不作为唯一无障碍标签。
3. 添加 `:focus-visible` 明显轮廓；不要只在 hover 才显示控件状态。
4. 验证 200% 缩放、Home/Settings 无横向溢出；验证 Windows 高对比度模式基础可读性。
5. 补齐 `Esc twice` / `Stop` 的可见说明（可在首次任务时提示一次）。

**涉及文件**
- `clients/windows-app/ui/index.html`
- `clients/windows-app/ui/confirm.html`
- `clients/windows-app/ui/floating.html` / `floating.js`
- 测试：自动化 CDP 键盘流程 + 人工无障碍检查

---

#### UI-07 UI 截图回归与冒烟测试（P0，1 天）

**方案**
- 新增本地/CI 可运行的前端验收脚本（沿用现有 CDP + 临时 `APPDATA` 模式，不写真实密钥）：
  - `scripts/ui/snapshot.py`（或扩展 `D:\tools\capture_ui_review.py` 进仓库 `scripts/acceptance/`）：
    - 启动 Aivela（外部占位 brain URL 或 `--fake`）；
    - 捕获 Home light/dark、Settings 四个 pane、History 空态、Onboarding 1/2/3、Quick Panel、Confirm、Overlay 标注；
    - 对所有截图做 DOM/像素基线校验（阈值对比）；
    - 校验 `S.icon` 与 `clients/windows-app/assets/icon-64.png` 哈希一致；
    - 校验关键按钮存在且非 disabled 状态符合预期。
- CI 中无显示环境时跳过并标记；Windows 真机/自托管 runner 运行。
- 将 `D:\tools\ui-review` 的临时截图路径改为不提交，仅使用基线图。

---

### 2.2 R1 / P1-A：Task Run View 与核心交互重构

#### UI-08 前端代码拆分与状态层收口（P1，2–3 天）

**现状**
- `clients/windows-app/ui/index.html` 约 1400 行，样式、HTML、业务渲染混在一个文件；容易出现不同渲染函数使用不同状态源、按钮禁用状态不一致。

**方案**
1. 保留单二进制离线运行方式（继续 `include_str!` 内联，不引入 Web 构建链/Node/Electron）。
2. 拆分为：
   - `ui/index.html`：HTML 骨架 + 样式占位/脚本占位；
   - `ui/app.css`：设计 tokens 与组件样式；
   - `ui/js/state.js`：快照归一化（`S` → `ViewModel`）、主题、格式化时间；
   - `ui/js/home.js`：Home / Run View；
   - `ui/js/history.js`；
   - `ui/js/settings.js`；
   - `ui/js/onboarding.js`；
   - `ui/js/modals.js`：Consent/Drive/Revise/Confirm 焦点管理；
   - `ui/js/ipc.js`：命令封装，统一 `sendIpc` 与错误提示。
3. 使用 `build.rs` 或 Rust `include_str!` 在编译时拼接为 `MAIN_HTML`（参考 `floating.rs` 读取 CSS/JS 的方式），保持单文件发布产物。
4. 增加前端纯函数单元测试（可用 Node 或 Python 简单断言；若无 Node 依赖，至少把可测试的状态转换逻辑放 Rust `interaction.rs` 并保留快照测试）。
5. 严格 HTML 转义（已有 `esc()` 必须持续使用），禁止未转义插入模型文本。

**验收**
- 应用行为与拆分前一致；HTML 编译仍可离线；包体不增加运行时依赖。
- 所有页面的渲染只从一个 `ViewModel` 派生，移除重复计算（`desktopTask()`、`currentTask()` 不同步问题）。

---

#### UI-09 Task Run View 数据模型与后端补充（P1，2 天）

**现状**
- `main.rs` 的 `UiState` 有 `tasks`、`current_task`、`steps`（`cmd_id/line/ok/error`）、`entries`，但缺少任务级耗时、开始/结束时间、结果摘要、证据摘要；
- `TaskControlServer.status` / `TaskController` 只有 `verified_count/total` 等有限字段；History 数据没有完整暴露给 UI；
- 当前 `TaskState`/`PublishTask` 只发布 id/revision/phase/title/verified_count/total/source。

**方案**
1. 后端增加只读任务视图字段（不改变任务执行逻辑）：
   - `TaskControlServer._task_view` / `status.task` 增加：`app`（可读目标名）、`mode`、`started_at`、`updated_at`、`finished_at`、`last_error`、`result_summary`（done 时由模型/最后动作生成简短摘要，失败/取消给安全文案）；
   - `status` 增加 `steps`（最近 N 条来自 `journal.actions(task_id)`：`action_id, operation, status, evidence, revision, updated_at`），最多 20 条；
   - 增加只读 op `history`（见 UI-13），返回最近任务列表；
   - 增加只读 op `recovery` 或在 `status` 附 `recovery`（见 UI-14）。
2. `TaskController` 增加状态时间戳与 `last_error`/`result` 字段（在 start/step/update/confirm/cancel/stop/done 处更新）；不改 active-write 锁与 revision 逻辑。
3. Rust 端：
   - `ExternalTask` 扩展字段（`app`, `mode`, `started_at`, `last_error`, `result_summary`）；`TaskState` 同步；
   - 新 `RunStep` 结构；Bridge poller 把 status 的 steps 合并到 `PublishRunSteps`（或 `PublishTask` 携带 steps 摘要）；
   - `UiState` / snapshot 增加 `run: { task, steps, receipt }`，保留旧字段兼容旧 UI。
4. 定义新 `RunView`：
   ```json
   {
     "id": "oc_1", "title": "...", "app": "Notepad", "mode": "Background",
     "phase": "running", "revision": 0,
     "started_at": 1797..., "elapsed_s": 18,
     "verified_count": 3, "total": 5,
     "steps": [
       {"id":"...", "operation":"act:mcp", "status":"succeeded", "text":"type \"hello\"", "evidence":{...}}
     ],
     "pending_confirm": null,
     "result_summary": null
   }
   ```
5. 兼容策略：新字段全部 optional，旧快照/旧测试不破坏；前端在缺失时回退到现有字段。

**涉及文件**
- `src/aivela/tasks/controller.py`
- `src/aivela/integration/task_control.py`
- `src/aivela/integration/production.py`
- `clients/windows-app/src/session.rs`
- `clients/windows-app/src/control_bridge.rs`
- `clients/windows-app/src/main.rs`
- 测试：Python controller/task_control 单测、Rust control_bridge/session 单测

---

#### UI-10 Home 重构为 Task Run View（P1，3–4 天）

**页面结构**
1. **Idle 状态**
   - 顶部 `Scope Bar`：目标应用选择（支持搜索/最近使用/Full screen）、模式（用户语言）、权限摘要；
   - 中间主卡片：大标题 + 一句说明 + 输入框 + 麦克风按钮 + PTT 快捷键；
   - 下方场景化 Quick Actions（2–4 个，根据前台/目标 App 推荐；无匹配时显示通用示例）；
   - 最近 1–3 个任务摘要，可点击进入 History。
2. **Running 状态**
   - `Run Header`：任务标题、目标 App 图标/名称、模式 chip、phase badge、耗时、Stop 按钮；
   - `Step Timeline`：Observe / Plan / Act / Verify 阶段，按时间排列；每条动作显示人类可读文本（操作 + 目标 + 状态），失败/待确认高亮，可展开证据；
   - `Pending Confirmation`：确认事项固定在时间线内或顶部 banner，不遮住任务全貌；
   - `Evidence` 区：已验证计数、journal 摘要、最近一次本地截图缩略（不向外部服务额外发送）；
   - 底部固定 Composer：运行中提交文字默认作为“进度询问/追加指令”的入口（复用 E05/E06 路由规则），并提供快捷按钮 `Pause` / `Revise` / `Stop`；
   - 完成后切换 `Result` 视图：结果摘要 + 已执行动作数 + 可复查步骤 + `Run again` / `Revise` / 关闭。
3. **失败/中断状态**
   - 结构化错误卡片：标题、简短原因、可执行下一步（重试/查看日志/修改设置/重新连接）；
   - 不再把所有错误只塞进 `entries` 文本。
4. **视觉层级**
   - 主内容最大宽度 760–840；卡片减少嵌套层级；
   - 删除 `Ready when you are` 大段重复欢迎区（保留 idle 主卡）；
   - 所有按钮仅在可用时出现，或明确说明禁用原因。

**涉及文件**
- `clients/windows-app/ui/js/home.js`（新）
- `clients/windows-app/ui/index.html`、`ui/app.css`
- `clients/windows-app/src/main.rs`（snapshot 数据）

**验收**
- 真实任务运行中可通过时间线看到至少 Observe/Act/Verify 步骤、验证计数和当前确认项；
- Pause/Resume/Revise/Stop 位于任务上下文且状态正确；
- 页面在 860×660、1280×800、200% 缩放下无溢出；亮暗主题通过。

---

#### UI-11 模式、权限与目标 App 交互升级（P1，1–2 天）

**方案**
1. 四种模式改为用户可理解的分段/选择卡，并保留内部字符串兼容：
   - `dry-run` → `Preview only`（只观察/计划，不操作）
   - `background` → `In-app`（在指定应用内操作，鼠标不动）
   - `drive` → `Control PC`（真实鼠标键盘）
   - `guide` → `Show me`（只指导）
2. 每个模式显示“能做什么/不会做什么/如何停止”一行摘要，避免用户误选 Drive 才弹出 consent。
3. 目标 App 选择器：
   - 搜索/最近使用/固定应用图标；
   - Full screen 仅允许在 Drive/Preview/Show me 下明确选择；
   - 显示当前绑定是否有效（目标窗口不存在时提示）。
4. Drive 模式授权使用独立确认卡（已有），文案强调真实指针/键盘风险与 Esc twice。
5. 更新 Onboarding 与模式切换的默认策略：新用户默认 `Preview only`，完成引导后可一键切换 `In-app` 并选择目标 App。

**涉及文件**
- `clients/windows-app/ui/index.html` / `js/home.js`
- `clients/windows-app/src/main.rs`（mode label/description、consent 判断）
- `clients/windows-app/src/settings.rs`（无需改存储值）

---

### 2.3 R2 / P1-B：首次体验、设置、历史与恢复闭环

#### UI-12 Onboarding 重做（P1，2–3 天）

**方案**
1. 视觉：单列内容区 480px，右侧或底部保留品牌帆船图形；移除左栏过度占据的营销面板；内容垂直居中。
2. 步骤压缩为 2 步 + 1 次完成确认：
   - **Step 1：Choose your model**
     - Provider 采用统一图标卡片（OpenAI / Anthropic / Gemini / OpenRouter / DeepSeek (Recommended) / Local Ollama / Demo）；
     - 选择 hosted provider 显示 API key 输入框 + `Get key` + `Test connection`（先做本地配置校验，再接真实 probe）；
     - 选择 Demo 用明显提示“Scripted demo, no real actions”。
   - **Step 2：Ready to try**
     - 简洁隐私披露（三行内）+ checkbox；
     - `Start Aivela` 后进入 Home 并展示一个预填示例任务（如“在记事本里写入并保存…”）；
     - 可跳过示例直接自由输入。
3. 首次进入不自动打开 Settings；显示一次 3 秒引导提示（快捷键、Esc twice、如何停止）。
4. 文案与本地化：英文默认，文案保持短句；R3 接入 i18n 后同步中文。

**涉及文件**
- `clients/windows-app/ui/index.html` / `js/onboarding.js`
- `clients/windows-app/src/main.rs`（测试连接 IPC、首次引导状态）
- `clients/windows-app/src/settings.rs`（provider 默认值与 key 校验）

**验收**
- 新用户从启动到提交第一个任务不超过 3 分钟；无需理解 OpenCode/API 环境变量；
- 选择 Demo/本地 Ollama 时需要说明不会发送数据；选择 hosted 时有明确披露；
- Onboarding 在亮暗主题、125% DPI 下布局平衡无溢出。

---

#### UI-13 Settings 重构（P1，2 天）

**结构**
- 左侧分类：`Models`、`Voice`、`Permissions`、`Desktop`、`Advanced`（折叠/次级）。
- `Models`：Provider 卡片、API key 密码框、Test connection、默认模型、Runtime 状态（人类可读），OpenCode 路径放在 `Advanced`。
- `Voice`：PTT 快捷键（录制/校验）、STT 服务、语言、TTS 试听、停止播报说明。
- `Permissions`：模式说明、Drive 授权状态、可访问应用范围、隐私/数据披露摘要。
- `Desktop`：启动行为、托盘图标、主题（Light/Dark/System）、浮窗锚点复位、语言。
- `Advanced`：OpenCode executable 自动发现状态/路径、后端日志目录、诊断导出（无密钥）。
- 去掉底部 `Back`，采用即时保存/自动保存并显示保存状态（Saved / Error）。

**涉及文件**
- `clients/windows-app/ui/index.html` / `js/settings.js` / `ui/app.css`
- `clients/windows-app/src/main.rs::apply_settings`（补齐全部字段，含 theme）
- `clients/windows-app/src/settings.rs`（字段文案/枚举）

**验收**
- 保存后无闪烁、无意外 brain 重启（除 provider/model/stt/backend/opencode/feature flags 外）；
- 非法输入有就地错误提示；
- 所有设置项有 Rust 单元测试覆盖保存/校验。

---

#### UI-14 History 与任务回执（P1，3–4 天）

**目标**
把 History 从“空列表”升级为“任务回执与复用中心”。

**新增后端只读能力**
1. `TaskControlServer` 新增 `history` op（只读，不改变任务状态）：
   - 返回最近任务：`task_id`, `title`, `status`, `app`, `mode`, `created_at`, `updated_at`, `verified_count`, `actions_count`, `result_summary`；
   - 来源：`TaskStore` / `TaskJournal` 的 `tasks`、`task_revisions`、`agent_sessions`、`action_journal`；若部分表为空则安全返回空；
   - 支持分页 `limit/offset`（默认 30），不读取/返回任何密钥或完整隐私内容。
2. 新增 `receipt`（或 `history` 详情）：
   - 每条动作的人类可读摘要、验证状态、失败/待确认信息、目标 App 名称、耗时；
   - 可复制/导出的纯文本 JSON（脱敏，不含截图/密钥）。
3. Rust Bridge 在端点 ready 后按需请求 history（或通过新的 `UiCommand::LoadHistory` / IPC `load_history`），不增加高频轮询开销。

**前端**
1. History 列表：状态筛选（All/Done/Failed/Stopped/Needs review）、搜索、按应用过滤、时间分组。
2. 点击任务打开详情抽屉：任务标题、时间、目标、结果摘要、步骤列表、证据状态、`Re-run` / `Delete` / `Copy receipt`。
3. Home 完成后显示简版 Receipt 卡，链接到 History 详情。
4. 任务删除只删除 UI 历史记录还是保留审计记录？建议 V1 先只提供隐藏/复制，不做物理删除，避免破坏审计；后续在 Privacy Center 提供显式清理。

**涉及文件**
- `src/aivela/integration/task_control.py`
- `src/aivela/tasks/controller.py` / `journal.py`
- `clients/windows-app/src/control_bridge.rs` / `session.rs` / `main.rs`
- `clients/windows-app/ui/js/history.js` / `home.js`

**验收**
- 真实任务完成后在 History 中可看到记录、动作数、结果摘要；
- 重启应用后 History 仍在（来自 SQLite）；
- `history` op 必须校验现有 token/origin，拒绝错误 token；单测覆盖无数据、损坏数据、超长内容截断。

---

#### UI-15 重启恢复 UI（P1，2 天）

**现状**
- Python bootstrap 已计算 `recovery_options` / `interrupted_actions` / `runtime.status()["recovery"]`，但 App UI 未展示；E09 只有 journal 标记，没有用户可见恢复入口。

**方案**
1. `TaskControlServer.status` 增加 `recovery` 字段（来自 runtime/Recovery）：
   - `interrupted: [{task_id, title, actions, last_status, options:[skip/execute/observe/needs_human], auto:false}]`；
   - 只返回待处理/中断的摘要，不返回密钥。
2. Rust bridge 解析后在 `UiState` 暴露 `recovery` 列表；用户点击后调用新的控制 op `recovery_decide(task_id, decision)`（需要后端显式提供，禁止自动恢复/自动重放）。
3. Home/History 顶部显示 `Interrupted task` 卡片：
   - 说明上次任务被中断，列出最后动作状态（unknown/prepared/executing）；
   - 操作：`Review`（打开详情）/ `Resume after verifying` / `Discard`；
   - 未确认前绝不让模型自动重放旧动作。
4. 恢复决策需要走与现有 `TaskControlServer` 相同的 revision/token/origin 校验，State 更新后重新绑定 active write task。

**涉及文件**
- `src/aivela/integration/production.py` / `task_control.py` / `bootstrap.py`
- `clients/windows-app/src/control_bridge.rs` / `main.rs`
- `clients/windows-app/ui/js/home.js` / `history.js`

**验收**
- 真机 E09 场景重启后出现恢复卡，旧任务动作不自动重放；用户选择后状态正确更新；
- 无恢复数据时不显示卡片；错误 token 拒绝。

---

#### UI-16 确认卡、Consent 与系统通知（P1，2 天）

**确认卡结构化**
- `ConfirmUi` 增加字段：`action`、`target_app`、`target_control`、`risk_level`、`reason`、`expires_at`、`options`；
- `confirm.html`/`floating` 展示：要做什么 → 在哪个应用/控件 → 为什么需要确认 → Approve/Deny → 倒计时；
- 支持键盘操作与屏幕阅读器；高危动作使用更明确警示色；
- 保持原则：**确认只能由用户点击/按键显式批准，绝不自动批准**。

**Windows 系统通知**
- 任务完成/失败/需要确认时发送系统通知（托盘气泡或 Windows Toast，需遵守 do-not-disturb）；
- 点击通知打开 Manager 对应任务/确认卡；
- 设置中提供通知开关（默认开启或按 Windows 系统设置）。

**涉及文件**
- `clients/windows-app/src/main.rs`、`session.rs`、`tray.rs`
- `clients/windows-app/ui/confirm.html`、`floating.*`、`index.html`

---

### 2.4 R3 / P2：差异化与长期能力

按优先级拆小步，不阻塞 R0–R2 发布：

1. **UI-17 场景模板 / Playbooks**
   - 本地 JSON 模板库（如“整理当前文档”“填写网页表单”“把当前窗口总结成笔记”）；
   - 根据当前目标 App/前台窗口匹配推荐；用户可保存当前任务为个人模板；
   - 模板只包含自然语言目标与建议模式，不包含自动执行脚本/越权指令。
2. **UI-18 Live 语音协同强化**
   - 更明显的 Listening / Speaking / Interrupting 状态在 Manager 与 Floating 顶部一致展示；
   - 实时字幕/历史 transcript 面板；PTT 按下即打断播报的视觉反馈；
   - 修正语音相关剩余 E10 真机输入验证。
3. **UI-19 隐私与审计中心**
   - 展示每个任务发送给哪些 provider、访问了哪些 App、是否包含截图/语音、保留期限；
   - 一键清理本地历史/数据（不影响安全日志策略）；导出脱敏任务 receipt。
4. **UI-20 i18n 本地化**
   - 抽取 `ui/i18n/en.json`、`zh-CN.json`；设置中增加 Language（English / 简体中文 / Follow Windows）；所有 UI 文案、错误、确认卡、Onboarding 走字典；不再用 Speech language 冒充界面语言。
   - 官网与 README 同步提供两种语言。
5. **UI-21 设计系统与组件库**
   - 固化 tokens（颜色/间距/字号/圆角/阴影/动效）为 `app.css` + `floating.css` 共享部分；
   - 统一图标集（24px 线性图标 + 帆船品牌 mark）；
   - 建立组件快照测试与可访问性 lint（对比度、focus、aria）。
6. **UI-22 多任务队列/任务切换（需后端探索）**
   - 当前产品禁止同 origin 并发写任务；先做设计评审和任务状态模型扩展，不在 R1/R2 中贸然实现，避免破坏 active write lock 与授权语义。

---

## 3. 数据与接口变更汇总

### 3.1 Rust 快照新增结构（向后兼容）

```json
{
  "settings": { "...": "现有字段 + theme 生效" },
  "run": {
    "task": {
      "id": "oc_1", "title": "...", "app": "Notepad", "mode": "background",
      "revision": 0, "phase": "running", "started_at": 1797.0,
      "verified_count": 1, "total": 5, "last_error": null
    },
    "steps": [
      {"action_id": "mcp_0001_...", "operation": "act:mcp", "status": "succeeded",
       "text": "type \"hello\"", "evidence": {"count": 1}, "updated_at": 1797.0}
    ],
    "receipt": null
  },
  "history": {
    "items": [], "total": 0
  },
  "recovery": {
    "pending": [], "reviewed": []
  }
}
```

### 3.2 新增/修改 IPC 命令

| 命令 | 方向 | 说明 |
|---|---|---|
| `open_quick` / `hide_quick` | UI → Rust | 统一主窗口与浮窗，打开/关闭 Quick Panel |
| `load_history` | UI → Rust | 请求刷新任务历史（只读） |
| `history_detail` | UI → Rust | 获取任务回执详情 |
| `recovery_decide` | UI → Rust | 用户显式选择恢复/丢弃（不得自动调用） |
| `test_connection` | UI → Rust | 测试当前 provider 配置/密钥（先本地，后续 brain probe） |
| `theme` | UI → Rust | 并入 `save_settings`，无需单独命令 |

### 3.3 后端控制 op（沿用现有 token/origin 认证）

| op | 权限 | 说明 |
|---|---|---|
| `status` | 现有 | 增加 `task` 元数据、`steps`、`recovery` 摘要 |
| `history` | 只读 | 返回历史任务摘要（分页） |
| `receipt` | 只读 | 返回单任务动作回执（脱敏） |
| `recovery_decide` | 写（需任务 revision 校验） | 用户显式恢复/跳过/丢弃 |

约束：
- 所有新 op 必须在 `_authenticate` 后执行；错误 origin/token 必须拒绝；
- 不返回 API Key、MCP token、TaskControl token、原始截图/音频；
- `history/receipt` 不得自动重放任务或改变 active write binding。

---

## 4. 测试与验收计划

### 4.1 自动化测试

- Rust：
  - `apply_settings` 主题保存/不重启 brain；
  - 统一 IPC：主窗口 `open_quick`、`pause/resume/revise/cancel`；
  - overlay/annotation 去重、label 不包含 scope key；
  - bridge 状态字段与历史解析。
- Python：
  - `task_control.status` 新增字段、`history`/`receipt`/`recovery` 认证与数据边界；
  - follow 标注 id/label 约定；
  - recovery 不自动执行。
- 前端/截图：
  - 亮暗主题、Onboarding、Home idle/running/done、Settings、History、Quick、Confirm、Overlay 的截图回归；
  - DOM 断言：无空白 logo、按钮可用状态正确、aria 属性存在。

### 4.2 真机 E2E 回归（复用现有 `D:\tools\vg_*.py` 模式）

- 新用户首次启动 → Onboarding → 示例任务成功；
- Manager 点“Open quick panel” → Quick 输入任务 → 任务开始 → Esc/失焦关闭；
- 真机任务 + pause/revise/resume/stop 全链路；
- 重启恢复（E09）出现恢复卡、不自动重放；
- Overlay 移动跟随单标注、label 人类可读（E04）；
- 深色主题切换后重启保持；
- Freefall 仍保持自身品牌（水滴图标/Freefall 文案）不被 Aivela 改动影响。

### 4.3 性能与可访问性

- 快捷键唤起浮窗 P95 ≤ 200ms；
- 本地状态变化到 UI 渲染 P95 ≤ 100ms；
- Overlay 标注更新 P95 ≤ 200ms（不含感知耗时）；
- 键盘可完成“启动→输入任务→停止→查看结果”全流程；
- 200% 缩放不横向溢出；对比度满足 WCAG AA 基础要求。

---

## 5. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 拆分 `index.html` 导致 `include_str!`/构建产物变化 | 先保持单文件入口，由 build.rs 按 marker 拼接并加构建测试；不改发布形态 |
| 主题保存引起 brain 重启 | 明确 theme 不进入 brain_changed tuple；单测锁定 |
| 新控制 op 扩大攻击面 | 全部复用现有 token/origin 认证、只读优先、revision 校验、凭据零输出 |
| Overlay 去重误删合法标注 | Python 返回唯一 annotation_id + Rust 集合去重 + 真机 E04 回归 |
| Quick Panel 第二窗口生命周期复杂 | 抽共享 IPC、覆盖打开/聚焦/失焦/销毁/重建场景测试 |
| 恢复 UI 触发旧动作重放 | `recovery_decide` 必须用户显式操作；默认保持 frozen，写测试禁止自动恢复 |
| 大改 UI 导致原有功能回归 | 每个 PR 独立可回滚；保留旧字段兼容；P0/P1 分阶段发布；每阶段跑全量 Rust/Python/E2E |

回滚策略：每个 UI-xx 独立 PR/commit；若功能异常，优先通过 feature flag（settings 中隐藏新 UI 入口或旧字段回退）恢复旧视图，不删除后端兼容字段。

---

## 6. 任务拆分与排期建议

### Sprint 1（R0，3–5 天）

| 顺序 | 任务 | 产出 |
|---|---|---|
| 1 | UI-01 + UI-02 | Logo 正确 + 主题持久化 + 亮暗截图通过 |
| 2 | UI-03 | IPC 统一，Manager Quick 按钮可用 |
| 3 | UI-04 + UI-05 | Overlay 去重/可读标签 + 文案清理 |
| 4 | UI-06 + UI-07 | 键盘可达性 + 截图回归脚本/基线 |

**Sprint 1 出口条件**：无白色空 Logo、主题可保存、Quick 按钮可用、Overlay 无重复/无内部 key、全量 Rust/Python 测试通过、真机 P0 验收脚本通过。

### Sprint 2（R1，5–8 天）

| 顺序 | 任务 | 产出 |
|---|---|---|
| 1 | UI-08 + UI-09 | 前端拆分 + RunView 数据模型/Rust/Python 字段 |
| 2 | UI-10 | Home Task Run View（Idle/Running/Done/Error） |
| 3 | UI-11 | 模式/权限/目标 App 交互升级 |
| 4 | 交互验收 | 真机任务全流程 + 截图回归 |

### Sprint 3（R2，8–12 天）

| 顺序 | 任务 | 产出 |
|---|---|---|
| 1 | UI-12 + UI-13 | Onboarding/Settings 重构 |
| 2 | UI-14 | History + Task Receipt 后端/前端 |
| 3 | UI-15 | 重启恢复 UI |
| 4 | UI-16 | 确认卡结构化 + 系统通知 |
| 5 | 回归 | 全矩阵 Rust/Python/E2E + 可访问性检查 |

### 后续（R3，按业务优先级选择）

- UI-17 模板/Playbooks → UI-18 Live 语音强化 → UI-19 隐私审计 → UI-20 i18n → UI-21 设计系统 → UI-22 多任务探索。

---

## 7. 关键交付物清单

1. 代码改动：`clients/windows-app/ui/*`、`clients/windows-app/src/{main,session,control_bridge,settings,tray,floating,overlay}.rs`、`src/aivela/tasks/*`、`src/aivela/integration/*`。
2. 测试：Rust 单测、Python 单测、真机验收脚本、截图回归基线。
3. 文档：本方案、更新后的 `docs/aivela-product-ui-review.md`、README/Onboarding 文案同步。
4. 发布：按 R0 → R1 → R2 拆分可回滚 PR，每个阶段完成后更新验收报告与 UI 截图。

---

## 8. 最终原则（开发过程中必须坚持）

1. **安全优先**：任何 UI 改版不得绕过本地安全门禁、确认卡、mode/scope 授权与只读/写控制校验。
2. **不伪造能力**：未接通的 provider/模型/能力在 UI 上必须如实显示不可用或错误，不能展示假成功。
3. **用户语言优先**：界面面向“想让电脑帮我做事”的普通用户，不面向工程师调试；内部术语收进 Advanced。
4. **每次任务都有结果**：开始有状态、过程有步骤、结束有回执、异常有下一步。
5. **单资产源**：品牌图标、设计 tokens、文案字符串集中定义，避免 Aivela/Freefall 资源再次互相污染。
