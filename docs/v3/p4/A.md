# V3.5 第四阶段 A 组交付报告：Windows 音频前端与回声消除（audio_frontend）

本轮交付独立 Rust 包 `extensions/p4/audio_frontend/`（自带空 `[workspace]` 与 `Cargo.lock`）、
诊断程序 `examples/probe.rs`、接线说明 `integration.md` 与 `wire_example.py`。**所有验收证据为
L1（合成/回放、虚拟时钟）；真实麦克风/扬声器与真人录音未授权，未运行 `--live`。** 未改主线文件、
共享依赖、锁文件或另一仓。

## 1. 基线与白名单

| 项 | 值 |
|---|---|
| 产品仓 | `D:\aivela\aivela` · 分支 `dev` · HEAD `535da4eff417b239172b31f3a68494fb5857804b` |
| 共享仓（只读） | `D:\aivela\freefall-windows` · 分支 `dev` · HEAD `a0d3ecc66e9a525ed89c8baeda38365a531bc8a3` |
| 本组新增 | `extensions/p4/audio_frontend/`、`docs/v3/p4/A.md`、`build/v35/p4/A/r001/`、`build/v35/p4/A/r002/`（`build/` 已 gitignore） |
| 启动时现场 | `extensions/p4/`、`docs/v3/p4/` 无本组在制文件；`docs/v3/p4/` 仅有协调表 `COORDINATION.md` 与他组文档（未触碰） |
| 工具链 | cargo 1.100.1，经 `bash /c/Users/flari/build-env.sh <cargo 参数>`（MSVC 14.44 + Windows SDK 10.0.26100）；`CARGO_TARGET_DIR=C:/Users/flari/p4-target/A`、`CARGO_BUILD_JOBS=4` |
| 离线依赖 | 默认 feature 无任何第三方依赖；`wasapi` feature 用 `cpal =0.18.2`、`windows =0.62.2`、`windows-core =0.62.2`（均命中本地缓存，`Cargo.lock` 锁定 84 个包，`--offline --locked` 通过） |

## 2. 接口版本与 Rust API

P4.1（`schema="p4.1"`, `producer="A"`）。本组只写 `capture.changed`、`capture.revoked`、
`timebase.sample`；`audio.onset`、`speech.end`、`frame.ready`、`frame.sent`、`model.event`、
`cursor.presented` 归主线。

```rust
// src/lib.rs（核心，无依赖）
pub fn capabilities() -> Capabilities;
pub struct Config { device_in_rate, device_out_rate, proc_rate, input_epoch, output_epoch,
                    aec: AecChoice, clock_limits, reference_gap_policy, warmup_ms,
                    max_reference_lag_ms, max_pending_blocks, first_seq,
                    timebase_every_blocks, reference_slack_ms }
pub enum AecChoice { ReplaySubtractor { max_delay_ms, taps, step, initial_delay_ms }, Unsupported }
pub enum Fault { Denied(String), DeviceChanged(String), ReferenceLost(String), ClockGap(String),
                 Overflow { dropped: u64 }, Unsupported(String), Invalid(String), NotStarted, Stopped }
pub struct StreamKey;            // 无公开构造器；绑定 nonce + input/output epoch + capture_epoch；Display=前缀
pub struct Frame { key: StreamKey, seq: u32, first_sample: u64, t_ns: u64, pcm: [i16; 480] }
pub struct Revoke { key: StreamKey, reason: Fault, last_seq: Option<u32> }
pub enum Out { Frame(Frame), Revoke(Revoke) }
pub trait Sink: Send { fn frame(&mut self, f: Frame) -> Result<(), Fault>; fn revoke(&mut self, r: Revoke); }
pub trait SessionGuard: Send { fn session_id(&self) -> &str; fn authorized(&self) -> bool; }

impl Frontend {
    pub fn open(config: Config, sink: Box<dyn Sink>) -> Result<Frontend, Fault>;
    pub fn open_with_clock(config, sink, clock: Box<dyn Clock>) -> Result<Frontend, Fault>;
    pub fn start(&mut self, session_nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault>;
    pub fn render(&mut self, block: RenderBlock) -> Result<(), Fault>;
    pub fn capture(&mut self, block: InputBlock) -> Result<(), Fault>;
    pub fn pump(&mut self) -> Result<(), Fault>;
    pub fn revoke(&mut self, reason: Fault);
    pub fn stop(&mut self) -> Result<(), Fault>;        // 幂等
    pub fn rebind(&mut self, input_epoch, output_epoch, in_rate, out_rate) -> Result<(), Fault>;
    pub fn identity(&self) -> Option<StreamKey>;
    pub fn authorized(&self, key: StreamKey) -> bool;
    pub fn capture_epoch(&self) -> Option<u64>;
    pub fn revoke_handle(&self) -> RevokeHandle;        // 跨线程撤权
    pub fn set_event_log(&mut self, log: event::EventLog);
    pub fn stats(&self) -> Stats;
    pub fn last_aec_report(&self) -> Option<AecReport>;
}
pub fn missing_between(prev: u32, next: u32) -> Option<u32>;
pub fn sample_range(frame: &Frame) -> (u64, u64);

// src/device/win.rs（feature = "wasapi"，已离线编译通过，未对真实设备运行）
pub struct Backend;
impl Backend {
    pub fn open(config, sink: Box<dyn Sink>, guard: Box<dyn SessionGuard>, gap: GapPolicy) -> Result<Backend, Fault>;
    pub fn start(&self, nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault>;
    pub fn revoke(&self, reason: Fault);
    pub fn rebind(&self, input_epoch, output_epoch) -> Result<(), Fault>;
    pub fn stop(&mut self) -> Result<(), Fault>;        // 幂等，等待线程退出
    pub fn stats(&self) -> BackendStats;
    pub fn status(&self) -> BackendStatus;
}
pub fn enumerate() -> Vec<DeviceSummary>;               // 仅枚举；标签为加盐哈希，不输出原始设备 ID
pub fn backend_capabilities() -> BackendCapabilities;
pub fn desktop_locked() -> bool;
```

