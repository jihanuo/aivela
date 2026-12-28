# P4 组 C · 主线接线说明（input_monitor）

本文是 `extensions/p4/input_monitor/` 交付给主线的接线约定。本包**不注册任何 hook、不发送任何键鼠、不控制系统光标、不恢复任务**；主线沿用现有物理输入通道（`clients/windows/src/win/monitor.rs` 的 `Monitor::start/drain`、`hooks::keyboard/mouse`、`input.takeover`、`hotkey.rs`、`voice.rs`），只补字段、记录自有注入、读取分类结果并做出原有冻结/恢复决策。

- 契约版本：P4.1（`schema="p4.1"`, `producer="C"`）
- 事件：`input.physical`（仅匿名关联与时间，`source="physical"` 时才允许）、`input.classified`（其余来源分类，含 `category` 匿名类别、`kind`、`button/repeat/modifiers` 及故障 `reason`）、`display.changed`（匿名 epoch/监视器数量/不可逆摘要，不含原始矩形）
- 核心纯逻辑无依赖；`live` feature（默认开启）只加 `windows = "=0.62.2"`，仅用于 `probe --live/--topology` 的显式探针和只读显示器枚举。`clients/Cargo.toml`、`clients/Cargo.lock` 未改。

## 1. 现有 UserEvent 已丢失的字段

现有 `freefall_client_core::safety::UserEvent { kind, tag, t }`（`clients/core/src/safety.rs`）和 `hooks.rs` 转换只保留了 6 种 kind、`dwExtraInfo` 标签和 `f64` 秒。以下字段需要主线在 `hooks.rs`/`monitor.rs` 补齐并传给 `HookSink`；`InputSample` 对应字段只用于本地，**不会写进 P4.1 事件**：

| 丢失字段 | 来源（Win32） | 本包字段 | 用途 / 为什么需要 |
|---|---|---|---|
| 系统注入标志 | `KBDLLHOOKSTRUCT.flags & LLKHF_INJECTED`（0x10）、`MSLLHOOKSTRUCT.flags & LLMHF_INJECTED`（0x01） | `RawInput.injected` | 区分硬件与注入；单独不够，但 `OwnInjected` 必须具备 |
| 按钮身份 | `wparam`（`WM_LBUTTONDOWN`/`RBUTTONDOWN`/`MBUTTONDOWN`/`XBUTTONDOWN` 与 `mouseData` 高字 X1/X2） | `RawInput.kind = ButtonDown/Up(Button)` | 现有 `MouseDown` 丢按钮；验证自有动作是否匹配 |
| 按下/释放/重复 | `WM_KEYDOWN` 自动重复没有独立字段 | `repeat`（`HookSink` 用原子 `KeyBits` 由 down/up 边沿计算） | 按住 Esc 的重复 `WM_KEYDOWN` 目前会被 `InputArbiter`/`KillSwitch` 当成第二次按下而误杀；`repeat=true` 明确标为按住重复 |
| Esc 的释放 | 现有 `UserEventKind::KeyUp` 无 `escape` 标记 | `SampleKind::EscapeUp` / `EscapeDown` | 按住/两次 Esc 的边沿状态与 `EscTracker`（只有非重复按下计数一次） |
| 必要修饰态 | `GetAsyncKeyState`/`KeyBits`（Ctrl/Alt/Shift/Win 的 VK） | `InputSample.modifiers`（bit：ctrl=1,alt=2,shift=4,win=8） | 只保留必要修饰位，不记录字符/vk |
| 指针坐标 | `MSLLHOOKSTRUCT.pt`（`POINT`，虚拟桌面物理像素，有符号） | `RawInput.kind` 内 `point_px` / `InputSample.point_px` | 仅本地做 DIP<->像素转换；**禁止进入 P4.1/统计文件** |
| 显示代次 | 主线显示器拓扑 epoch | `display_epoch` | 拓扑过期点/旧锚点失效（`GeometryError::EpochMismatch`） |
| 单调纳秒时基与误差 | 现有 `f64` 秒（`Instant::elapsed().as_secs_f64`） | `t_ns: u64`、`EventMeta.clock_id/error_ns` | P4.1 要求本地单调纳秒；跨时钟不猜 |
| 宿主动作关联 | 现有只有可复制的 `EVENT_TAG` | `OwnDispatchLog` + `action_id` | 自有注入必须三证齐全：可信记录 + 注入标志 + 动作/标签/窗口一次匹配 |
| 事件序号 | 无 | `queue.next_seq()` / P4.1 `seq` | 每流从 1 递增、单写者 |

