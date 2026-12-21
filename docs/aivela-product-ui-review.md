# Aivela 产品与前端体验审视及优化建议

> 对标对象：OpenAI Skydive / Operator 类桌面智能体  
> 审视范围：Aivela Windows 桌面应用（Manager、Onboarding、Settings、History、Floating、Overlay、Confirm）、Aivela 官网与 README、Freefall for Windows 共享前端  
> 审视日期：2026-12-21  
> 结论口径：以“真实用户只输入一句话，能否理解、敢用、愿意持续用、并愿意推荐给朋友”为标准，而不是以“功能有没有、接口通不通”为标准。

---

## 1. 执行摘要

Aivela 已经完成了最难的部分：**真实桌面控制、真实模型/工具链、安全门禁、任务控制、浮窗与覆盖层、持久化任务记录**都跑通了。当前 UI 有清新的青绿/天蓝视觉方向，也有“不是聊天软件，而是桌面助手”的正确产品判断，基础骨架是成立的。

但从顶级产品标准看，**目前仍处于“工程可用的 Beta”而不是“完成度高的消费级产品”**。与 Skydive 这类产品相比，差距主要不在配色，而在以下四件事：

1. **任务没有被当作产品的第一公民**：任务状态、步骤、证据、结果和下一步动作没有形成一个清晰、稳定、可掌控的工作区。
2. **界面的信息层级和状态表达偏工程化**：同一个状态在多个位置重复，任务按钮常驻但大量禁用，设置页暴露运行时/环境变量等内部概念。
3. **关键前端细节存在可见缺陷**：Logo 被 CSS 滤镜洗成白块、深色主题不生效、Manager 的“Open quick panel”按钮无响应、Overlay 标注重复且显示内部窗口 key。
4. **缺少“从第一句话到第一次成功”的完整体验设计**：引导偏说明文档，缺少基于场景的示例任务、结果回执、可撤销/可恢复的任务闭环与增长钩子。

综合判断：**视觉 6/10，信息架构 5/10，核心任务体验 5/10，首次体验与信任 6/10，平台完成度 5/10，品牌一致性 5/10；当前整体约为 5.5/10。**

如果目标是能对外演示、让用户放心把电脑交给它、并可被推荐，建议先做一轮 **P0 质量修复**，再做一轮 **P1 核心任务工作区重构**。

---

## 2. 当前界面盘点

### 2.1 已有资产与优点

- **品牌方向**：青绿 → 天蓝渐变、浅色底、圆角卡片，比传统工具软件更轻、更友好；新帆船图标方向简洁，有记忆点。
- **产品定位正确**：没有做成聊天窗口，而是“桌面助手 + 任务控制 + 浮窗 + 覆盖层”，比套壳聊天框更接近真实桌面 Agent 的形态。
- **安全可信表达**：Onboarding 的“What leaves your computer”、Consent 弹窗、安全确认卡、Esc twice 提示，体现了“用户可控”的产品价值观。
- **状态机基础完整**：任务 phase、capabilities、确认卡、语音状态、桌面共享状态都有数据来源，具备做好体验的底层条件。
- **双形态外壳**：Manager 主窗口 + Floating（icon / capsule / quick） + Overlay，具备做出“轻量助手”体验的骨架。

### 2.2 页面与信息结构

| 页面/浮层 | 当前职责 | 主要问题 |
|---|---|---|
| Manager Home | 桌面卡 + 输入 + 模式 + 目标 App + 当前任务 + 回答 + 活动 | 重复状态、卡片堆叠、任务工作区不突出、空态和 Ready 文案重复 |
| Onboarding | 3 步：介绍 → 选模型/Key → 数据披露 | 左右比例失衡，右侧大量空白；概念解释偏长；缺少“先体验一次”的路径 |
| Settings | Model & keys / Voice / Behavior / Desktop | 表单长、技术术语多、主题设置实际不生效、底部 Back 归属不清 |
| History | 任务列表 | 信息密度低，只有空态，缺少筛选、详情、证据与重跑入口 |
| Floating | 图标 / 胶囊 / 快速面板 | 入口与 Manager 的“Open quick panel”按钮断开；快捷面板形态与主输入框关系不够清晰 |
| Overlay | 标注/跟随 | 出现重复标注（目标标注 + follow 标注），标签显示内部 window key |
| Confirm / Consent | 安全批准与数据披露 | 信息正确，但可读性、键盘操作、风险分级和“后果预览”仍可产品化 |

