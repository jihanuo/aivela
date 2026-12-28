# V3.5 第四阶段 · C 组交付记录（物理输入来源判定、显示器拓扑与坐标转换）

> 任务名：`input_monitor`；独立 Rust 包 `extensions/p4/input_monitor/`。
> 接口契约：P4.1（`schema="p4.1"`，`producer="C"`，事件 `input.physical` / `input.classified` / `display.changed`）。
> 本轮结论：**模块通过（L1）**。L2 主线联调 / `--live` 键鼠探针 / L3 / L4 均未运行，原因见第 7 节。

## 1. 现场与基线

| 项 | 值 |
|---|---|
| 产品仓 | `D:\aivela\aivela`，分支 `dev`，HEAD `535da4eff417b239172b31f3a68494fb5857804b` |
| 共享仓（只读） | `D:\aivela\freefall-windows`，分支 `dev`，HEAD `a0d3ecc66e9a525ed89c8baeda38365a531bc8a3` |
| 启动时检查 | `git status --short -- extensions/p4 docs/v3/p4` 仅显示 `?? extensions/p4/`、`?? docs/v3/p4/`；`extensions/p4/input_monitor/` 不存在，无同名在制冲突；未覆盖 A/B/F 任何文件 |
| 本组白名单 | `extensions/p4/input_monitor/`、`docs/v3/p4/C.md`、`build/v35/p4/C/<run_id>/`（本次 `r001`） |
| 未触碰 | 主线 `clients/` 全部文件、`src/`、共享仓、`clients/Cargo.toml/lock`、A/B/F 交付物、CI、脚本；未运行任何写 git 命令；未安装全局 hook、未发送键鼠 |

工作树含主线大量未提交成果（只读参考当前工作树，非 HEAD）：`clients/windows/src/hooks.rs`（`keyboard`/`mouse`/`counts_as_user_input`/`hooks_lost`，`UserEvent` 仅 kind/tag/t，标签 `dwExtraInfo`）、`clients/windows/src/win/monitor.rs`（`Monitor::start/drain`、`user_input_count`、`configure_talk_key`、`Chord` 过滤）、`clients/windows/src/win/input.rs`（`SendInput` 用 `EXTRA_INFO`/`EVENT_TAG` 标 `dwExtraInfo`）、`clients/core/src/safety.rs`、`clients/windows-app/src/hotkey.rs` / `voice.rs`。

## 2. 交付物

新增（全部为本组路径）：

```
extensions/p4/input_monitor/
  Cargo.toml                 # 独立包，空 [workspace]，本组锁定依赖
  Cargo.lock                 # 本组生成（pin windows =0.62.2）
  src/lib.rs                 # 公开类型、Fault、P4.1 JSONL 序列化/校验（脱敏）
  src/classify.rs            # Physical/OwnInjected/ForeignInjected/Unknown 分类、OwnDispatchLog、KeyBits、EscTracker
  src/geometry.rs            # Topology/TopologyStore、DIP<->px、Anchor、GeometryError
  src/queue.rs               # 有界队列、Move 合并、Overflow 独立信号、HookSink、MonoClock
  src/json.rs                # 零依赖 JSON 读写（离线无 ryu/serde_json）
  tests/classify.rs          # 13 项
  tests/event.rs             # 7 项
  tests/geometry.rs          # 11 项
  tests/queue.rs             # 12 项
  tests/scenario.rs          # 3 项
  examples/probe.rs          # 默认离线回放；--live 显式限时探针（实现但本轮未运行）
  examples/wiring_example.rs # 可编译主线接线示意（无 hook）
  INTEGRATION.md             # 上游调用点、UserEvent 丢失字段、锁屏/热插拔/停止语义
docs/v3/p4/C.md              # 本文件
build/v35/p4/C/r001/         # 证据（gitignore）
```

## 3. 接口摘要