模块：`clock.rs`（设备采样位置↔单调时钟、漂移/偏差/中断、`VirtualClock`）、`queue.rs`（有界无锁
SPSC 队列，固定容量、高水位与丢弃计数）、`resample.rs`（24 抽头 Blackman-sinc 多相重采样，
跨包相位连续，48/44.1/16 kHz 精确有理比）、`reference.rs`（参考环，区分已知静音与参考丢失）、
`aec.rs`（`ReplaySubtractor` 与 `Unsupported`）、`event.rs`（P4.1 事件日志与校验）、`json.rs`
（无依赖 JSON 读写）、`replay.rs`（合成房间与回放引擎）、`device.rs` / `device/win.rs`。

处理链：10 ms 分块 → 先 `render` 后 `capture` → 设备率重采样到处理器率（48 k/44.1 k）→ 参考环按
单调时间取窗 → AEC → 重采样到 24 kHz（跨包相位连续）→ 每两帧拼 20 ms/480 样点/960 字节
PCM16LE 单声道。帧 `seq` 按 `u32` 回绕、`first_sample` 每帧 +480、`t_ns` 为该帧首样点单调时间。
撤权路径：队列溢出、回调中撤权、锁屏/会话失效、端点代次变化、渲染位置缺口、参考窗口不完整、
参考滞后超时、设备时钟漂移/偏差、sink 拒绝、`Unsupported`、正常 `stop()`；撤权清空队列与回声
状态、`last_seq` 指出最后交付帧、旧 `StreamKey` 永久失效；恢复必须 `rebind` + 新 nonce + 严格
更大的 `capture_epoch` 并重新经过 warm-up（默认 300 ms，即参考窗口 290 ms + 10 ms）。

## 3. 可复制命令

在 `D:\aivela\aivela\extensions\p4\audio_frontend` 下：

```bash
# 默认 feature（无第三方依赖）全部测试
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh test --offline --locked --all-targets
# 含 Windows 后端
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh test --offline --locked --all-targets --features wasapi
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh check --offline --locked --features wasapi
# 探针：仅列能力（不碰设备）
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --capabilities
# 离线回放（内置场景或 JSON 文件）
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --replay double-talk
# 标准回放套件 + 证据产物 + shared/ 给 B 组
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- \
  --replay-all --out D:/aivela/aivela/build/v35/p4/A/r002/replay --shared D:/aivela/aivela/build/v35/p4/A/r002/shared
# 样例与非法样例、事件流校验
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --fixtures D:/aivela/aivela/build/v35/p4/A/r002
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A CARGO_BUILD_JOBS=4 \
  bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --validate D:/aivela/aivela/build/v35/p4/A/r002/samples.jsonl
# --live：需显式 --allow-live 且限时 1..600 s；本轮未运行（无录音授权）
```

## 4. 命令、退出码与通过/失败/忽略（最终证据 run r002）