`hooks.rs::keyboard/mouse` 目前只传 `wparam, vk/extra, t`。主线需要新增一个保留上述字段的 `RawHookEvent`（或直接在 `monitor.rs` 的 `keyboard/mouse` 回调内构造 `RawInput`），并按第 2 节调用 `HookSink::on_hook`。不要改 `hooks.rs` 的旧语义用于旧调用方；可以并行保留旧 `UserEvent` 直到旧消费方迁移完。

## 2. 上游调用点示意（主线补字段的位置）

### 2.1 自有 `SendInput` 前写可信记录：`clients/windows/src/win/input.rs`

现有 `fn send(records: &[Record]) -> usize` 在调用 `SendInput` 前逐个 `Record`（键/鼠标/滚轮）。主线在这里为每个实际要发送的动作记录一条 `OwnDispatch`（使用宿主已分配的动作/计划 id，匿名整数即可）：

```rust
// 伪代码，主线合入时按实际 action id 接入
let t_ns = clock.now_ns();                       // 与 hook 回调同一 MonoClock
own_log.record_auto(action_id, t_ns, match r {
    Record::Mouse { flags, .. } if is_move(flags) => DispatchKind::Move,
    Record::Mouse { button: Left, down: true, .. } => DispatchKind::ButtonDown(Button::Left),
    Record::Mouse { button: Left, down: false, .. } => DispatchKind::ButtonUp(Button::Left),
    Record::Mouse { wheel: true, .. } => DispatchKind::Wheel,
    Record::Key { vk, down: true, .. } => DispatchKind::KeyDown { vk },
    Record::Key { vk, down: false, .. } => DispatchKind::KeyUp { vk },
    ...
});
send(records);
```

约束：
- 只有真正调用 `SendInput` 时才写记录；记录必须在 `SendInput` 之前（默认窗口 `DEFAULT_OWN_WINDOW_NS = 50ms`）。
- 记录一次性：`OwnDispatchLog::try_match` 命中后删除，重复注入不能复用。
- 若记录未写入（例如已有后台 `PostMessageW` 路径不经过 hook，不需要记录），注入事件会保守落入 `Unknown`/`ForeignInjected`（阻断），不会放松现有安全策略。
- 若某个环境未设置 `EVENT_TAG` 或标签被系统丢，事件为 `ForeignInjected`（阻断）；现有安全策略的保守性不变。

### 2.2 现有监听入口补字段：`clients/windows/src/hooks.rs` 与 `win/monitor.rs`

保留现有 `Monitor::start()`（`SetWindowsHookExW(WH_KEYBOARD_LL/WH_MOUSE_LL)`、独立的 hook 线程与消息循环，始终 `CallNextHookEx` 不吞事件）。在 `keyboard`/`mouse` 回调中（`HC_ACTION` 分支）：

```rust
// monitor.rs 现有回调内，t 从 Instant 改为/补充单调纳秒
let t_ns = mono_clock.now_ns();
let raw = RawKind::ButtonDown {
    button: Button::Left,
    point_px: Some((m.pt.x, m.pt.y)),
};
let injected = (m.flags & LLMHF_INJECTED) != 0;
let tag = m.dwExtraInfo as i64;
sink.on_hook(t_ns, raw, injected, tag);   // 只打时间戳/原子状态/非阻塞投递
```