---

## 3. 具体问题清单（基于真实截图与源码的发现）

以下问题按严重程度排序，均为当前代码中可验证的现象，而非泛泛的审美意见。

### P0：直接影响信任与观感的问题

#### 3.1 头像/品牌位 Logo 被渲染成空白白色方块

- **现象**：Home 的 `hero-avatar`、左侧 rail 底部头像、Onboarding 左上角 `hero-brand`、回答卡头像均为白色圆角方块，看不到任何图标。
- **原因**：这些位置使用 `S.icon`（完整渐变圆角图标 PNG），但又叠加了 `filter: brightness(0) invert(1)`，把整张有色图标洗成纯白；再放在白色/浅色背景上就变成空白块。
- **建议**：不要用 CSS 滤镜处理“完整图标”。应提供两套资产：
  - 彩色完整图标：用于深色/中性背景；
  - 纯白独立 mark（仅帆船形状、透明底）：用于渐变头像底和浅色背景。
  或者统一用类似 Floating 的 CSS mask / SVG mask 方案。

#### 3.2 深色主题切换无效

- **现象**：点击侧栏主题按钮后界面仍为浅色；测试截图中浅色/深色两张图完全一样。
- **原因**：前端 `toggleTheme()` 发送 `save_settings` 的 `theme` 字段，但 Rust `apply_settings` 没有处理 `theme`，下一次状态推送会把界面重置回 settings 中的旧主题；Settings 里的 Light/Dark/System 选择同样受影响。
- **建议**：把 `theme` 加入 `apply_settings` 的保存字段与变更检测，补齐深色主题的验收用例（Home、Settings、Onboarding、Modal、Floating Quick、Confirm）。

#### 3.3 Manager 的 “Open quick panel” 按钮无响应

- **现象**：主界面桌面卡的“Open quick panel”按钮点击后没有打开快捷面板。
- **原因**：`open_quick` IPC 只在 Floating 的 IPC handler 中实现，Manager 的主窗口 IPC handler 没有对应分支；同时快速面板是懒创建的第二窗口，需要验证窗口创建/聚焦/关闭生命周期。
- **建议**：统一 IPC 路由，主窗口和浮窗复用同一套 `interaction` 命令处理；补充真机测试（打开、输入、发送、失焦关闭、Esc 关闭、再次打开）。

#### 3.4 Overlay 出现重复标注且标签暴露内部 key

- **现象**：真实 E04 测试中 Overlay 同时收到 `target-oc_1` 与 `a-1` 两条相同 rect 的标注，绘制两层重叠轮廓；target 标注的 label 是 `target_app:freefall-fixture:4055639763:0` 这类内部 scope key。
- **建议**：
  - 同一实体的 target 标注与 follow 标注去重，只保留一个视觉对象；
  - 标签显示人类可读的控件名/窗口名（如 `Press me`、`Notepad`），绝不显示内部 key；
  - 增加“标注合并/替换/删除”规则，避免一个控件出现两个 label。

#### 3.5 设置项暴露工程术语

- **现象**：API key 输入框 placeholder 是 `DEEPSEEK_API_KEY`（环境变量名）；Runtime 选项叫 `OpenCode agent runtime (recommended)`；运行时说明直接写“1.19.6 executable”；界面中还存在 `Planner runtime` 等内部概念。
- **建议**：
  - API key 用 `Paste your DeepSeek API key`，旁边展示 `Get key` 链接和连接测试；
  - Runtime 选项做成“智能引擎（推荐）/本地规则引擎（旧版）”之类的用户语言，把 OpenCode 版本、路径放在 Advanced / Diagnostics；
  - 所有内部名词加“人类可读名称 + 详情折叠”。

### P1：影响核心体验的问题

#### 3.6 首页信息层级混乱、状态重复

- **现象**：同一屏出现：
  - 顶栏状态 `Waiting for you`；
  - 桌面卡 `Desktop: Hidden` + 大段提示文字；
  - Hero 副标题 `Waiting for you · ready when you are`；
  - 下方 `Ready when you are` 大标题 + 说明段。
- **建议**：确立唯一状态锚点。首页只保留一个主区域：
  - 顶部一行显示“当前模式 + 目标 App + 任务状态”；
  - 中间是任务工作区（空闲时显示简洁引导/示例，执行中显示步骤与证据）；
  - 底部固定 composer；
  - 删除重复的欢迎大段文案，把“说明”移到首次使用或帮助入口。