- **P4.1**：`EventMeta { run_id, session_id?, turn_id?, task_id?, attempt_id?, revision, capture_epoch?, clock_id, error_ns?, level, source }`；`EventStream::{push_sample, push_display_changed, push_fault}` 生成 18 必填字段 + 可选 `sample_id/action_id/category/kind/button/repeat/modifiers/reason/monitor_count/topology_digest`；`write_jsonl` 单写者；`validate_line`/`validate_stream` 校验类型、枚举、seq 连续、单 run/producer、禁用内容键/私有路径值、C 不得伪造主线决策事件（`local.blocked`/`gateway.blocked`/`resume.checked` 等）。
- **来源分类**（`src/classify.rs`）：
  - `pub fn classify(raw: RawInput, own_dispatch: &OwnDispatchLog) -> InputSample`（无状态；`repeat` 由调用方/`Classifier` 提供）
  - `Classifier::ingest(RawInput) -> InputSample`（原子 `KeyBits` 计算 repeat/修饰态，`EscTracker` 统计非重复 Esc 按下）
  - `RawInput { seq, t_ns, kind: RawKind, injected, tag, repeat, modifiers, display_epoch }`
  - `RawKind = Move{point_px} | ButtonDown{button, point_px} | ButtonUp{...} | Wheel{point_px} | KeyDown{vk} | KeyUp{vk} | HookLost | TopologyChanged | Overflow`
  - `InputSample { seq, t_ns, source, kind: SampleKind, display_epoch, point_px: Option<(i32,i32)>, button: Option<Button>, repeat, modifiers, action_id: Option<u64> }`；`SampleKind = Move | ButtonDown | ButtonUp | Wheel | KeyDown | KeyUp | EscapeDown | EscapeUp | HookLost | TopologyChanged | Overflow`
  - `OwnInjected` 仅在 **三者同时成立**：宿主 `OwnDispatch` 记录（一次性、`try_match` 消费）+ `injected=true` + `tag==EVENT_TAG (0x05C7_D1FE)` + 动作（kind/button/vk）与 50 ms 窗口匹配。仅注入位→`ForeignInjected`（tag 不同）或 `Unknown`（tag 相同无记录）；仅时间接近/错动作/过期/复制 tag→`Unknown`；硬件（`injected=false`）→`Physical` 且不消费记录。`ForeignInjected`/`Unknown` 交主线保守阻断，绝不计真人样本。
  - 事件不携带字符、剪贴板、窗口标题、控件内容；一般按键只落 `repeat`/必要修饰 bits；Esc 单独为 `EscapeDown/EscapeUp`，按住重复标 `repeat=true`，`EscTracker` 不重复计数。
  - **UserEvent 丢失字段**：`injected`、按钮身份、`repeat`、`EscapeUp` 标记、`point_px`、修饰态、`display_epoch`、单调纳秒/`clock_id`、`action_id`（清单与调用点见 `INTEGRATION.md` 第 1–2 节）。
- **几何**（`src/geometry.rs`）：`Topology { epoch, monitors: [Monitor { id, rect_px, work_px, dpi_x, dpi_y, rotation }] }`，有符号虚拟桌面物理像素，半开矩形；`Topology::{new, to_local_dip(point_px, monitor_id, epoch), to_desktop_px(local_dip, monitor_id, epoch), monitor_at, anchor_px, select_monitor_for_anchor, to_desktop_px_for_target, is_anchor_valid, digest}`；`TopologyStore::{install, install_topology, invalidate, snapshot, to_local_dip, to_desktop_px, to_desktop_px_for_target, monitor_at, is_anchor_valid}`。局部 DIP = `(px − 原点) × 96 / 轴 DPI`；反向先乘 `dpi/96` 加原点、**最终一步四舍五入**；间隙/越界/错误屏/过期 epoch/不唯一锚点/空矩形/非法拓扑均返回 `GeometryError`，不夹到最近屏幕。跨屏目标用指定 `Anchor`（TopLeft/TopRight/BottomLeft/BottomRight/Center）选屏。窗口客户区原点与 WebView 缩放由主线提供（本包不重复缩放）。
- **队列**（`src/queue.rs`）：`InputQueue::new(capacity≥4)`，名义容量触发饱和，硬上限 `capacity + 8`；连续 Move 合并保留首次有效 `t_ns`（及首次 `seq`）、取最新点；按下来源/epoch/来源不同不合并；关键事件（按钮、滚轮、Esc、HookLost、TopologyChanged、Overflow）饱和时驱逐最老 Move，否则用余量并在极限计数，绝不静默；饱和立刻置 `overflowed()` 原子标志并插入独立 `Overflow` 样本；`overflow_count()` 累计；时间倒退钳制并标 `non_monotonic` + latched Overflow；`HookSink::on_hook` 只做时间戳/原子状态/分类(try_lock)/`try_push`（不阻塞）；`MonoClock` 单调纳秒。
- **依赖/版本**：核心 0 依赖；`live` feature（默认开启）`windows = "=0.62.2"`（features: `Win32_Foundation`, `Win32_Graphics_Gdi`, `Win32_System_LibraryLoader`, `Win32_System_Threading`, `Win32_UI_HiDpi`, `Win32_UI_WindowsAndMessaging`）；edition 2021；`rust-version = 1.85`；cargo 1.100.1；离线 `--offline --locked`。未使用 `serde_json`（本地缓存缺 `ryu`，A 组同因改用自写 JSON）。

