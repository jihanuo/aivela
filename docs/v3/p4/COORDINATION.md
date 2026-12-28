# V3.5 第四阶段 · 六组并行协调表

总负责人：P4 主 Agent（协调者）。只写本文件、`docs/v3/p4/HANDOFF.md` 与
`build/v35/p4/coordinator/<run_id>/`。不碰主线的 `build/v35/p4/main/`。

## 现场（2026-12-28 00:31 只读核对）

| 项 | 值 |
|---|---|
| 产品仓 | `D:\aivela\aivela` · `dev` · HEAD `535da4e`（含主线未提交/未跟踪成果，全部在六组白名单之外） |
| 共享仓 | `D:\aivela\freefall-windows` · `dev` · HEAD `a0d3ecc`（只读） |
| 六组目标目录 | 启动时均不存在，无在制成果冲突；`build/v35/p4/` 下仅有主线 `main/` |
| 磁盘 | C: 约 30 GB 可用，D: 约 12 GB 可用；Rust target 一律放 C:\Users\flari\p4-target\<组> |
| Rust | cargo 1.100.1，须走 `bash /c/Users/flari/build-env.sh ...`；本地缓存有 `windows 0.62.2`、`cpal 0.18.2`，离线可解 |
| Python | `.venv` 3.12.10：pytest 9.2.0、pywin32 312；无 sherpa_onnx / numpy / openpyxl / psutil / playwright |
| 本机应用 | Excel（Office16）、Edge、历史 R1 验收安装目录（含 `resources/opencode.exe`） |

## 实际并发容量

六个子 Agent 同时启动时，仅 A、F 存活；B、C、D、E 以“进行中的请求过多”在启动阶段
失败且未写任何文件。本环境稳定容量为 **同时 2 个子 Agent**（加协调者共 3 路请求）。
按主 Agent 指令的分批规则：A、F 运行，其余按 B → D → C → E 顺序补位，任一完成即补。

## 协调表

状态取值：待派发 / 开发中 / 待复验 / 返修 / 模块通过 / 外部阻塞。

| 组 | 负责人 | 工作树与白名单 | 状态 | 接口版本 | 阻塞 | 下一步 |
|---|---|---|---|---|---|---|
| A · audio_frontend | 子 Agent A | `extensions/p4/audio_frontend/`、`docs/v3/p4/A.md`、`build/v35/p4/A/r002/` | **模块通过（L1）** | P4.1；Rust `Frontend::open/start/render/capture/sink/stop` | 真人录音未授权（`--live` 无 `--allow-live` 以退出码 2 拒绝）；`wasapi` 后端仅离线编译未上硬件；AEC3 无离线可用绑定 → 交付 `ReplaySubtractor` + `Unsupported`；L2/L3/L4 未运行 | 已完成；主线接 `open_audio(session)` 后联调 |
| B · local_asr | 子 Agent B | `src/aivela/p4_asr/`、`tests/p4_asr/`、`docs/v3/p4/B.md`、`build/v35/p4/B/r001/` | **模块通过（L1）** | P4.1；`engine.open` 同步 + 异步流方法 | 本机无 sherpa_onnx 与权重 → 真实引擎 unavailable（已如实报告）；L2/L3/L4 未运行 | 已完成（E-COMPAT-001 已修并复查）；需主线联调与授权后重测 |
| C · input_monitor | 子 Agent C | `extensions/p4/input_monitor/`、`docs/v3/p4/C.md`、`build/v35/p4/C/r001/` | **模块通过（L1）** | P4.1；`classify` / `to_local_dip` / `to_desktop_px` / 有界队列 / P4.1 事件 | 全局 hook 未授权（`--live` 无 `--allow-live` exit 2）；仅单屏 96 DPI 只读枚举，多屏/多 DPI 未实测；主线需先补 `UserEvent` 字段并接 `HookSink`/`EventStream`；L2/L3/L4 未运行 | 已完成；按 INTEGRATION.md 接线 |
| D · app_oracles | 子 Agent D | `scripts/acceptance/p4_apps/`、`tests/p4_apps/`、`docs/v3/p4/D.md`、`build/v35/p4/D/r001/` | **模块通过（L1）+ L2 校验器自检通过** | P4.1；CLI `prepare/observe/verify/cleanup/tester-apply`、`oracle.json` | 可见窗口/真人操作/PPT 原生 COM 未运行；主线未接应用路径与动作票据 | 已完成；按 WIRING.md 接线 |
| E · metrics | 子 Agent E | `scripts/acceptance/p4_metrics/`、`tests/p4_metrics/`、`docs/v3/p4/E.md`、`build/v35/p4/E/r001–r015` | **模块通过（L1；L2 monitor 自检部分通过）** | P4.1；CLI `validate/summarize/monitor` | 两小时长稳需预约未运行；主线无全量 P4.1 时序埋点（已列埋点需求）；D 样例未到；B 严格校验因 `revision:null` 被拒（E-COMPAT-001，已要求 B 修复） | 待 B 修复后复跑 B 样例 validate；D 样例后补验 |
| F · release_lab | 子 Agent F | `packaging/p4_lab/`、`tests/p4_lab/`、`docs/v3/p4/F.md`、`build/v35/p4/F/r001–r013` | **模块通过（L1）；历史 R1 包诊断 L2 通过** | P4.1；CLI `inventory/verify-stage/probe/plan-install/matrix-plan/validate-events` | 安装/防火墙/注册表未授权（仅 dry-run，24 格矩阵未执行）；候选 stage 未冻结（verify 报 5 项拒因：VCRUNTIME140 位置 ×2、3 个 UI 页非本轮）；L3/L4 未运行 | 已完成；主线冻结清单后重验候选包 |