#### 3.7 任务控制按钮常驻但大量禁用

- **现象**：桌面卡默认显示 `Cancel task`、`Pause`、`Resume`、`Revise…`，没有任务时全部灰掉；有任务时又离任务主体较远。
- **建议**：
  - 任务控制与“当前任务”绑定，只在有任务时出现，放在任务卡右侧/底部；
  - 状态化按钮：运行中显示 Pause / Revise / Stop；暂停中显示 Resume / Revise / Stop；结束后显示 Re-run / Share receipt；
  - 按钮文案统一：`Stop`（全局停止）、`Cancel task`（取消当前任务）区分清楚，避免用户不知道差别。

#### 3.8 任务执行过程仍像“日志面板”，不像“任务工作区”

- **现状**：任务对话/步骤/`say`/日志以散落方式出现在 Home 的下方卡片，缺少结构化的“计划 → 执行 → 验证 → 结果”。
- **对标**：Skydive 类产品的核心不是“聊天记录”，而是让用户随时知道：
  - 它现在在做什么？
  - 已经确认完成了什么？
  - 哪些动作还在等待确认/验证？
  - 如果暂停、修改或中断，会有什么后果？
- **建议**：设计统一的 Task Run View：
  - 顶部 Run Header：任务标题、目标 App 图标、状态、耗时、Stop；
  - 中间 Step Timeline：`观察 → 计划 → 执行动作 → 验证结果`，每个步骤可展开看证据；
  - 右侧/底部 Evidence：最近截图（仅本地可见时缩略）、已验证动作数、action journal 摘要、待确认项；
  - 结果卡：Done / Failed / Needs review，明确“实际改了什么”。

#### 3.9 Onboarding 的视觉比例与引导路径

- **现象**：左侧渐变营销区约占 40% 宽度，右侧步骤区大量空白；内容像是“先读产品说明再配置”，缺少“立刻看到它工作”的体验；Provider chips 换行不均衡。
- **建议**：
  - 两步完成：`接入模型` → `做第一个示例任务`，把“数据披露”作为完成前的信任确认卡而不是纯文本页；
  - 右侧内容垂直居中，控制宽度 420–480px；
  - Provider 用带品牌色的小卡片/网格，默认推荐 DeepSeek，demo 明确标注“仅体验，不会操作真实应用”；
  - 加入“Test connection”按钮，连接成功后再进入下一步；
  - 第一次进入主界面时预填一个针对当前环境的示例任务（如“在记事本里写一段并保存”）。

#### 3.10 设置页信息架构过重

- **现象**：Settings 以长表单呈现所有内容，默认页面占据大量垂直空间；底部 Back 按钮和左侧导航语义重叠。
- **建议**：
  - 左导航固定 4 类：`Models`、`Voice`、`Permissions`、`Desktop`；Advanced 折叠；
  - 每个字段一行“标题 + 一句解释 + 控件 + 状态”；
  - API Key 保存后显示 `Connected` / `Invalid` 状态与测试按钮；
  - 移除“Back”，使用页面内 Done/自动保存。

#### 3.11 语言与本地化不一致

- **现象**：Settings 提示“The language of the interface text follows the existing Speech language setting”，但当前 UI 实际只有英文；官网有中文版，但应用内没有中文界面。
- **建议**：
  - 要么实现 UI 语言切换（至少 English / 简体中文），要么修改这句文案，避免承诺不存在的行为；
  - 错误信息、确认卡、Onboarding 统一本地化；
  - 中文排版使用合适的字体与行高，而不是简单硬切。

#### 3.12 浮窗/快捷面板的产品定位不清晰

- **现象**：Floating 有 icon、capsule、quick 三种形态，但主界面仍以 Manager 为主，用户不知道什么时候该用哪个；Quick Panel 是第二窗口的交互复杂度较高。
- **建议**：
  - 明确“主入口是快捷键唤起 Quick Panel，Manager 是任务中心”；
  - 把全局快捷键放到 Onboarding 最后一步示范一次；
  - Quick Panel 头部展示当前目标与最近任务状态，底部保留输入与语音入口；
  - 失焦关闭、Esc 关闭、再次唤起的行为保持一致。