| 命令（日志在 `build/v35/p4/A/r002/logs/`） | 退出码 | 分母 | 通过 | 失败 | 忽略 |
|---|---|---|---|---|---|
| `01-test-default` `cargo test --offline --locked --all-targets` | 0 | 61 | 61（lib 35 + frontend 17 + replay 9；probe 单测 0） | 0 | 0 |
| `02-test-wasapi` 同上 `--features wasapi` | 0 | 61 | 61 | 0 | 0 |
| `03-check-wasapi` `cargo check --offline --locked --features wasapi` | 0 | — | 编译通过 | 0 | 0 |
| `04-probe-capabilities` `--capabilities` | 0 | 1 | 1（`device_touched=false`） | 0 | 0 |
| `05-probe-capabilities-wasapi` `--features wasapi --capabilities` | 0 | 1 | 1（仅静态能力，不开设备） | 0 | 0 |
| `06-probe-replay-default` `--replay default` | 0 | 1 | 1 | 0 | 0 |
| `07-probe-replay-all` `--replay-all` | 0 | 10 | 10（`replay-suite.json`: 10/10） | 0 | 0 |
| `08-probe-fixtures` `--fixtures` | 0 | 7 | 7（2 ok + 5 非 ok：1 blocked/4 failed） | 0 | 0 |
| `09-probe-validate` `--validate samples.jsonl` | 0 | 7 | 7（0 violations） | 0 | 0 |
| `10-probe-live-refused` `--live`（无 `--allow-live`） | 2 | 1 | 0（预期拒绝，未触设备） | 1（预期） | 0 |
| `11-probe-replay-file` `--replay scenario_unequal_44k.json` | 0 | 1 | 1 | 0 | 0 |
| `12-probe-replay-double-talk` `--replay double-talk` | 0 | 1 | 1 | 0 | 0 |

测试覆盖（61 项）：44.1/48/16 kHz 组合、不等长缓冲（3–17 ms / 2–11 ms）与等长缓冲输出逐样点
一致、u32 序号回绕（`missing_between`）、长流 600 s 样点连续与无持续积压、960 字节定长帧、
缺失帧可定位、队列有界（容量/高水位/丢弃）、参考断裂撤权、设备切换撤权与 rebind 重新验证、
溢出撤权、回调中撤权、二次/三次 stop 幂等、重开后无残留音频、旧 epoch 不再产生可信帧、
`Unsupported` 拒绝启动且不透传、纯播报在 −45 dBFS 门限下 0 帧越界（L1 合成房间，80 ms 回声）、
双讲近端保持（精确回声路径下逐样点等于重采样后的近端）、时钟漂移检测（1 % 漂移在 2 s 观测窗口
后撤权）、渲染缺口策略（默认 Revoke / FillSilence）、P4.1 事件与私有字段拒绝。

回放套件（r002，L1 合成房间，48 kHz 单声道 2 s 场景）：

| 场景 | 结果 | 帧数 | 备注 |
|---|---|---|---|
| normal_48k | ok | 85（warm-up 15） | 远端单讲 ERLE 151 dB，近端偏差 −0.1 dB，附加时延 0 ms |
| normal_44k_unequal | ok | 84 | 44.1 kHz、不等长缓冲；附加时延最大 21 ms（受最大 17 ms 采集缓冲限制） |
| wrap_gap_late | ok | 45（交付 43，扣留帧 10/11；`first_seq=2^32−4` 回绕；1 帧迟到 7 ms） | 见 `shared/wrap_gap_late/` |
| double_talk | ok | 85 | 双讲 49 帧，近端电平偏差 −0.2 dB，延迟估计未漂移 |
| late_onset | ok | 85 | 远端 600 ms 后起声，瞬态泄漏 0 帧（warm-up 覆盖） |
| revoke_clock_gap / device_change / reference_break / overflow / in_callback | ok | 各 20 | 各产生 1 次撤权：`clock_gap` / `device_changed` / `reference_lost` / `overflow`（dropped=6）/ `denied` |

`shared/`（供 B 组交叉验证；24 kHz 单声道 PCM16LE raw + 帧索引 JSONL + manifest）：
`build/v35/p4/A/r002/shared/normal_48k/`（85 帧，81 600 字节）、`shared/wrap_gap_late/`（扣留 2 帧后
43 帧、41 280 字节、seq 跨 `u32::MAX→0`、1 帧迟到）、`shared/revoke_reference_break/`（撤权前 20 帧、
19 200 字节，manifest 记录 `revokes:[{reason:"reference_lost",last_seq:19,result:"failed"}]`）。
`frames.jsonl` 每行：`seq, first_sample, t_ns, emitted_at_ns, arrive_at_ns, bytes, result, stream`；
`manifest.json` 含 `fnv1a64`（交付 PCM 的 FNV-1a 64）、扣留帧索引、`seq_wraps`。