实际并发：首轮 6 路同时启动仅 A、F 存活（其余 4 路被限流，未写文件）；00:33 补派 B 成功写入后被供应商余额中断；10:12 起续作 B、F 两路。并发上限按约 2 个子 Agent 管理。

## 设备预约

本轮未发生任何排他实测。以下为需用户授权后才可排期的项目，已禁止子 Agent 自行执行：
麦克风与外放（A `--live`）、键鼠探针（C `--live`）、可见真实应用窗口与真人操作（D 首帧/E03）、
两小时长稳（E21）、安装/升级/卸载/防火墙规则（F）。

无需预约但须登记的后台检查（不可见、不抢焦点、仅私有临时资源与 127.0.0.1）：D 的隐藏 Excel
COM 自检与无头 Edge；F 对历史 R1 安装目录的只读盘点与真实 `opencode.exe` 启停。

## 检查点记录

- **c001 · 2026-12-28 00:31**：完成只读现场检查与环境探测；首次派发六组，A、F 运行，
  B、C、D、E 限流失败且未留文件；建立协调表与 `build/v35/p4/coordinator/c001/`。
- **c002 · 2026-12-28 10:12**：发现 A、B、F 在 00:36–01:25 之间因供应商余额先后中断，
  C、D、E 未开始。协调者实测半成品：B `tests/p4_asr` 128 passed；F `tests/p4_lab`
  12 failed / 89 passed（均在 `test_plan_install.py`）；A `cargo test` 35+1+17 passed，
  `tests/replay.rs` 5 failed（`debug_tmp.rs` 临时文件、`examples/` 空、无文档与 build 证据）。
  续作 B、F（保留原上下文）；A、C、D、E 按槽位补位。核对主线接口：`Capture.begin_turn`
  同步调用 `asr.open`；`preview_local` 外层 0.6 s、`transcribe_local` 外层 12 s；
  `ClauseGate` 对 `confirmed_segment()` 做 `isinstance(part, Segment)`（`aivela.integration.clause_gate.Segment`）；
  `BoundLive.clean` 要求等长且 ≤48000 字节；本机无 sherpa_onnx 与 zipformer 权重。