## 4. 可复制命令

在 `D:\aivela\aivela\extensions\p4\input_monitor`（Git Bash）下：

```bash
export CARGO_TARGET_DIR=C:/Users/flari/p4-target/C
export CARGO_BUILD_JOBS=4

# 默认（含 live/windows 探针）全部目标测试：46 项
bash /c/Users/flari/build-env.sh test --offline --locked --all-targets

# 纯核心（无 windows 依赖）：同 46 项
bash /c/Users/flari/build-env.sh test --offline --locked --no-default-features --lib --tests

# 离线回放/夹具/校验/几何自检/只读拓扑
E=/d/aivela/aivela/build/v35/p4/C/r001
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --capabilities
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --fixtures "$E"
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --validate "$E/samples.jsonl"
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --replay-all --out "$E/replay"
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --replay "$E/scenarios/drag_takeover.jsonl"
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --geometry-check
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --topology
bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --live --seconds 1   # 拒绝，退出码 2
bash /c/Users/flari/build-env.sh run --offline --locked --example wiring_example
```

`--live` 需要显式 `--live --allow-live --seconds N`（1..300）才会安装 hook；本轮**未运行**。

## 5. 测试结果（r001）

| 命令 | 级别 | 分母 | 通过 | 失败 | 忽略 | 退出码 | 说明 |
|---|---|---|---|---|---|---|---|
| 01-test-default | L1 | 46 | 46 | 0 | 0 | 0 | `--all-targets`（windows live 编入）；classify 13/event 7/geometry 11/queue 12/scenario 3 |
| 02-test-core | L1 | 46 | 46 | 0 | 0 | 0 | `--no-default-features --lib --tests`，证明纯核心无依赖 |
| 03-probe-capabilities | L1 | 1 | 1 | 0 | 0 | 0 | `hook_installed=false`, `live_feature=true` |
| 04-probe-fixtures | L1 | 1 | 1 | 0 | 0 | 0 | 写 samples 8 行 + invalid 18 行 + 场景 8 个 |
| 05-probe-validate-samples | L1 | 1 | 1 | 0 | 0 | 0 | 8 行合法：ok 4 / blocked 1 / failed 2 / unknown 1；`input.physical` 2、`display.changed` 1 |
| 06-probe-replay-all | L1 | 8 | 8 | 0 | 0 | 0 | own_injected、foreign_and_unknown、hold_and_double_escape、drag_takeover、queue_overflow、hook_lost、mixed_keyboard_mouse、geometry_roundtrip（roundtrips ok 8 / error 5） |
| 07-probe-replay-file | L1 | 1 | 1 | 0 | 0 | 0 | 单场景 `drag_takeover` 7 事件（own 1 / physical 6） |
| 08-probe-geometry-check | L1 | 3414 | 3414 | 0 | 0 | 0 | 100/125/150/200% DPI、负原点、竖屏、跨屏锚点、间隙、过期；max_error_px=0 |
| 09-probe-topology | L2（仅只读拓扑） | 1 | 1 | 0 | 0 | 0 | 单屏 1600×1000 @96 DPI rot 0；无 hook、无输入 |
| 10-probe-live-refused | L1 | 1 | 1 | 0 | 0 | 2（预期拒绝） | 无 `--allow-live` 拒绝且未安装 hook |
| 11-wiring-example | L1 | 1 | 1 | 0 | 0 | 0 | 接线示意离线运行，无 hook |