## 5. 失败复现与已修复缺陷

本轮开发中真实修复（如需回归，可按对应测试名运行 `cargo test --offline --locked <name>`）：

1. `tests/replay.rs::scenarios_run_at_44100_and_48000_with_960_byte_frames`：当扬声器设备率 ≠ 处理器率
   时，重采样器的前瞻使参考环已知区间比采集块结束晚约 0.26 ms，采集块须等下一个渲染缓冲，
   附加时延固定多一个 10 ms 缓冲；已在测试中按此如实设限（同率时 ≤1 ms）。
2. `tests/replay.rs::unequal_buffers_yield_the_same_frames_as_uniform_ones`：不等长缓冲下渲染领先
   采集最多一个缓冲，参考环容量不足导致误判参考丢失（`Partial{missing:48}`）；已加
   `Config::reference_slack_ms`（默认 120 ms）并保持窗口完整性检查不变。
3. `tests/replay.rs::double_talk_scenario_preserves_the_near_end`：双讲期间低相关触发重搜，延迟估计
   被拉走；已改为仅在强峰（`CHANGE_PEAK_RHO=0.55`）且优于当前 1.2 倍时才允许改动延迟。
4. `tests/replay.rs::replay_events_are_valid_p41_lines`：`timebase.sample` 的扩展字段重复使用 `seq`
   键被校验器拒绝；改为 `next_seq`，并修正 `stats.proc_blocks` 未累加。
5. `tests/replay.rs::shared_artifacts_for_group_b_are_consistent`：迟到判定把帧自身 20 ms 窗口
   计入；改为比较 `arrive_at_ns − emitted_at_ns`。
6. 单元测试阶段：时钟漂移估计首个样本时间基准错误、重采样器 reset 未对齐首样点、JSON 拒绝
   `0.5`（前导零检查误伤小数）、事件被拒时仍消耗 seq —— 均已修复并有对应测试。

复现全部命令见第 3 节；`--replay-all` 退出码非 0 表示任一场景出现非 `stopped` 撤权或缺失。

## 6. 证据目录（脱敏）