- 键盘：`WM_KEYDOWN/WM_SYSKEYDOWN` → `RawKind::KeyDown { vk: k.vkCode }`；`WM_KEYUP/WM_SYSKEYUP` → `KeyUp`；`injected = k.flags.0 & LLKHF_INJECTED.0 != 0`；`tag = k.dwExtraInfo as i64`。
- 鼠标：`WM_MOUSEMOVE` → `Move { point_px: (x,y) }`；左/右/中/X1/X2 的 down/up → `ButtonDown/Up { button, point_px: Some((x,y)) }`；`WM_MOUSEWHEEL/WM_MOUSEHORIZWHEEL` → `Wheel { point_px: Some((x,y)) }`；X 按钮取 `mouseData >> 16`（1=X1，2=X2）。
- `t_ns` 必须来自单调时钟（`MonoClock` 或等价 `Instant` 基准），不用系统墙钟；`clock_id` 写进 `EventMeta`，未校准 `error_ns=null`。
- 保留现有 `Chord`/talk 热键过滤：被静音/被过滤掉的 talk 键不应作为用户接管；主线可在 `Chord::process` 过滤后只对“通过过滤的事件”调用 `sink.on_hook`，避免把 PTT 热键误当接管（当前 `voice.rs`/`hotkey.rs` 行为保留）。
- 不要再注册第二套 `WH_KEYBOARD_LL`/`WH_MOUSE_LL`，也不要替换现有 `Monitor`；`HookSink` 是纯数据处理，不调用 `SetWindowsHookEx`。

### 2.3 会话读取与决策：保留 `input.takeover` / Esc / 冻结 / 恢复

现有会话在 `drain()` 后把 `UserEvent` 交给 `InputArbiter`（`counts_as_user_input`、`tag != EVENT_TAG`、Esc 两次）。主线改为从 `InputQueue::drain()` 取 `InputSample`，按以下规则映射（**决策仍归主线**）：

```rust
for s in queue.drain() {
    match s.kind {
        SampleKind::HookLost => { /* 现有 hooks_lost 失败安全：停止/冻结；保留 Esc 两次逻辑 */ }
        SampleKind::Overflow => { /* 立即阻断新动作 + 冻结，等待显式恢复；旧代次不再写 */ }
        SampleKind::TopologyChanged => { /* 使旧锚点/缓存失效；刷新 TopologyStore；见第 3 节 */ }
        SampleKind::EscapeDown if s.repeat => { /* 按住重复：忽略，不算第二次按下 */ }
        SampleKind::EscapeDown => { /* 保留主线的单 Esc 接管 / 双 Esc 停止（KillSwitch::on_escape） */ }
        SampleKind::EscapeUp => { /* 只更新边沿状态，不计数 */ }
        _ => match s.source {
            InputSource::OwnInjected => { /* 走现有 EVENT_TAG 忽略分支（可核验 action_id 日志） */ }
            InputSource::Physical => { /* 走现有“用户输入接管”分支：input.takeover/NACK/冻结 */ }
            InputSource::ForeignInjected | InputSource::Unknown => {
                /* 保守阻断：比现有“其他程序注入也算用户”更严格，绝不忽略、绝不计真人样本 */
            }
        }
    }
}
```

- 现有 `counts_as_user_input` 对应的计数：`Physical`（以及保守的 `ForeignInjected`/`Unknown` 若需要）更新 `USER_INPUT` 原子计数，`OwnInjected` 不计数；保持 `keys::TypingWatch` 立即停止打字的语义。
- `InputArbiter` 的鼠标移动 3 次/250ms 触发接管仍由主线按现有逻辑做（本包队列会把连续 Move 合并，保留首次有效移动时间；主线若要按移动频率计数，应在合并前统计原始 Move 或使用队列统计字段 `coalesced_moves`/原始回调计数；这一点需主线确认）。
- **Esc 保持主线独占**：`EscTracker` 可辅助，但窗口/双 Esc 时间阈值（现有 1.0s）与 `KillAll` 决策不迁移。`repeat=true` 的 `EscapeDown` 不得传给 `KillSwitch::on_escape`。
- **冻结后旧写入 0**：主线在收到 `Physical`/`ForeignInjected`/`Unknown`/`Overflow`/`HookLost` 时沿用现有立即冻结 + NACK 在途 + 释放自有按下的键；本包不发送任何释放/按键。
- `Overflow` 后主线不得继续接受输入直到显式恢复（比如重新安装/清空队列 + 用户确认）。