矩阵覆盖对照：
- 来源分类：`tests/classify.rs`（三证齐全/一次消费/第三方/缺 tag/缺记录/错动作/过期/硬件不消费记录）+ 场景 `own_injected`、`foreign_and_unknown`、`mixed_keyboard_mouse`。
- Esc/拖动/队列：按住 Esc 重复与快速两次（`held_escape...`、`hold_and_double_escape`）、“拖动中接管”顺序回放（`sink_auto_repeat_and_drag_order_replay`、`drag_takeover`）、饱和立即 `overflowed()` + 独立 Overflow + 关键事件保留/有界（`tests/queue.rs`、`queue_overflow`）、HookLost 饱和下仍入队（`hook_lost_is_queued_even_when_saturated`、`hook_lost`）。
- 坐标：`tests/geometry.rs` 10 项 + `zoom_or_scale_change...`（epoch 递增/旧锚点失效）+ `geometry_roundtrip` 场景；边界左/上含、右/下不含；间隙拒绝不夹取。

## 6. 样本与证据（脱敏）

证据目录绝对路径：`D:\aivela\aivela\build\v35\p4\C\r001\`

- `samples.jsonl`：8 行合法 P4.1（4 ok / 4 非 ok；类别 physical / own_injected / foreign_injected / unknown；含 `input.physical`、`input.classified`、`display.changed`），`probe --validate` 通过。
- `invalid.jsonl`：18 条应拒绝样例及原因（schema/producer/缺字段/result/level/source/seq/t_ns/error_ns/主线事件/point_px/vk/window_title/clipboard/私有路径 `C:\Users\...`/`input.physical` 非 ok/非对象），全部实际被 `validate_line` 拒绝（无 `ACCEPTED`）。
- `scenarios/*.jsonl`：8 个回放场景输入；`replay/*.scenario.jsonl`、`replay/*.events.jsonl`、`replay/manifest.json`（`all_ok=true`）。
- `logs/01..11-*.log`：每条命令完整输出与退出码。
- `evidence.json`：基线、环境、包/接口、11 条命令分母与结果、fixtures 摘要、L1–L4 验收状态、已知限制、清理记录。

## 7. 验收三栏

| 阶段 | 状态 | 证据/说明 |
|---|---|---|
| 模块验收（L1） | **通过** | 46/46 单测；8/8 回放场景；3414 几何用例 max_error=0；samples 8 行/ invalid 18 行校验通过；核心与 live 两种构建均通过 |
| 主线联调（L2） | **未运行** | 依赖主线在白名单外补 `UserEvent` 字段并接 `HookSink`/`EventStream`（见 `INTEGRATION.md` 第 6 节）；本组只读未改主线。`probe --topology` 只读原生枚举已通过（单屏 @96 DPI） |
| 发布实测（L3/L4） | **未运行** | `--live` 键鼠探针**需用户授权**（本轮执行 `--live --seconds 1` 被拒退出码 2，零 hook 安装）；主线联调与真实应用（L3）、安装包/真人/物理键鼠与多屏多 DPI（L4）未执行。本机单屏无法实测 100/125/150/200% 跨屏 P95 ≤4 DIP、物理接管到阻断 P95 ≤50 ms、误点 0；不以合成补真人配额。 |

`--live` 实现要点（未运行）：仅 `--allow-live`；`--seconds` 1..300；独立线程 `SetWindowsHookExW(WH_KEYBOARD_LL/WH_MOUSE_LL)`，`CallNextHookEx` 不吞事件、不注入；`PeekMessageW` 泵消息；每秒打印 `monitoring=active` 状态（raw/key/mouse/overflow/hooks_lost）与 P4.1 事件；每 0.5s 只读枚举拓扑，摘要变化时 `display_epoch` 递增并发 `display.changed`；`UnhookGuard` Drop 双 hook 卸载（正常/超时/panic 均卸载），最后打印 `monitoring=stopped ... hooks_removed=true`。本轮未运行，`--allow-live` 未给出。

## 8. 已知限制与风险

1. 仅 L1 证据；真实 hook 线程回调路径（`probe --live`）未上真机验证，实际按键/触控板/注入器兼容性未知；`--live` 探针循环含 `sleep(2ms)`，时延不代表主线消息循环。
2. 单屏仅 96 DPI 本地环境：多屏、负原点、竖屏旋转、125/150/200% 实际缩放、跨屏锚点精度仅由合成拓扑验证；真实 Windows 显示器租约/方向与 `EnumDisplaySettingsW` 旋转读取未实测。
3. 自有注入判定需主线在 `SendInput` 前记录 `OwnDispatch`；未接前注入事件保守落入 `Unknown`/`ForeignInjected`（阻断），不会放松现有保护，但会把主线自有输入当阻断（联调时主线必须先接记录，否则现有 drive 模式自输入会被误冻结）。
4. 现有 `InputArbiter` 的 Move 3 次/250ms 逻辑若直接吃合并后的队列 Move 会少计；主线需保留原始回调计数或在队列前统计（已在 `INTEGRATION.md` 标注）。
5. `OwnDispatchLog::try_match` 用 `try_lock`，与宿主 `record` 竞争极短窗口下会保守落入 `Unknown`；`record` 缓存上限 64 条，满时淘汰最老并计数 `evicted()`（不静默，但需主线监控）。
6. 队列硬上限 `capacity+8`；极端关键事件洪泛超过硬上限时 `dropped_critical` 计数且 Overflow 已 latch（非静默），但该关键事件不会入队；默认容量 512–1024 不易触发。
7. `display.changed` 不改动主线 `local.blocked`/`gateway.blocked`/`resume.checked`；主线需自行把 `Physical`/`ForeignInjected`/`Unknown` 映射到现有阻断路径并保持 Esc/冻结/恢复。
8. 未处理 Windows `WM_DISPLAYCHANGE` 注册（主线负责）；本包只提供 `TopologyStore`/`HookSink::on_topology_changed` 与只读枚举参考实现。
9. `EventMeta.source` 由调用方声明；回放/合成必须设 `Synthetic`/`Replay`，仅真实运行可设 `Physical`（单测验证合成不冒充真人；仍需主线代码审查防止误标）。

## 9. 资源清理与现场

- 未安装任何 hook（`probe --live` 被拒；`SetWindowsHookExW` 仅存在于未执行编译路径）；未发送键鼠；未改系统设置；未碰共享仓。
- 临时探测输出：`C:\Users\flari\p4-target\C\probe-test\`（冒烟用；可删）；构建缓存 `C:\Users\flari\p4-target\C\`（未删除，复用；未动 A/F-check 缓存）；证据目录 `build/v35/p4/C/r001/` 保留。
- 未动 `.venv`/Python 环境；未运行全仓格式化。
- 回滚方式：删除本组新增路径 `extensions/p4/input_monitor/`、`docs/v3/p4/C.md` 即可（未改任何既有文件/共享依赖/主线文件）；`build/v35/p4/C/r001/` 已被 gitignore，可按需保留或删除。

## 10. 主线待办（详见 INTEGRATION.md）

1. `hooks.rs`/`monitor.rs` 补 `injected`、按钮身份、`repeat`、`EscapeUp`、`point_px`、`modifiers`、`display_epoch`、单调 `t_ns/clock_id`、`action_id`；回调调用 `HookSink::on_hook`（`try_push` 非阻塞），保留现有 `Monitor`/`CallNextHookEx`/不吞事件。
2. `win/input.rs::send()` 在 `SendInput` 前 `OwnDispatchLog::record_auto(action_id, now_ns, DispatchKind)`；否则自有注入被保守阻断。
3. 会话决策迁移：`OwnInjected` 忽略，`Physical` 沿用 `input.takeover`，`ForeignInjected`/`Unknown` 保守阻断；`EscapeDown repeat=true` 不参与 `KillSwitch` 第二次计数；`HookLost`/`Overflow` 触发冻结/失败安全；保留主线 Esc、冻结、恢复决策与 `input.takeover`。
4. 拓扑/会话事件：`WM_DISPLAYCHANGE`/`WM_DPICHANGED` → `TopologyStore::install` + `sink.on_topology_changed`；锁屏/注销/远程会话切换 → `own.clear()` + `sink.reset_keys()` + `store.invalidate()` + `sink.on_topology_changed`，旧锚点因 epoch 失效；停止 → `queue.close()` + 确认现有 hook 线程卸载，不遗留监听。
5. 单写者 P4.1 写入：主线生成 `run_id/session_id/turn_id/task_id/attempt_id/revision/capture_epoch`，用 `EventStream` 输出三事件；缺标识写 `null`，不推测绑定。

## 11. Git 核对（仅本组路径）

```
$ git diff --check
(无输出；本组全部为新增未跟踪文件，无空白错误)

$ git status --short -- extensions/p4/input_monitor docs/v3/p4/C.md build/v35/p4/C
?? docs/v3/p4/C.md
?? extensions/p4/input_monitor/
（build/v35/p4/C 被 .gitignore:14 忽略，不显示）
```

未执行 add/commit/stash/checkout/reset/clean/merge/rebase/pull/push/fetch；未还原任何主线差异。