* `D:\aivela\aivela\build\v35\p4\A\r002\`（最终证据；`level="L1"`）
  * `evidence.json`（命令、退出码、分母、通过/失败/忽略、套件汇总、shared 清单、未运行项、限制、清理）
  * `logs/01…12-*.log`（每条命令完整输出与 `exit=`）
  * `replay/replay-suite.json`、`replay/<case>/{report.json,events.jsonl}`
  * `shared/{normal_48k,wrap_gap_late,revoke_reference_break}/{out.pcm,frames.jsonl,manifest.json}`
  * `samples.jsonl`（7 行：2 ok + 1 blocked + 4 failed；P4.1 18 字段齐全，单 run_id 单流）
  * `invalid.jsonl`（13 行：缺字段、非法枚举、负 `error_ns`/`capture_epoch`、`seq=0`、非法 event 名、
    含 `pcm`、`device_id`、私有路径 `note`；每行附 `reason`，全部被 `validate_line` 拒绝）
  * `scenario_unequal_44k.json`（回放参数样例）
* `D:\aivela\aivela\build\v35\p4\A\r001\`：同一实现较早一次运行（修复前 5 项 replay 失败与
  修复后中间态），保留不覆盖，供对照。

事件/日志均不含音频、转写、令牌、真实用户名、绝对私有路径、原始设备 ID；`event::validate_line`
对 `pcm`/`token`/`device_id`/`path`/`username` 等键和 `\Users\`、`{0.0.0.`、`wasapi:`、`C:\\` 等值
片段强制拒绝（`invalid.jsonl` 有对应负例）。

## 7. AEC 评估（WebRTC AEC3）

结论：**本轮没有可用且已核验的 AEC3 绑定；交付可测的回放后端 `ReplaySubtractor` 与明确
`Unsupported`（`start()` 直接拒绝，绝不透传）。** 未下载或执行任何 AEC 二进制、未联网拉取 crate。

| 项 | 评估（2026-12-28，只读检索） |
|---|---|
| 上游 | WebRTC Audio Processing（AEC3），BSD-3-Clause（Google）；C++ 实现，随 Chromium/WebRTC 分发 |
| Rust 绑定候选 1 | `webrtc-audio-processing` 2.1.0（crates.io；描述“A wrapper for WebRTC's AudioProcessing module”；crates.io `license` 字段为 `non-standard`，需逐版本核对 wrapper 与上游许可证；仓库 github.com/tonarino/webrtc-audio-processing）。构建链依赖 `webrtc-audio-processing-sys`，用 meson/ninja 编译上游 C++（需 C++ 工具链、clang/LLVM 或 MSVC 与源码树），且不在本机 107 个缓存 crate 中，离线不可解 |
| Rust 绑定候选 2 | `sonora` 0.3.0（crates.io，BSD-3-Clause，纯 Rust 移植的 WebRTC APM，含 AEC/NS/AGC；github.com/dignifiedquire/sonora）。同样不在本地缓存，未验证其 AEC3 对齐度、稳定性与性能 |
| 可构建版本 / 哈希 | 本轮未取得任何包或二进制，**无哈希可报**。后续接入要求：固定 crate 版本（`=x.y.z`）与 `Cargo.lock` checksum，或固定上游 git commit 与子模块；由源码构建；禁止使用来源不明的预编译 DLL；在 `docs/v3/p4/A.md` 记录 `.crate`/二进制 SHA-256 与构建命令 |
| 运行库 | 若走 `webrtc-audio-processing-sys`：需 MSVC C++ 运行库（ucrt/vcruntime，或 `/MT` 静态链接）与源码构建产物；纯 Rust `sonora` 仅需 Rust 标准库。本机有 MSVC 14.44 + Windows SDK 10.0.26100，但无 LLVM/meson 验证记录 |
| CPU | 上游 AEC3 在 x86_64 上使用 SSE2/AVX2 路径；48 kHz 单声道下估计占用单核个位数百分比（**未实测**，属估计）。本包 `ReplaySubtractor` 在 48 kHz 单声道 10 ms 块下实测计算开销可忽略（61 项测试总耗时约 3 s，含 600 s 虚拟长流） |
| 附加延时 | AEC3 以 10 ms 帧处理，延迟已知时算法本身不增加成帧以外的固定延时；但回声延迟估计与滤波器收敛需要数百 ms 至数秒的瞬态（与远端信号活跃度相关）。本包流水线固定附加延时：warm-up 300 ms（首帧可信前）+ 帧长 20 ms；渲染率 ≠ 处理器率时另加一个 10 ms 缓冲；不等长缓冲下可达一个最大缓冲（实测 21 ms 上限）。`ReplaySubtractor` 收敛约 50–100 ms（L1 合成房间） |
| 本轮策略 | 默认 `AecChoice::ReplaySubtractor`（仅 L1 合成/回放与内部验证可用）；需要真实设备而尚未绑定 AEC3 时使用 `AecChoice::Unsupported`，`start()` 返回 `Fault::Unsupported`，不输出任何帧；**不将回放后端或透传标成“已消回声”** |

## 8. 验收三栏（按最弱环节计级）

| 栏目 | 状态 | 说明 |
|---|---|---|
| 模块验收（L1） | **通过** | 61 项测试（默认与 `wasapi` feature 均 61/61）、10/10 回放场景、`--capabilities`、样例/非法样例校验；虚拟时钟与合成房间 |
| 主线联调（L2） | **未运行** | 主线尚未接 `open_audio(session)`；`wasapi` 后端仅离线编译通过（`cargo check --features wasapi` 与含 feature 的 61 项测试），未对真实端点开流。已交付 `integration.md` 与 `wire_example.py` 供主线评审合入 |
| 发布实测（L3） | **未运行** | 需生产 ASR/模型、原生宿主与真实应用，非 A 组范围 |
| 发布实测（L4） | **未运行（需授权）** | 需真人录音授权、真实麦克风/扬声器（耳机与外放各测）、安装包；本轮**禁止运行 `--live`**，`--live` 无 `--allow-live` 时以退出码 2 拒绝（已记录日志 10）。纯播报“继续”“删除”零写入、双讲打断、拔麦/切耳机/调输出、锁屏、双讲 ERLE 与近端保留的真机数据均未取得 |

## 9. 已知限制与风险

* `ReplaySubtractor` 是线性回声路径的参考减法器（延迟搜索 + NLMS，无非线性处理、无噪声抑制、
  无双讲检测的统计级门控），**不是生产 AEC**；对非线性失真、强混响、非线性削波无效。真机需
  AEC3 或等价后端后再做 L4。
* `wasapi` 后端仅类型检查与编译通过：loopback 时间戳映射、`IMMNotificationClient` 回调、
  `OpenInputDesktop` 锁屏检测、cpal 流回调行为均**未在硬件上验证**。
* WASAPI loopback 在渲染设备静音/无流时不产生数据；此时须用 `GapPolicy::FillSilence` 将其视为
  已知静音（`Backend::open` 的 `gap` 参数），默认策略 `Revoke` 会在静音缺口处撤权。这是安全默认，
  但接入主线时需明确选择。
* 设备回调中 `BoundedQueue::push(RawBlock)` 会分配一个小 `Vec`（每缓冲一次），实时性可接受但
  非严格零分配；后续可换预分配块池。
* 不等长缓冲与渲染率 ≠ 处理器率会带来最多一个设备缓冲的附加时延（实测 21 ms 上限），已在
  报告与测试中如实标注，不冒充低时延。
* 事件时钟：真实时钟下 `error_ns` 取输入/输出时钟偏差估计的较大值（20 ms 以内），虚拟时钟下为
  `null`；跨设备漂移仅以 2 s 窗口、2000 ppm 阈值判定，长时间真实会话的漂移补偿未实测。

## 10. 回滚方式

* 本组只新增文件，不改主线任何文件或依赖清单：回滚即删除
  `extensions/p4/audio_frontend/`、`docs/v3/p4/A.md`、`build/v35/p4/A/`（后者被 gitignore）。
* 若主线已按 `integration.md` 接入：移除宿主中的 `AudioBridge`/`HostAudioBridge` 与
  `LiveServices(open_audio=...)` 传参，恢复原 `Mic`/`Player` 路径即可；无共享依赖变更需回退。
* `wasapi` feature 默认关闭；不启用时包无第三方依赖，可独立编译。

## 11. 主线待办（接点与字段）

1. 在宿主实现 `open_audio(session)`，返回 `integration.md` 第 2–3 节的进程内适配器；传入随机
   `session_nonce`（≥16 字节）与单调递增 `capture_epoch`，实现 `identity()`、`authorized(session)`、
   `clean(pcm)`、`on_revoke(callback)`、`async close()`。
2. 将 `Player` 实际渲染帧（或启用 `--features wasapi` 的 loopback `Backend`）作为 `Frontend::render`
   参考；不要把 `Player` 队列长度当作已播放参考。
3. 把 `Revoke` 回调投递到 owner loop 并调用 `BoundLive.revoke()`；`clean(pcm)` 只接受刚交付的
   960 字节帧，按 `seq`/`first_sample` 校验连续性，缺口用 `missing_between` 定位后撤权。
4. 用主线匿名 ID 构造 `RunMeta`（`run_id/session_id/turn_id/task_id/attempt_id/revision/display_epoch`）；
   缺上游标识保持 `null`；`EventLog` 单写者单文件。
5. 主线独立标注 `audio.onset`、`speech.end`、`frame.ready`、`frame.sent` 等决策事件，不把本组
   `timebase.sample` 当作起声判定。
6. 决定是否把 `wasapi` 后端纳入正式构建并评估 AEC3 绑定（`aec.rs` 的 `Canceller` 为接入点），
   在此之前真实设备场景应使用 `AecChoice::Unsupported`（明确拒绝）或明确标注未净化的 L1 回放。
7. 为 B 组联调取用 `build/v35/p4/A/r002/shared/`：`out.pcm` + `frames.jsonl` + `manifest.json`
   （累计长度 960×帧数、`first_sample` 步长 480、seq 回绕、扣留缺口、迟到帧）。

## 12. 清理与 git 核对

* 本组启动的进程：无（未运行 `--live`，无后台服务；`Backend` 工作线程仅在 `Backend::open` 存活期间存在）。
* 临时文件：`C:/Users/flari/p4-target/A/_inspect`、`probe-try`、`fix-try` 已删除；编译缓存保留在
  `C:/Users/flari/p4-target/A`（本组专属，供复验）。`tests/debug_tmp.rs` 已删除。
* 未修改 `build/v35/p4/main/`、他组目录、`clients/`、`src/`、共享仓或系统组件。
* 核对命令与输出见最终报告（`git diff --check -- extensions/p4 docs/v3/p4` 与
  `git status --short -- extensions/p4 docs/v3/p4`）。