## 3. 锁屏、注销、远程会话切换、hook 失效、显示热插拔

### 3.1 显示热插拔 / DPI 缩放变化 / 旋转
- 主线监听 `WM_DISPLAYCHANGE`、`WM_DPICHANGED`（宿主窗口）或定期调用只读拓扑枚举（`probe` 中 `live::read_topology` 是参考实现：`EnumDisplayMonitors` + `GetMonitorInfoW` + `GetDpiForMonitor(MDT_EFFECTIVE_DPI)` + `EnumDisplaySettingsW` 取旋转）。
- 新拓扑 epoch 严格递增：`TopologyStore::install(new_epoch, monitors)`（校验不重叠/正矩形/DPI/工作区）；同时通知输入层 `sink.on_topology_changed(now_ns, new_epoch)`，这会：
  - 原子更新后续样本的 `display_epoch`；
  - 入队 `SampleKind::TopologyChanged`，映射为 `display.changed` P4.1 事件（只含 epoch、monitor 数量、非可逆 `topology_digest`、reason）。
- 旧锚点/缓存点因 `epoch` 不符返回 `GeometryError::EpochMismatch` 或 `is_anchor_valid` 为 false；禁止自动把旧像素夹到新屏幕。所有缓存窗口目标锚点必须带 `(monitor_id, display_epoch)`。
- 跨屏目标必须显式选择锚点：`Topology::select_monitor_for_anchor(target_rect_px, Anchor::{TopLeft,TopRight,BottomLeft,BottomRight,Center}, epoch)` 或 `to_desktop_px_for_target(local_dip, target_rect_px, anchor, epoch)`；锚点落入间隙/多屏重叠/空矩形返回错误不夹取。矩形半开（右/下不含），锚点取矩形内实际像素（右/下为 `right-1`/`bottom-1`，Center 为 `left+(w-1)/2`）。

### 3.2 锁屏、注销、远程会话切换
主线在 `WTSRegisterSessionNotification` 的 `WM_WTSSESSION_CHANGE`（或等价会话事件）处理：
- 锁屏/断开/远程切换/注销开始时：
  1. 立即冻结（若正在驱动）并停止接受新输入；
  2. `own_log.clear()` 清空未匹配的宿主派发记录（旧 `SendInput` 不能事后匹配）；
  3. `sink.reset_keys()` 清空原子按下位，避免解锁后卡住修饰键或错误重复判定；
  4. `TopologyStore::invalidate()` 令 epoch 递增使所有旧锚点失效（或重新枚举新 `install`）；并用 `sink.on_topology_changed(now_ns, new_epoch)` 通知；
  5. 队列中未处理的输入由主线按策略丢弃/冻结（不继续执行旧计划）。
- 恢复/解锁后：必须重新校验授权与拓扑，再允许写入；旧代次/旧锚点一律拒绝。
- 现有 `Monitor`/`hooks_lost` 的失败安全语义保持：hook 线程 `GetMessageW == -1` 时仍按现有机制触发 `hooks_lost`（Esc 两次）；同时调用 `sink.on_hook(now_ns, RawKind::HookLost, false, 0)` 让 P4.1 记录 `HookLost`（`input.classified` failed）并置 `hooks_lost()` 原子标志。`RawKind::HookLost` 由 hook 线程死亡/显式停止触发，主线只读。