#### 3.13 确认卡/风险沟通可以更产品化

- **现状**：安全门禁存在且严谨，但确认卡主要展示 `summary` 文案。
- **建议**：确认卡结构化为：
  - 动作摘要（人类可读）；
  - 目标 App / 窗口 / 控件名；
  - 风险原因（为什么需要确认）；
  - 可选操作（Approve / Deny / Always allow this app? 谨慎）；
  - 倒计时与键盘快捷键；
  - 对高危动作使用不同颜色与图标，而不是所有确认长一样。

### P2：需要补齐的体验与增长能力

#### 3.14 History 页目前只是占位

- 需要：按状态/应用/时间筛选、搜索、任务详情、结果回执、证据、重跑/克隆、导出/删除。
- 建议把 History 定位为“你的自动化记录/回执中心”，而不是简单任务列表。

#### 3.15 缺少结果回执（Task Receipt）

对标 Skydive，任务完成后应给出：

- 完成了什么（一句话结果）；
- 实际执行了多少动作、验证了多少；
- 哪些应用/文件被改变；
- 失败/跳过/待确认项；
- 是否可撤销/回滚；
- 再次运行、修改指令、复制结果。

这是建立信任与促进复用的关键。

#### 3.16 缺少任务模式的可视化解释

- Dry-run / Background / Drive / Guide 四个模式目前仅用分段按钮 + 一行说明。
- 建议改为“权限等级”表达：
  - `预览（不操作）`
  - `在指定应用内操作（鼠标不动）`
  - `控制电脑（移动鼠标/键盘）`
  - `只指导我`
- 每个模式明确“能做什么 / 不会做什么 / 如何停止”。

#### 3.17 营销站、README、应用内视觉未完全统一

- 新帆船图标已同步到应用和根目录品牌资源，但需要建立单一资产源与生成脚本，避免再次出现“客户端复制了 Freefall 图标”的问题；
- 官网、README、应用图标、安装包、tray、floating 使用同一套 SVG/PNG/ICO 生成流程；
- 增加品牌回归测试（icon hash / 尺寸 / 主题快照）。

---

## 4. 对标 Skydive 的产品差距模型

| 体验维度 | Skydive 类产品特征 | Aivela 当前状态 | 优先级 |
|---|---|---|---|
| 第一次成功 | 3 分钟内完成一个可见的真实任务 | 需要先理解模式/目标 App/Key/运行时，示例不够场景化 | P0/P1 |
| 任务掌控感 | 计划、步骤、证据、结果一目了然，可随时接管 | 日志式信息，任务状态分散在多个位置 | P1 |
| 视觉信任 | 实时高亮、动作轨迹、结果回执 | Overlay 有跟随能力，但重复标注、内部标签暴露 | P0/P1 |
| 停止/干预 | 明确、持续可见、低延迟 | 有 Esc twice 与 Stop，但入口分散、可发现性一般 | P0/P1 |
| 设置体验 | 自动发现环境、最少决策 | 暴露 OpenCode/环境变量/版本等工程信息 | P0 |
| 声音体验 | 语音是一等交互，有清晰听/说状态 | PTT 与 TTS 已打通，但 UI 视觉表达弱 | P1 |
| 恢复能力 | 崩溃/重启后给出可理解的恢复卡 | 后端有 journal/recovery，前端未呈现恢复入口 | P1 |
| 增长机制 | 场景模板、可分享结果、推荐工作流 | 只有 3 个固定 quick chips，无模板/回执/分享 | P2 |

---

## 5. 优化路线图

### 5.1 P0：一周内必须完成的质量修复

目标：让产品看起来“值得信任”，而不是“半成品”。

1. 修复所有 Logo 空白：引入独立白色 brand mark 资源，移除对完整图标 PNG 的 `brightness(0) invert(1)` 处理。
2. 修复 `theme` 持久化：`apply_settings` 处理 `theme`，全界面深色主题实测通过。
3. 修复 Manager `open_quick` IPC 路由，确保快捷面板真正能打开、聚焦、输入、关闭。
4. Overlay 去重与标签人类化：同一实体只画一条，禁止显示内部 window key。
5. 统一空态与状态文案：删除重复的 “Waiting for you / Ready when you are”。
6. 清理 Settings 中的工程术语，把 API key placeholder 改为用户语言。
7. 所有交互元素补齐键盘可达性：焦点态、Esc、Enter、Tab 顺序、`aria-live`。
8. 建立截图回归测试：Home 亮/暗、Settings、Onboarding、Quick、Confirm、Overlay。