- **c003 · 2026-12-28 10:2x**：B 交付并独立复验通过（模块通过，L1）：
  `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_asr` → 128 passed（协调者复跑）；
  `tests/test_v3_audio_streaming.py` → 8 passed；`tests/test_v3_sherpa_asr.py` → 4 skipped（缺依赖）。
  协调者独立探针 `build/v35/p4/coordinator/c002/verify_b.py`（未用 B 测试助手）：无引擎 warmup 抛
  `AsrUnavailable(missing=('sherpa_onnx',))`；重复前缀 5 次预览仅 1 次解码、喂入 33600 字节一次；
  final 保留“不是华东，是华南”、`final_count=1`；push 1→3 跳号 `frame_gap` → 流 broken、final 被拒 `broken`；
  cancel 后输出 0、cancel/close 幂等。日志 `build/v35/p4/coordinator/c002/verify_b.log`（exit 0）。
  续作 A（补位）与 F 并行；D、C、E 继续排队。
- **c004 · 2026-12-28 10:3x**：A 交付并独立复验通过（模块通过，L1）：
  协调者复跑 `cargo test --offline --locked --all-targets` → 35+17+9=61 passed；
  `--features wasapi` → 61 passed；`probe --capabilities` → 退出 0、`device_touched=false`；
  `probe --replay-all` → 10/10（normal_48k 85 帧/81600 字节、normal_44k_unequal、wrap_gap_late
  first_seq=4294967292 跨 u32 回绕、double_talk、late_onset、5 类撤权 clock_gap/device_changed/
  reference_lost/overflow/denied 均在 seq 19 后停写、各自原因正确）；`probe --live --seconds 1`
  无 `--allow-live` → 退出码 2 拒绝且不触设备。A 的 `shared/` raw 字节数与帧侧车连续/回绕/缺口与
  manifest 一致（`build/v35/p4/coordinator/c003/`）。
  **A↔B 交叉验证**：用 B `benchmark --replay` 读 A 的 `shared/out.pcm` + 由 A `frames.jsonl`
  生成的 `seq,t_ns` 侧车（`build/v35/p4/coordinator/c003/ab_joint_*`）：normal_48k 识别为
  85 帧/40800 样点/0 异常；wrap_gap_late 识别出 `wraparounds=1, missing_frames=2,
  broken_frames=1, late_frames=1`（与 A 扣留帧 10/11、1 帧迟到一致）；revoke_reference_break
  20 帧/9600 样点/0 异常。无引擎故 `replay=null`、退出码 3（unavailable，如实）。
  补派 D（app_oracles）；F 仍在续作。
- **c005 · 2026-12-28 10:4x**：F 交付并独立复验通过：
  协调者复跑 `tests/p4_lab` → 100 passed（135.36 s）；`tests/test_windows_msi_installer.py` → 15 passed；
  F 报告真实 `tests/aivela/test_opencode_server.py::test_the_real_binary_starts_healthily_and_stops`
  → 1 passed（OpenCode 1.19.6，r009）、`cargo check` → 0 错误（r010）。
  协调者合成 stage 复验（`build/v35/p4/coordinator/c004`、`c005`）：无清单 → candidate_only exit 2；
  伪改 `frozen=true/frozen_by=mainline` 的候选清单 → `MANIFEST_REFUSED` exit 2；合法冻结清单下改动
  一个文件 → `HASH_MISMATCH` exit 1；`plan-install` → `executed=false`、target 0 文件、exit 2
  `STAGE_UNVERIFIED`，连续 3 次 `writes_outside_out=[]`（首轮 `target parent tree changed` 为
  NTFS 刚写文件的元数据延迟刷新瞬态，非缺陷；out 置于 target 父目录内时会自检到自身输出）。
  F 的 `samples.jsonl` 7 行 18 字段齐全。补派 C（input_monitor）；D、C 并行，E 排队。