### 3.3 hook 失效 / 停止 CLI 修复或 `--live`
- `probe --live` 只在显式 `--live --allow-live --seconds N` 下安装 hook；限时结束、异常或 panic 时，线程内的 `UnhookGuard` 在 Drop 中调用 `UnhookWindowsHookEx` 卸载两个 hook，并打印 `live: monitoring=stopped ... hooks_removed=true`；`SetWindowsHookExW` 第二个失败会卸载第一个后退出。**本轮未运行 `--live`**。
- 生产主线停止时沿用现有 `Monitor::drop`（清 SINK、`PostThreadMessageW(WM_QUIT)`，hook 线程退出时自己 `UnhookWindowsHookEx`），并额外：
  - `queue.close()`（后续 `HookSink::on_hook` 返回 `Closed`，不遗留队列）；
  - `sink.reset_keys()`、`own_log.clear()`；
  - 确认线程 join 后才释放；不保留全局 `SINK` 引用。
- 不得在停止后遗留第二套 hook 或继续向 E 写事件。

### 3.4 锁屏/hook 丢失时的队列语义
- `HookLost`、`Overflow`、`EscapeDown`、按钮、滚轮均为关键事件：队列饱和时先驱逐最老的 `Move` 腾位，仍满时使用 `capacity + 8` 余量并在极限计数（`dropped_critical`）同时置 Overflow，绝不静默丢弃（可见标志 + 事件）。
- `Overflow` 立即通过 `InputQueue::overflowed()` 原子标志可见（不需要先 drain），并作为 `Overflow` 样本排在触发位置；`overflow_count()` 累计不重置。

## 4. 坐标只在本地短时存在 / 脱敏