### 5.2 P1：三到六周的核心体验升级

目标：从“能干活”变成“好用的桌面智能体”。

1. **Home 任务工作区重构**：Run Header + Step Timeline + Evidence + Result；空闲时展示场景化引导。
2. **任务回执（Task Receipt）**：完成/失败/已跳过结果、证据、可重跑/复制/删除。
3. **模式与权限重构**：四种模式改为用户语言，配合目标 App 选择器与权限说明卡。
4. **Onboarding 重做**：模型接入（测试连接）+ 一个 30 秒示例任务 + 隐私确认。
5. **Revise / Pause / Resume 流程产品化**：任务运行中直接追加“修改要求”，展示新旧计划差异；恢复时给出验证卡。
6. **重启恢复 UI**：展示“上次有个未完成任务被中断”，提供 Review & Resume / Discard。
7. **History 升级**：搜索、筛选、详情、证据、重跑。
8. **系统级集成**：Windows Toast 通知（完成/需要确认）、任务栏进度、托盘状态徽标。
9. **设计系统收口**：统一图标集、字号/间距/圆角/阴影/动效 tokens，建立亮暗主题对比度检查。
10. **中英文 UI**：实现或明确隐藏未完成的本地化承诺。

### 5.3 P2：一到两个季度的差异化能力

1. **Playbooks / 场景模板**：根据前台 App 推荐可一键执行的示例，支持用户保存为个人模板。
2. **Live 协同驾驶**：更明显的语音状态、实时字幕、随时打断与继续。
3. **多任务队列/工作区**：任务切换、优先级、定时/触发器。
4. **可分享的任务回执**：导出图片/文本，带隐私脱敏，用于团队协作与传播。
5. **隐私与审计中心**：清楚展示每次任务发给了哪些服务、看到了哪些 App、保留了什么数据。
6. **生态与扩展**：MCP 工具市场/技能包/社区模板。
7. **可选遥测与崩溃上报**：默认关闭，明确 opt-in，用于驱动真实产品迭代。

---

## 6. 关键页面改版草图（文字版）

### 6.1 Home（空闲态）

```
[Header] Aivela | 当前：Background · Notepad | Waiting for you
--------------------------------------------------------------
[主任务区]
  今天想让我帮你做什么？
  [ 输入框：Ask Aivela to do something...        ] [Hold to talk]
  示例：整理这份文档 / 在浏览器填写表单 / 总结当前窗口

[快速权限条]
  Scope: [Notepad ▾]    Mode: [Background ▾]   [How it works]

[最近任务]
  · 10:24 在 Notepad 写入 Aivela says hello 42.    Done  >
```

### 6.2 Home（运行中）

```
[Run Header]
  在 Notepad 中写入并保存            Background · 00:18
  [Pause] [Revise] [Stop]

[Step Timeline]
  ✓ 观察当前窗口（Notepad）
  ✓ 点击文本编辑区
  ✓ 输入 “Aivela says hello 42.”
  ✓ 验证文本已出现
  ⏳ 等待用户确认保存动作

[Evidence]
  Verified: 3   Pending: 1   Journal: 8 actions
  [查看截图缩略图] [展开操作日志]
```

### 6.3 Quick Panel

- 结构：顶部品牌 + 当前目标状态；中间输入 + 语音按钮；底部最近任务/停止按钮。
- 快捷键提示固定可见；打开后焦点自动进入输入框；Esc/失焦行为统一。

### 6.4 Settings

- `Models`：Provider 卡片 → API key（密码框 + 测试连接 + 状态）→ 默认模型。
- `Voice`：麦克风选择、PTT 快捷键、STT 服务、TTS 开关、试听按钮。
- `Permissions`：模式说明、允许的 App、Drive 模式授权、数据发送说明。
- `Desktop`：启动行为、托盘图标、主题、语言、浮窗位置。
- `Advanced`：折叠显示 Runtime / OpenCode 路径 / 日志。

---

## 7. 设计系统与前端工程建议

### 7.1 视觉规范