- **c006 · 2026-12-28 11:0x**：C 交付并独立复验通过（模块通过，L1）：
  协调者复跑 `cargo test --offline --locked --all-targets` → 13+7+11+12+3=46 passed；
  `probe --capabilities` → `hook_installed=false`；`probe --replay-all`（`build/v35/p4/coordinator/c006`）
  → 8 场景 `all_ok=true`（own_injected=2、foreign_and_unknown 3 blocked/1 unknown、hold_and_double_escape、
  drag_takeover、queue_overflow、hook_lost、mixed_keyboard_mouse、geometry_roundtrip）；
  `probe --geometry-check` → 3414 用例 `max_error_px=0`；`probe --live --seconds 1` 无 `--allow-live`
  → 退出码 2（“no hooks were installed”）。`samples.jsonl` 8 条 18 字段齐全，
  `input.physical` 仅含 `category/kind/button/sample_id` 等匿名字段（无坐标）；`invalid.jsonl` 18 条。
  补派 E（metrics）；D 与 E 并行。
- **c007 · 2026-12-28 11:2x**：E 交付并独立复验通过（模块通过，L1）：
  协调者复跑 `tests/p4_metrics` → 67 passed（16.01 s）；`run.py validate` 本组 samples → exit 0、
  invalid 19 条 → exit 3；`summarize` 同一 golden_chain 两次输出五个文件逐字节一致；
  `metrics_flat` 12 项指标齐、无红线。金样确认：100 项 5 次超时 → `p95=50.0` 有限、`max/p99="inf"`、
  仍 pass；6 次超时 → `p95="inf"`、`pass=false`、退出 1。
  跨组 validate：A `r002` exit 0、C `r001` exit 0、F `r011` exit 0；
  **B `r001` exit 3**（E-COMPAT-001：6 行 `revision:null`，契约必填 `revision(int)`）→ 已让 B 原
  Agent 在自己白名单内改为输出整数 0 并重跑；E-COMPAT-002（C `action_id:42` 为整数）E 已兼容
  接受非负整数或安全字符串，无需改 C。B 修复中；D 仍在运行。
- **c009 · 2026-12-28 12:3x**：D 交付并独立复验通过（模块通过 L1 + L2 校验器自检）：
  协调者复跑 `tests/p4_apps` → **54 passed**（180.30 s）；`build/v35/p4/D/r001/oracle.json`
  43/43、`status=pass`、`evidence_level=L2`；`events.jsonl` 8 条（`external.effect`/`verify.end`，
  18 字段齐全）；E 严格 `validate --events D/r001/samples.jsonl` → exit 0（`lines_valid=6`）。
  F 清理了 `packaging/p4_lab/__pycache__`。现场复核：六组源码目录无 `__pycache__`/`.pyc`；
  `C:\Users\flari\p4-tmp\D` 为空；无 EXCEL/WINWORD/POWERPNT/opencode/Aivela 残留进程；
  已跟踪修改文件数 71（与基线一致，均主线）；白名单 `git diff --check` 退出 0。
  已生成 `docs/v3/p4/HANDOFF.md`。**六组全部模块通过（L1；D 另有 L2 自检、F 另有历史 R1 包 L2 诊断）；
  主线联调与发布实测（L3/L4）未运行。**任务组交付完成，等待主线合入与授权实测。
- **c008 · 2026-12-28 11:4x**：E-COMPAT-001 关闭。B 原 Agent 修复：未绑定 `revision` 时输出整数 `0`，
  显式 `bind(revision=N)` 输出 N（负数/非 int 拒绝），同步更新单测与 README/B.md 并重建 `r001`。
  协调者复跑：`tests/p4_asr` → **129 passed**；`samples.jsonl` 6 行 `revision=[0,0,0,0,0,0]` 全为 int；
  E 严格 `validate --events B/r001/samples.jsonl` → **exit 0、errors 0、lines_valid 6**
  （`compat_null_revision=false`）。A/C/B/F 四组样例在 E 严格模式全部 0 错误。D 仍在运行（11:41 仍在写
  `scripts/acceptance/p4_apps/`、`tests/p4_apps/`），交付后复验并补 E validate。