- `InputSample.point_px` 只在内存里存在，用于本地 `TopologyStore::to_local_dip` / `to_desktop_px`，主线用完即弃，不写日志、不写 P4.1、不发给模型/网络。
- P4.1 事件仅包含：18 个必填字段 + `sample_id`/`action_id`（匿名整数）+ `category`（physical/own_injected/foreign_injected/unknown）+ `kind` + `button` + `repeat` + `modifiers`（bit）+ `reason`；`display.changed` 只含 `monitor_count`/`topology_digest`/`reason`。
- 不写入键入字符、剪贴板、窗口标题、控件内容、令牌、真实用户名、绝对私有路径；`validate_line` 会拒绝 `point_px/vk/key/char/text/clipboard/window_title/hwnd/username/token/path/...` 键与 `C:\`、`\Users\`、`/home/`、`AppData` 等值片段，`validate_stream` 校验 seq 连续、单 run/单 producer。
- 窗口客户区原点与 WebView 缩放：**由主线提供**。本包输入为虚拟桌面物理像素，`to_local_dip` 得到的是对应显示器局部 DIP（原点为显示器左上角）；主线如需窗口局部坐标，先用自己的客户区原点/缩放计算，不要再套用本包的显示器 DPI 缩放。`to_desktop_px` 逆变换只加显示器原点并最终一步四舍五入。

## 5. 事件与统计（给 E）

- `input.physical`：仅 `InputSource::Physical` 且 `result="ok"`；`source` 字段按运行模式标记（`synthetic`/`replay`/`physical`），合成/回放事件不能声称 `physical`；`category` 恒为 `physical`。
- `input.classified`：`OwnInjected`（ok, category own_injected）、`ForeignInjected`（blocked）、`Unknown`（unknown），以及 `HookLost`/`Overflow`（failed, reason）；便于 E 分开统计非真人来源。
- `display.changed`：`display_epoch`、`monitor_count`、`topology_digest`、`reason`；主线独占的 `local.blocked`/`gateway.blocked`/`resume.checked` 等决策事件本组绝不生成（`validate_line` 对 C 拒绝）。
- 单写者：一个运行一个 `EventStream`/文件；重启换 `run_id`；`seq` 从 1 连续。`samples.jsonl`/`invalid.jsonl` 见 `build/v35/p4/C/r001/`。

## 6. 主线待办清单（最小改动面）

1. `clients/core/src/safety.rs`（或本地适配结构）：保留旧 `UserEvent` 兼容，同时新增/旁路携带 `injected, button, repeat, point_px, modifiers, display_epoch, t_ns/clock_id, action_id` 的原始事件；`InputArbiter` 的 `KeyDown { escape }`/鼠标/滚轮逻辑只消费分类后的 `InputSample`（或主线自己转换）。
2. `clients/windows/src/hooks.rs`：`keyboard()`/`mouse()` 增加返回注入标志、按钮、坐标、repeat 的转换或新增函数；保留旧函数给未迁移调用方。
3. `clients/windows/src/win/monitor.rs`：在 `keyboard`/`mouse` 回调内构造 `RawKind` 并 `sink.on_hook(mono_now, kind, injected, tag)`；`Monitor` 新增 `on_lost`/停止时 `queue.close()`/`sink.reset_keys()`；`GetMessageW == -1` 时同时入队 `HookLost`。
4. `clients/windows/src/win/input.rs::send()`：`OwnDispatchLog::record_auto(action_id, now_ns, DispatchKind)` 在 `SendInput` 前调用；只对带 `EVENT_TAG` 的 drive 路径记录。`action_id` 来自主线计划/动作 id（匿名）。
5. `clients/windows-app/src/session.rs` / `voice.rs` / `hotkey.rs`：保留 `input.takeover`/Esc/冻结/恢复决策；把 `ForeignInjected`/`Unknown` 纳入现有阻断；`OwnInjected` 忽略；PTT `Chord` 过滤后的 key 不进接管；`Voice` 不需要改动协议。
6. 显示事件：主线注册 `WM_DISPLAYCHANGE`/`WM_DPICHANGED`（或复用现有窗口/拓扑枚举）→ `TopologyStore::install` + `sink.on_topology_changed`；锁屏/会话事件 → `own.clear()` + `sink.reset_keys()` + `store.invalidate()` + `sink.on_topology_changed`。
7. `EventStream`：主线把 `input.physical`/`input.classified`/`display.changed` 写进每运行单写者 JSONL（带主线 run_id/session_id/turn_id/task_id/attempt_id/revision/capture_epoch/clock_id/error_ns/level）；本包提供 `EventStream`/`write_jsonl` 可直接用。缺上游标识写 `null`，禁止推测绑定。

## 7. 依赖与编译

- 独立包：`D:\aivela\aivela\extensions\p4\input_monitor\Cargo.toml` 自带空 `[workspace]`；`Cargo.lock` 归 C 组；不改 `clients/Cargo.toml`、`clients/Cargo.lock`。
- 纯逻辑默认无依赖；`live` feature（默认开启）只依赖已缓存 `windows = "=0.62.2"`（features：`Win32_Foundation`, `Win32_Graphics_Gdi`, `Win32_System_LibraryLoader`, `Win32_System_Threading`, `Win32_UI_HiDpi`, `Win32_UI_WindowsAndMessaging`）。关闭纯逻辑：`--no-default-features`。
- 主线合入时可只把 `src/classify.rs`/`geometry.rs`/`queue.rs`/`lib.rs`/`json.rs` 拷入其内部模块或作为独立 crate 引用；`windows` 依赖不是本包核心必需，主线已有同版本 `windows` 依赖。

## 8. 验收与未运行项

- L1（已运行）：46 项单测/集成测试（classify 13、event 7、geometry 11、queue 12、scenario 3），8 个回放场景全部通过，3414 条合成几何用例 max_error=0，samples/invalid 校验通过。证据：`build/v35/p4/C/r001/`。
- 原生只读（已运行）：`probe --topology` 单屏 1600×1000 @96 DPI 枚举成功（无 hook、无输入）。
- L2 主线联调 / `--live` 键鼠探针（未运行）：需要主线先补 UserEvent 字段并接线；`--live` 需要用户明确授权安装全局 hook，本轮以退出码 2 拒绝且未安装。
- L3/L4 真实应用/安装包/真人与多屏 DPI（未运行）：需授权与多显示器环境；单屏无法实测 100/125/150/200% 跨屏 P95 ≤4 DIP、物理接管 ≤50 ms。不得用回放/合成补真人配额。