- 品牌主色只用于主 CTA、选中态、品牌图形；大面积使用中性底与细边框，避免所有卡片都带渐变描边造成廉价感。
- 统一圆角：卡片 16–20px，按钮 10–12px，胶囊 999px；统一阴影两级。
- 字号：11/12/13/14/16/20/28，行高 1.35–1.5；避免 body 13.5px 造成半像素模糊。
- 动效：状态过渡 150–220ms，支持 `prefers-reduced-motion`；避免所有卡片同时动画。

### 7.2 前端架构

- 将当前 1400+ 行单文件 `index.html` 拆成模块化组件/模板（至少按 view + modal + render function 拆分），降低 UI 改动回归风险。
- 建立统一状态渲染层，避免同一状态在 Server snapshot / interaction slice / DOM 之间出现多份真相。
- 增加前端单元/快照测试（主题、图标、按钮状态、确认卡、空态）。
- 增加 Windows 高对比度、200% 缩放、键盘导航与屏幕阅读器基础支持。
- 把所有 UI 事件（open_quick、theme、错误提示、任务控制）纳入同一 IPC contract 与集成测试。

---

## 8. 衡量产品是否变好的指标

| 类型 | 指标 | 目标 |
|---|---|---|
| 激活 | 安装后 3 分钟内完成第一个任务的比例 | > 60% |
| 激活 | Onboarding 完成率 | > 80% |
| 成功 | 真实任务完成率 / 需人工接管率 | 持续提升完成率、降低接管率 |
| 信任 | 确认卡拒绝率、撤销率、错误理解反馈 | 用于优化风险文案与权限分级 |
| 体验 | 快捷键→胶囊可见 P95、状态→UI P95、标注更新 P95 | ≤200ms / ≤100ms / ≤200ms |
| 稳定性 | 崩溃率、任务中断恢复成功率、无遗留子进程 | 持续提升 |
| 可访问性 | 键盘可完成核心任务、对比度 AA、200% 缩放不破版 | 100% 关键路径 |
| 质量 | P0 UI 缺陷数、截图回归通过率 | 0 / 100% |

---

## 9. 证据与出处索引

- Logo 空白问题：`clients/windows-app/ui/index.html` 中 `.hero-avatar img`、`.rail-avatar img`、`.hero-brand img`、`.answer-avatar img` 使用 `filter: brightness(0) invert(1)`。
- 主题问题：`clients/windows-app/ui/index.html` 的 `saveTheme()` 发送 `save_settings { theme }`；Rust `clients/windows-app/src/main.rs` 的 `apply_settings` 未处理 `theme`。
- Quick Panel 按钮：`clients/windows-app/ui/index.html` 发送 `open_quick`；`clients/windows-app/src/main.rs` 仅在 `MainMsg::IpcFloating` 处理 `open_quick`，主窗口 `MainMsg::Ipc` 缺失对应分支。
- 设置术语：`clients/windows-app/ui/index.html` Settings 页中的 API key placeholder、Runtime 文案。
- Onboarding / Home 截图：`D:\tools\ui-review\home-light.png`、`settings-light.png`、`onboarding-1/2/3.png`、`home-dark.png`（本地临时验收截图，不提交仓库）。
- Overlay 重复标注/内部标签：真机 E04 验收日志中同时出现 `target-oc_1` 与 `a-1`，label 为 internal window key。
- 图标资产回归：`assets/` 与 `clients/windows-app/assets/` 曾与 Freefall 图标 hash 相同；现已统一为帆船品牌图标，后续应由单一生成脚本产出一套资源。

---

## 10. 最终建议

**不要先做“更多功能”，先做“更像一个完整产品”。**

Aivela 的底层已经具备竞争力，当前最值得投入的顺序是：

1. **P0 修掉所有让用户觉得“这是半成品”的可见缺陷**（Logo、主题、按钮、Overlay 标签、内部术语）。
2. **P1 把 Home 从“表单+日志”重构成“任务工作区”**，并把任务回执、暂停/继续/修改/恢复做成闭环。
3. **P1 重做 Onboarding 与 Settings**，让非技术用户在 3 分钟内完成第一次成功，不再需要理解 OpenCode、环境变量、运行时等工程概念。
4. **P2 再做模板、分享、历史沉淀与生态能力**，形成 Skydive 难以轻易复制的本地化、可控、可审计优势。

如果只选一件事先做：**把 Home 的运行态做成真正可读的 Task Run View，并让任务回执成为每次任务的默认结尾。** 这会同时提升信任、掌控感、成功率和产品“高级感”。
