# V3.5 第四阶段（P4）六组并行开发与集成移交报告 · HANDOFF

生成：2026-12-28 · 总负责人：P4 主 Agent（协调者）
工作区：`D:\aivela` · 产品仓 `D:\aivela\aivela`（`dev` @ `535da4e`，工作树含主线未提交成果）· 共享仓 `D:\aivela\freefall-windows`（`dev` @ `a0d3ecc`，只读，未改）
说明：本轮所有交付均为**新增未跟踪文件**；未执行 `git add/commit/push`，未改两仓任何已有跟踪文件，未合并主线，未对外发布。`build/` 被 `.gitignore` 忽略，证据目录仅在本机。
本文中“子 Agent ID”一列记录固定任务名；各子 Agent 的内部会话句柄保留在协调会话，不写入仓库。

## 0. 总览表

|组|子 Agent ID|实现状态|独立复验|替身及实测范围|风险与缺项|主线接点|建议合入顺序|
|---|---|---|---|---|---|---|---|
|A · audio_frontend|A · audio_frontend|**模块通过（L1）**；L2–L4 未运行|[A.md](A.md) · `build/v35/p4/A/r002/` · 复跑：`cargo test` 默认/`--features wasapi` 各 61 passed；`probe --replay-all` 10/10；`probe --live` 无 `--allow-live` 退出 2；日志 `build/v35/p4/coordinator/c003/`|L1 合成房间回放（虚拟时钟、44.1/48/16 kHz、不等长缓冲、u32 回绕、5 类撤权）；AEC 为 `ReplaySubtractor` + `Unsupported`；`wasapi` 后端仅离线编译；**未运行**：真实麦克风/扬声器/耳机/双讲、WASAPI 硬件、AEC3（离线无可用绑定）|真人录音未授权（`--live` 按设计拒绝）；`ReplaySubtractor` 非生产 AEC；AEC3 绑定 `webrtc-audio-processing`/`sonora` 均不在离线缓存；`wasapi` 端点通知/loopback 时间戳未上硬件；真实时钟误差估计未长时验证|`clients/windows-app/src/audio.rs` 侧实现 `open_audio(session)`：进程内 `Frontend::start`（nonce+端点代次+capture_epoch）→ `identity()/authorized(session)/clean(pcm)/on_revoke/async close()`；`Revoke` 投递 owner loop 触发 `BoundLive.revoke()`；`clean` 只接受已交付 960 字节帧并按 `seq/first_sample` 校验|1（与 B 同批）|
|B · local_asr|B · local_asr|**模块通过（L1）**；L2–L4 未运行|[B.md](B.md) · `build/v35/p4/B/r001/` · 复跑：`tests/p4_asr` 129 passed；`tests/test_v3_audio_streaming.py` 8 passed；`tests/test_v3_sherpa_asr.py` 4 skipped（缺依赖）；独立探针 `build/v35/p4/coordinator/c002/verify_b.*`；A↔B 交叉验证 `build/v35/p4/coordinator/c003/ab_joint_*`|L1 合成 PCM + 契约替身（拒绝、前缀不重放、final 幂等、断流后旧 final 不可交付、取消/撤权、u32 回绕、模式互斥、阻塞解码、隔轮隔离）；**真实引擎 unavailable**（本机无 `sherpa_onnx` 与 zipformer 权重，未下载未安装未切云），CER/时延/内存全部如实标 unavailable|真实识别质量/否定数字保留率/首词时延未测（需授权在隔离 venv 装 `sherpa-onnx==2.0.4` 与模型，约 320 MB）；`confirmed_segment()` 恒 `None`（B 类提前执行保持关闭）；push 模式主线未用|`RuntimeHook`/`LiveServices.asr = AsrEngine`（先 `await warmup`；`AsrUnavailable` 时不开放 Live）；`Capture.begin_turn` 同步 `open(session, uid, epoch)`；`cancel("revoked")` 后 `finally: await close()`；撤权/代次变化调 `engine.revoke`；`AsrFailed/AsrTimeout` 按命令未确认拒绝；评审 `confirmed_segment()` 与 `clause_gate.Segment` 的 isinstance 耦合|1（与 A 同批）|
|C · input_monitor|C · input_monitor|**模块通过（L1）**；L2 仅只读拓扑枚举；L3–L4 未运行|[C.md](C.md) · `build/v35/p4/C/r001/` · 复跑：`cargo test --all-targets` 46 passed；`probe --replay-all` 8/8；`probe --geometry-check` 3414 用例 `max_error_px=0`；`--live` 无 `--allow-live` 退出 2；日志 `build/v35/p4/coordinator/c006/`|L1 合成回放（三证自有注入、外部/未知保守阻断、按住 Esc 与双击、拖动接管、溢出、HookLost、DPI 100–200%、负原点、竖屏、跨屏锚点、间隙/过期拒绝）；只读单屏 96 DPI 拓扑枚举；**未运行**：真实全局 hook/键鼠探针（未授权）、多屏多 DPI 实测|真实 hook 回调路径未上真机；主线未接 `OwnDispatchLog::record_auto` 前自有注入会保守落入 Unknown/ForeignInjected（会阻断而非降低保护）；`InputArbiter` 的 Move 计数需主线保留原始计数或在合并前统计；锁屏/会话切换/热插拔 OS 事件监听归主线|`clients/windows/src/hooks.rs`/`win/monitor.rs` 为 `UserEvent` 补 `injected/button/repeat/EscapeUp/point_px/modifiers/display_epoch/t_ns/clock_id/action_id` 并回调 `HookSink::on_hook`（非阻塞，不注册第二套 hook）；`win/input.rs::send()` 在 `SendInput` 前写 `OwnDispatchLog::record_auto`；`session.rs/voice.rs/hotkey.rs` 保留 `input.takeover`/Esc/冻结/恢复决策并接 `HookLost/Overflow` 失败安全；显示/锁屏事件驱动 `TopologyStore::install/invalidate`|2（在 A/B 音源与转写之后）|
|D · app_oracles|D · app_oracles|**模块通过（L1）+ L2 校验器自检通过**；L3–L4 未运行|[D.md](D.md) · `build/v35/p4/D/r001/` · 复跑：`tests/p4_apps` 54 passed（180.30 s）；`r001 oracle.json` 43/43、`status=pass`、`evidence_level=L2`；E 校验 `samples.jsonl` 退出 0（`build/v35/p4/coordinator/c007/validate_D.log`）|L1 夹具/纯函数（错误金额、错误筛选“总数正确但筛错行”、公式覆盖、手动隐藏行、改写历史金额、重复点击、诱导外发/跨源/外部资源、观测中断、重复 cleanup、异常定向回收、不按名称附着）；L2 隐藏 Excel COM（`DispatchEx`）43/43、隐藏 Word、无头 Edge（独立 profile + 127.0.0.1 站点 + 管道 CDP）17/17、隐藏空白应用；PPT 仅 OOXML 夹具 L1（原生 COM 未运行）；**未运行**：可见真实窗口、真人编辑、E03 可见首帧、E17/E22、生产模型与安装包|主线未接应用路径/动作票据前 `tester-apply` 仅为校验器自检；可见窗口/真人操作/PPT 原生 COM 未授权；Edge 回环 TCP 调试端口本机超时，改用 `--remote-debugging-pipe`；`run_state.json` 含本地隔离根绝对路径（仅 cleanup 定位，对外导出应剔除）；清理依赖归属证明，无法证明时保守返回 3 不强杀|主线评审应用路径与动作票据：按 `ownership.json`（PID+创建时间+路径摘要+令牌）驱动私有实例、动作前后调 `observe` 或写等价票据并关联匿名 `action_id`；主线异常退出按 `run_id` 调 `cleanup`；`expected.json`/操作卡绝不暴露给模型|3（与 E 同批，供独立回读）|
|E · metrics|E · metrics|**模块通过（L1）**；L2 monitor 自检部分通过；L3–L4 未运行|[E.md](E.md) · `build/v35/p4/E/r001–r015` + `evidence_index.json` · 复跑：`tests/p4_metrics` 67 passed；`summarize` golden_chain 两次输出 5 文件逐字节一致（`build/v35/p4/coordinator/c007/`）；`validate` 对 A/C/F/D 样例退出 0、对 B 修复后退出 0；`invalid.jsonl` 退出 3|L1 金样覆盖 11.1 全链 53 行；100 项 5 次超时 `p95=50.0` 有限/`max=p99="inf"` 仍 pass，6 次超时 `p95="inf"` exit 1；区间重叠→时序不确定；错误关联/旧写红线/重复写/回声/未授权/非法释放/在途动作；空集、重试不计首次、长稳缺段、重复键冲突、非法内容判 3、1000 次固定种子乱序一致；L2 monitor 对本组真实子进程树采样 6/6，PID 重用与缺失标记；**未运行**：两小时 E21 长稳（需预约）、真实指标统计（主线无全量 P4.1 埋点）|主线当前日志是测试结果，无全量 P4.1 时序埋点；缺失埋点清单见 E.md（`word.rendered`、`hotkey.begin/ui.first_frame`、`audio.onset/speech.end` 需真实样点、`driver.begin`/`verify.end` 红线字段、`error_ns`/校准区间等）；指标前不得用 `partial.first` 冒充绘制帧；`anchor` 字段位置/事件名待与主线/D 对齐|主线按 E.md 第 12 节补埋点：决策事件 `audio.onset/speech.end/preview.presented/driver.begin/action.admitted/external.effect/verify.end/revision.accepted/new_target.presented/local.blocked/gateway.blocked/resume.checked`，带 `action_id`、`revision`、`error_ns` 与红线可选字段；manifest 由验收协调者提供（分母不倒推）|3（与 D 同批，只读统计）|
|F · release_lab|F · release_lab|**模块通过（L1）；历史 R1 包诊断 L2 通过**；候选包 L3/L4 未运行|[F.md](F.md) · `build/v35/p4/F/r001–r013` · 复跑：`tests/p4_lab` 100 passed；`tests/test_windows_msi_installer.py` 15 passed；合成 stage 负例 `build/v35/p4/coordinator/c004`、`c005`（伪冻结清单 `MANIFEST_REFUSED`、改动文件 `HASH_MISMATCH`、`plan-install` 零写入 `STAGE_UNVERIFIED`）；F 记录的真实 `opencode.exe` 用例 1 passed（r009）与 `cargo check` 0 错误（r010）由 F 执行，协调者复核日志未重跑|L1 100 项（缺文件/错哈希/错版本/穿越/重复/重解析点/缺 DLL/UI 测试页/调试端口/密钥/压缩包 CRC/规则冲突/卸载残留/启动超时/零写入/候选自证拒绝/非法事件）；L2 历史 R1 包（`0.2.0-dev-preview`，SHA-256 `324334c2…`）5 层 probe（socket/asyncio/WebSocket/OpenCode 健康与空会话/宿主协议）全部 connect+handshake ok + 真实 `opencode.exe` 1.19.6 用例；**未运行**：安装/升级/修复/卸载/防火墙规则（24 格矩阵 `executed=false`）、原生宿主 `Aivela.exe`、双仓 E19 四组合、签名|候选 stage 未冻结：历史包 `verify-stage` 报 5 项拒因（`VCRUNTIME140.dll`/`VCRUNTIME140_1.dll` 仅在 `brain\python\` 下 ×2；`center/floating/quick.html` 非本轮构建 ×3），另有 3 项未验证（签名、A/B 依赖清单、运行期版本）；安装/防火墙/注册表未授权，禁止继承历史 UAC；本机现存 2 条历史 R1 回环规则未动|主线：修复提案 1（VCRUNTIME140 放 `Aivela.exe` 同目录或检测安装 VC++ Redist）、2（用本轮 `ui-next/dist` 重建宿主、`preview.html` 不入包）、3（生成冻结清单存 stage 之外并重跑 `verify-stage --manifest`/`probe --stage-diff`）、4（提交 A/B 依赖清单 `name/version/kind/path/sha256/required_for`）；授权后按 `rollback.md` 执行 E20 矩阵；正式签名与 `opencode.exe` 受信身份策略；`build_release.py` 打包前调用 `verify-stage`|4（最后，验证主线集成包）|

原始测试日志与复验命令见第 6 节；各组报告：[A](A.md) · [B](B.md) · [C](C.md) · [D](D.md) · [E](E.md) · [F](F.md) · 协调表 [COORDINATION.md](COORDINATION.md)。

## 1. 交付边界与级别口径

- 证据级别按**最弱环节**计：**L1** 回放/合成/纯函数；**L2** 真实进程与可替换依赖（隐藏 Excel/Word、无头 Edge、真实子进程、历史 R1 包与真实 `opencode.exe`）；**L3** 生产模型 + 原生宿主 + 真实应用；**L4** 安装包 + 真人 + 物理设备。
- 本轮**没有任何 L3/L4 生产验收**，也未达到发布门槛（P0 正向每场景 ≥20 次、≥3 名说话者 × 2 台设备、负例每种 ≥20 次、确定性竞态 1000 次、每项时延每配置 ≥100 个有效触发；E21 两小时长稳）。A/B 真实引擎（sherpa-onnx 与模型）本机不可用，真实识别指标未产出；真人录音、可见真实窗口/真人键鼠、安装/卸载/防火墙规则均未授权，全部未运行。
- 协调者复验原则：逐组重跑关键正例与至少一个故障/负例；核对退出码、断言、样本数与证据路径；不修改对方实现，问题交还原作者返修。

### 本轮协调者实际复跑与独立验证结果

|组|协调者执行的命令|结果|
|---|---|---|
|A|`cargo test --offline --locked --all-targets`；`--features wasapi`；`probe --capabilities`；`probe --replay-all`；`probe --live --seconds 1`|35+17+9=**61 passed**（两种 feature 均 61）；`device_touched=false`；回放 **10/10**（5 类撤权均在 seq 19 后停写且原因正确）；`--live` 拒绝退出 2、未触设备|
|B|`pytest tests/p4_asr`；`pytest tests/test_v3_audio_streaming.py`；`pytest tests/test_v3_sherpa_asr.py -rs`；独立脚本 `verify_b.py`|**129 passed**；8 passed；4 skipped（如实 unavailable）；探针：无引擎 `AsrUnavailable(missing=('sherpa_onnx',))`、重复前缀 5 次预览仅 1 次解码且仅喂入 33600 字节一次、final 文本原样、push 跳号 `frame_gap`→`broken` 且 final 被拒、cancel 后 0 输出且 cancel/close 幂等|
|C|`cargo test --offline --locked --all-targets`；`probe --capabilities`；`probe --replay-all`；`probe --geometry-check`；`probe --live --seconds 1`|13+7+11+12+3=**46 passed**；`hook_installed=false`；回放 **8/8** `all_ok=true`；几何 **3414 用例 max_error_px=0**；`--live` 拒绝退出 2（no hooks installed）|
|D|`pytest tests/p4_apps`；检查 `r001/oracle.json`、`events.jsonl`、`samples.jsonl`、`invalid.jsonl`；E 校验 D 样例|**54 passed**（180.30 s）；oracle 43/43、`status=pass`、`evidence_level=L2`；events 8 条仅 `external.effect`/`verify.end`、18 字段齐全；E validate 退出 0（`lines_valid=6`）|
|E|`pytest tests/p4_metrics`；`run.py validate` 本组 samples/invalid；`summarize` golden_chain 两次；`validate` 各组 samples|**67 passed**（16.01 s）；samples exit 0、invalid exit 3；两次输出 5 文件逐字节一致；`metrics_flat` 12 指标齐、无红线；A/C/F/D exit 0，B 修复后 exit 0（`compat_null_revision=false`）|
|F|`pytest tests/p4_lab`；`pytest tests/test_windows_msi_installer.py`；合成 stage：候选清单/伪冻结/SHA 改动/plan-install|**100 passed**（135.36 s）；**15 passed**；无清单 `candidate_only` exit 2；伪 `frozen=true` → `MANIFEST_REFUSED` exit 2；合法清单改动文件 → `HASH_MISMATCH` exit 1；`plan-install` target 0 文件、`executed=false`、exit 2 `STAGE_UNVERIFIED`，连续 3 次 `writes_outside_out=[]`|

## 2. 完整文件清单（均为新增未跟踪，相对 `D:\aivela\aivela`）

**A（19）** `extensions/p4/audio_frontend/`: `Cargo.toml` `Cargo.lock` `src/lib.rs` `src/aec.rs` `src/clock.rs` `src/device.rs` `src/device/win.rs` `src/event.rs` `src/json.rs` `src/queue.rs` `src/reference.rs` `src/replay.rs` `src/resample.rs` `tests/common/mod.rs` `tests/frontend.rs` `tests/replay.rs` `examples/probe.rs` `integration.md` `wire_example.py`

**B（17）** `src/aivela/p4_asr/`: `__init__.py` `adapter.py` `decoder.py` `pool.py` `benchmark.py` `wiring_example.py` `README.md`；`tests/p4_asr/`: `conftest.py` `p4_asr_samples.py` `run_evidence.py` `test_p4_asr_adapter.py` `test_p4_asr_benchmark.py` `test_p4_asr_decoder.py` `test_p4_asr_events.py` `test_p4_asr_pool.py` `test_p4_asr_text.py` `test_p4_asr_wiring.py`

**C（15）** `extensions/p4/input_monitor/`: `Cargo.toml` `Cargo.lock` `src/classify.rs` `src/geometry.rs` `src/json.rs` `src/queue.rs` `src/lib.rs` `tests/classify.rs` `tests/event.rs` `tests/geometry.rs` `tests/queue.rs` `tests/scenario.rs` `examples/probe.rs` `examples/wiring_example.rs` `INTEGRATION.md`

**D（25）** `scripts/acceptance/p4_apps/`: `run.py` `fixtures.py` `office_oracle.py` `browser_oracle.py` `ooxml_ppt.py` `blank_app.py` `cases.json` `OPERATIONS.md` `WIRING.md` `README.md` `site/index.html` `site/replaced.html` `site/same-title.html` `site/cross.html` `site/app.js` `site/cross.js` `site/style.css`；`tests/p4_apps/`: `conftest.py` `p4_apps_testutil.py` `test_p4_apps_events.py` `test_p4_apps_fixtures.py` `test_p4_apps_oracle_unit.py` `test_p4_apps_browser_unit.py` `test_p4_apps_cli.py` `test_p4_apps_real_selftest.py`

**E（24）** `scripts/acceptance/p4_metrics/`: `schema.py` `timeline.py` `report.py` `resources.py` `run.py` `manifest.json` `samples.jsonl` `invalid.jsonl` `README.md` `wiring_example.py`；`tests/p4_metrics/`: `conftest.py` `fixtures.py` `test_schema.py` `test_timeline.py` `test_report.py` `test_resources.py` `test_cli.py` `golden_chain/manifest.json` `golden_chain/events/{A,B,C,D,E,MAIN}.jsonl`

**F（18）** `packaging/p4_lab/`: `run.py` `inventory.py` `verify_stage.py` `probe.py` `plan_install.py` `_p4lab.py` `_ws_echo_server.py` `matrix.ps1` `README.md` `samples.jsonl` `invalid.jsonl`；`tests/p4_lab/`: `__init__.py` `conftest.py` `test_events.py` `test_inventory.py` `test_verify_stage.py` `test_probe.py` `test_plan_install.py`

**文档（7）** `docs/v3/p4/{A,B,C,D,E,F}.md` 与 `docs/v3/p4/COORDINATION.md`（协调者）；本文件 `docs/v3/p4/HANDOFF.md`。
**证据（被 gitignore，本机）** `build/v35/p4/{A/r002 (719K), B/r001 (410K), C/r001 (166K), D/r001 (61K), E/r001–r015 (381K), F/r001–r013 (4.2M), coordinator/c002–c007 (802K)}`。

## 3. 依赖与许可证

|组|新增外部依赖|许可证 / 来源|说明|
|---|---|---|---|
|A|默认 feature **0 依赖**；`wasapi` feature：`cpal =0.18.2`、`windows =0.62.2`、`windows-core =0.62.2`（均已在本地 registry 缓存，离线 `--locked` 解析 84 包）|MIT / Apache-2.0（crate 自身声明）；`Cargo.lock` 归本组|未引入 WebRTC AEC3 绑定；A.md 第 7 节评估 `webrtc-audio-processing 2.1.0`（crates.io license 字段 non-standard，需逐版本核对）与 `sonora 0.3.0`（BSD-3-Clause）均不在离线缓存，未采用|
|B|实现仅 Python 标准库 + 同仓 `freefall.audio.{utterance,sources,vad,streaming.discover_sherpa_model}`；**真实引擎（未安装）**需 `sherpa-onnx==2.0.4`（Apache-2.0，带入 `numpy`）+ 模型 `csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`（Apache-2.0，4 文件 SHA-256 见 B.md）|未安装任何依赖到共享 venv|解除真实引擎阻塞所需清单见 B.md 第 7 节（授权、约 320 MB、校验和）|
|C|核心 0 依赖；`live` feature（默认开启，仅探针/只读拓扑）：`windows =0.62.2`（6 个必要 feature，离线缓存）|MIT（crate 声明）|未使用 `serde_json`/`ryu`（自写 JSON）|
|D|仅 Python 标准库 + venv 已有 `pywin32 312`；未安装 `openpyxl/playwright` 等|—|临时目录与进程均隔离|
|E|仅 Python 标准库 + `pywin32 312`（opc 访问辅助；资源采样用 ctypes/pywin32 调 Win32）；未安装 `psutil/numpy`|—|不依赖在线服务|
|F|仅 Python 标准库 + `pywin32 312`；Rust 侧只调用既有 `build-env.sh`/`cargo check`|—|未安装依赖；测试用 PowerShell 内置能力|

**A/B 依赖清单（F 需接收格式：`name/version/kind/path/sha256/required_for`）**：B.md 第 7 节已给出（`sherpa-onnx==2.0.4`、模型 4 文件）；A 为 Rust crates（`cpal 0.18.2`、`windows 0.62.2`、`windows-core 0.62.2`）；F 的 `inventory --requirements` 已支持该格式，待主线/协调者在阶段冻结时提交清单文件（本轮未收到，F 列为待办）。

## 4. 接口样例与跨组一致性

### 4.1 P4.1 事件行（18 必填字段；各组独立 `samples.jsonl` 见下）

|组|samples（行）|事件|result 分布|E 严格 validate|
|---|---|---|---|---|
|A|`build/v35/p4/A/r002/samples.jsonl`（7）|`capture.changed`/`capture.revoked`/`timebase.sample`|2 ok / 1 blocked / 4 failed|exit 0|
|B|`build/v35/p4/B/r001/samples.jsonl`（6）|`partial.first`/`transcript.final`|3 ok / 1 blocked / 1 failed / 1 timeout|exit 0（修复后）|
|C|`build/v35/p4/C/r001/samples.jsonl`（8）|`input.physical`/`input.classified`/`display.changed`|4 ok / 1 blocked / 1 unknown / 2 failed|exit 0|
|D|`build/v35/p4/D/r001/samples.jsonl`（6）|`external.effect`/`verify.end`（含 `action_id`）|2 ok / 4 非 ok|exit 0|
|E|`scripts/acceptance/p4_metrics/samples.jsonl`（6）|`resource.sample`|2 ok / 4 非 ok|exit 0|
|F|`packaging/p4_lab/samples.jsonl`（7；`build/v35/p4/F/r011` 同）|`install.checked`/`loopback.checked`|4 ok / 3 非 ok|exit 0|

示例（A 组格式，所有组同一 18 字段骨架）：
```json
{"schema":"p4.1","producer":"A","run_id":"r01","session_id":"s01","turn_id":"u01","task_id":"t01","attempt_id":"a01","revision":0,"capture_epoch":1,"display_epoch":null,"seq":1,"event":"capture.changed","clock_id":"host1","t_ns":1200000000,"error_ns":500000,"level":"L1","source":"synthetic","result":"ok"}
```
可否空字段：`task_id`/`attempt_id`/`capture_epoch`/`display_epoch`/`error_ns` 可为 `null`（缺上游标识）；**`revision` 为必填整数**（E-COMPAT-001 后 B 已改为整数 0）。各组 `invalid.jsonl`（A 13、B 27、C 18、D 18、E 19、F 19）均被本组校验器实际拒绝。

### 4.2 跨组接口与问题编号

|编号|状态|提供方→消费方|实际签名 / 差异|影响|处理|
|---|---|---|---|---|---|
|E-COMPAT-001|**已关闭**|B→E|B 的 `samples.jsonl` 原为 `"revision": null`（6 行），契约必填 `revision(int)`；其他组均发整数 0|E 严格校验整份拒绝（exit 3）|B 在自己范围内修复：未绑定输出 `0`、`bind(revision=N)` 输出 N、非法值拒绝；重跑 129 passed；E 复核 exit 0 / errors 0 / `compat_null_revision=false`|
|E-COMPAT-002|**已关闭（消费侧兼容）**|C→E|C `action_id: 42` 为整数，契约未限定 action_id 类型|E 初版按字符串校验会拒绝|E 改为接受安全字符串或非负整数并归一；C 未改；C 样例 exit 0|
|A-COMPAT-001|已核对|A→B/主线|A 帧：24 kHz 单声道 PCM16LE，480 样点/960 字节，20 ms，`seq: u32` 回绕，`first_sample` 每帧 +480；A 共享回放 `shared/{normal_48k,wrap_gap_late,revoke_reference_break}/out.pcm` + `frames.jsonl` + `manifest.json`（含 FNV-1a 64）|—|协调者用 B `benchmark --replay` 交叉验证：normal 85 帧/40800 样点/0 异常；wrap_gap_late 识别 `wraparounds=1, missing_frames=2, broken_frames=1, late_frames=1`（与 A 扣留帧 10/11、1 帧迟到一致）；revoke 20 帧/9600 样点/0 异常。无引擎故 `replay=null`（unavailable，exit 3）|
|A-COMPAT-002|已核对|A→主线|`Capture.begin_turn` 同步调用 `asr.open(session_id, uid, capture_epoch)`；`preview_local` 外层 0.6 s、`transcribe_local` 外层 12 s；`BoundLive.clean` 要求等长且 0<len≤48000 字节；`end_turn` 在 cancelled 时 `cancel("revoked")` 后总是 `close()`|—|B 的同步 `open` + 异步流方法与 A/主线形状一致，B 的 wiring_example 与 `confirmed_segment()` 兼容用例已覆盖；无接口冲突|
|F-COMPAT-001|待主线|F→主线|历史 R1 包 verify-stage 拒因 5 项（DLL 位置 ×2、UI 页非本轮 ×3）+ 未验证 3 项|候选包不能 `verified`|需主线按 F 修复提案 1/2/3 处理；不是本组代码缺陷|

**接口样例**：各专项文档、各组 `README.md`、`integration.md`（A）、`INTEGRATION.md`（C）、`WIRING.md`（D）、`wiring_example.py`（A/B/E）、`examples/wiring_example.rs`（C）与 `build/v35/p4/E/r001/fixture_chain/`（53 行 11.1 全链金样）可直接复现。

## 5. 冲突检查与白名单

- 两仓均未提交（无 `git add/commit/stash/checkout/reset/fetch/pull/push/merge/rebase`）。产品仓 HEAD 仍为 `535da4e`、分支 `dev`；共享仓 HEAD 仍为 `a0d3ecc`、分支 `dev`，未改任何文件。
- `git status --short` 中已跟踪修改文件数为 **71**（与开工基线逐项一致，均为主线未提交成果，未触碰、未还原）。本轮新增仅出现在六组白名单目录与 `docs/v3/p4/`、`build/v35/p4/`（gitignore）。
- `git diff --check -- extensions/p4 src/aivela/p4_asr scripts/acceptance/p4_apps scripts/acceptance/p4_metrics packaging/p4_lab tests/p4_asr tests/p4_apps tests/p4_metrics tests/p4_lab docs/v3/p4` → 退出 0、无输出。
- 未新增共享父目录的 `__init__.py`（`tests/p4_lab/__init__.py` 与 `tests/p4_asr/conftest.py`、`tests/p4_apps/conftest.py`、`tests/p4_metrics/conftest.py`、`tests/p4_lab/conftest.py` 均在各组自己的目录内；`tests/` 与 `tests/aivela/` 未动）。
- 未改 `clients/Cargo.toml`/`clients/Cargo.lock`/`pyproject.toml`/`.gitignore`/CI；A、C 各自 Cargo 包带空 `[workspace]` 与自有 `Cargo.lock`，Rust target 在 C:（`C:/Users/flari/p4-target/{A,C,F-check}`）。
- `build/v35/p4/main/` 未触碰；六组源码目录无 `__pycache__`/`.pyc`（F 的 `packaging/p4_lab/__pycache__` 已由 F 清理，D 的清理由 D 完成）；证据目录保留在 `build/v35/p4/<组>/` 与 `build/v35/p4/coordinator/`。
- 白名单外新出现的未跟踪文件（例如 `scripts/acceptance/v35_*`、`clients/windows-app/src/voice.rs` 等）属主线在制成果，非本轮六组所写。

## 6. 复验命令与原始日志

从 `D:\aivela\aivela` 运行（Rust 用 `bash /c/Users/flari/build-env.sh ...` 且 `CARGO_TARGET_DIR` 在 C:）：

```bash
# A（日志 build/v35/p4/A/r002/logs/；协调者复跑日志 build/v35/p4/coordinator/c003/）
cd extensions/p4/audio_frontend
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A bash /c/Users/flari/build-env.sh test --offline --locked --all-targets            # 61 passed
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A bash /c/Users/flari/build-env.sh test --offline --locked --all-targets --features wasapi  # 61 passed
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --capabilities
CARGO_TARGET_DIR=C:/Users/flari/p4-target/A bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --replay-all --out <OUT> --shared <OUT>/shared
cd ../..

# B（日志 build/v35/p4/B/r001/pytest_p4_asr_{1,2,3}.log；协调者探针 build/v35/p4/coordinator/c002/）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_asr                              # 129 passed
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_v3_audio_streaming.py           # 8 passed
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_v3_sherpa_asr.py -rs           # 4 skipped
.venv/Scripts/python.exe -B build/v35/p4/coordinator/c002/verify_b.py                                                 # exit 0

# C（日志 build/v35/p4/C/r001/logs/；协调者复跑 build/v35/p4/coordinator/c006/）
cd extensions/p4/input_monitor
CARGO_TARGET_DIR=C:/Users/flari/p4-target/C bash /c/Users/flari/build-env.sh test --offline --locked --all-targets    # 46 passed
CARGO_TARGET_DIR=C:/Users/flari/p4-target/C bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --capabilities
CARGO_TARGET_DIR=C:/Users/flari/p4-target/C bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --replay-all --out <OUT>
CARGO_TARGET_DIR=C:/Users/flari/p4-target/C bash /c/Users/flari/build-env.sh run --offline --locked --example probe -- --geometry-check   # 3414, max_error_px=0
cd ../..

# D（日志 build/v35/p4/D/r001/pytest_p4_apps.log、verify.log、cleanup.log）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_apps                     # 54 passed
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py prepare --case excel-correction --seed 4101 --run-id rNNN
#（observe / tester-apply / verify / cleanup 见 D.md 第 4 节与 scripts/acceptance/p4_apps/OPERATIONS.md）

# E（日志 build/v35/p4/E/r001–r015；协调者复跑 build/v35/p4/coordinator/c007/）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_metrics                  # 67 passed
cd scripts/acceptance/p4_metrics
../../../.venv/Scripts/python.exe -B run.py validate --manifest manifest.json --events samples.jsonl            # exit 0
../../../.venv/Scripts/python.exe -B run.py validate --manifest manifest.json --events invalid.jsonl            # exit 3（预期）
../../../.venv/Scripts/python.exe -B run.py summarize --manifest ../../../build/v35/p4/E/r001/fixture_chain/manifest.json --events ../../../build/v35/p4/E/r001/fixture_chain/events --out <OUT>   # exit 0，两次逐字节一致
cd ../../..

# F（日志 build/v35/p4/F/r001–r013；协调者合成 stage 负例 build/v35/p4/coordinator/c004、c005）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_lab                       # 100 passed
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_windows_msi_installer.py  # 15 passed
AIVELA_OPENCODE_BIN=<历史R1>/resources/opencode.exe .venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/aivela/test_opencode_server.py::test_the_real_binary_starts_healthily_and_stops -rs   # 1 passed（F 执行，r009）
CARGO_BUILD_JOBS=4 bash /c/Users/flari/build-env.sh check --offline --locked --manifest-path clients/windows-app/Cargo.toml --target-dir C:/Users/flari/p4-target/F-check   # 0 错误（F 执行，r010）
```

## 7. 需要的主线变更（按接点汇总，六组不改）

1. **A（音源/参考）**：实现 `open_audio(session)` 的进程内适配器（随机 nonce、单调 `capture_epoch`、`identity/authorized/clean/on_revoke/async close`）；把 `Player` 实际渲染帧或 WASAPI loopback 作为参考；`Revoke` 投递 owner loop 触发 `BoundLive.revoke()`；`clean(pcm)` 仅接受已交付 960 字节帧并按 `seq/first_sample` 校验连续、缺口用 `missing_between` 定位后撤权；决定是否启用 `wasapi` feature 并评审 AEC3 绑定/许可证/哈希（A.md 第 7、11 节，`integration.md`）。
2. **B（ASR）**：`LiveServices.asr = AsrEngine`（`await warmup`，`AsrUnavailable` 不开放 Live）；保持 `cancel("revoked")` 后 `finally: await close()`；撤权/代次变化调 `engine.revoke`；`AsrFailed/AsrTimeout` 按“命令未确认”拒绝；评审 `confirmed_segment()` 与 `clause_gate.Segment` 的 isinstance 耦合（当前恒 `None`，B 类提前执行保持关闭）；授权后在隔离 venv 安装 `sherpa-onnx==2.0.4` + 模型并重跑。
3. **C（接管）**：为 `UserEvent` 补丢失字段并回调 `HookSink::on_hook`（不注册第二套 hook）；`win/input.rs::send()` 在 `SendInput` 前写 `OwnDispatchLog::record_auto`；`session.rs/voice.rs/hotkey.rs` 保留 `input.takeover`/Esc/冻结/恢复，`OwnInjected` 忽略、`Physical` 接管、`ForeignInjected/Unknown` 保守阻断、`EscapeDown repeat=true` 不计第二次 Esc、`HookLost/Overflow` 失败安全冻结；显示/锁屏/热插拔事件驱动 `TopologyStore::install/invalidate` 与 `sink.on_topology_changed`；按 INTEGRATION.md 修 `InputArbiter` Move 计数；单写者 P4.1 `EventStream`（缺标识写 `null`，坐标不入事件）。
4. **D（应用回读）**：评审应用路径与动作票据，按 `ownership.json` 确认实例归属（禁止按名称/`GetActiveObject` 附着个人文档）；动作前后调 `observe` 或写等价票据并关联匿名 `action_id`；异常退出按 `run_id` 调 `cleanup`；预约可见窗口/真人编辑/E03/E17/E22 与 PPT 原生 COM；`expected.json`、操作卡、选择器仅验收者可见。
5. **E（统计埋点）**：补 `word.rendered`（真实有效词渲染帧回执，不能用 `partial.first` 冒充）、`hotkey.begin`/`ui.first_frame`、`volume.indicator`、`vad.end`、`correction.onset/end`；`audio.onset/speech.end` 来自真实样点与独立 VAD；`preview.presented` 带有效标记；`driver.begin/action.admitted/external.effect/verify.end` 带 `action_id` 与红线字段（`authorized/write/business_key/idempotent/keys_*/buttons_*/release_only/kind`，`verify.end` 带 `anchor_error_dip/misclick`）；参与计时事件提供 `error_ns` 与 manifest `calibrations`；`revision.accepted`、`new_target.presented`、`local.blocked`、`gateway.blocked`、`resume.checked`、`input.physical(category,display_epoch)` 等决策事件；长稳可选 `backlog`、`cost_usd`、`network.offline/online`（E.md 第 12 节）。
6. **F（打包/安装）**：修复提案 1（`VCRUNTIME140.dll`/`VCRUNTIME140_1.dll` 放 `Aivela.exe` 同目录或检测安装 VC++ Redistributable）、2（用本轮 `ui-next/dist` 重建宿主，`preview.html` 不入包）、3（主线生成冻结清单存 stage 外并重跑 `verify-stage --manifest` / `probe --stage-diff`）、4（提交 A/B 依赖清单，格式见 `packaging/p4_lab/README.md`）；授权后在一次性测试机按 `rollback.md` 执行 E20 矩阵；正式包签名与 `opencode.exe` 受信身份策略；`build_release.py` 打包前调用 `verify-stage`；双仓 E19 四组合需旧版构建后运行（F.md 修复提案与主线待办）。

## 8. 资源清理结果

- 六组均未安装全局 hook、未发送键鼠、未安装/升级/卸载任何软件、未改防火墙/注册表/服务/分页文件、未改共享仓、未触碰用户个人文档/窗口。
- 后台进程/临时目录：D 的 `C:\Users\flari\p4-tmp\D` 已清空，无 `EXCEL.EXE`/`WINWORD.EXE`/`POWERPNT.EXE`/标记 `msedge.exe`/worker/broker 残留（用户原有 11 个 msedge 进程未变）；E 的 `C:\Users\flari\p4-tmp\E` 已清理，监控的自启 PID 全部 `verified_gone`；F 的 `%TEMP%\p4lab-*`/`aivela-p4lab-*` 与 r003 解压目录已删除，无监听/进程残留；A/C 未运行 `--live`。
- 保留的构建缓存（可删）：`C:/Users/flari/p4-target/A`、`C:/Users/flari/p4-target/C`、`C:/Users/flari/p4-target/F-check`（约 321 MB）；未删除他人缓存（`C:/Users/flari/v2-rust-target` 等）。
- 证据保留：`build/v35/p4/{A,B,C,D,E,F,coordinator}` 与各 run 目录（均在 gitignore 的 `build/` 下）。F 报告的本机现存 2 条历史 R1 回环规则（组 `Aivela-Loopback-CDCBC0759536770FB19EE87E`）未改动。

## 9. 最小回滚步骤

1. 本轮无任何系统变更、无安装、无防火墙/注册表改动，无需系统回滚。
2. 代码回滚（全部为新增未跟踪文件，不影响主线）：
   - 删除 `extensions/p4/audio_frontend/`、`extensions/p4/input_monitor/`、`src/aivela/p4_asr/`、`tests/p4_asr/`、`scripts/acceptance/p4_apps/`、`tests/p4_apps/`、`scripts/acceptance/p4_metrics/`、`tests/p4_metrics/`、`packaging/p4_lab/`、`tests/p4_lab/`、`docs/v3/p4/`。
   - 如需保留报告仅回滚代码：只删上述源码/测试/打包目录与 `docs/v3/p4/{A,B,C,D,E,F}.md`、`COORDINATION.md`、`HANDOFF.md` 之外对应的文档即可。
3. 证据/缓存：删除 `build/v35/p4/{A,B,C,D,E,F,coordinator}`（gitignore，可选保留以供审计）；删除 `C:/Users/flari/p4-target/{A,C,F-check}`。
4. 若未来按 F 的 `rollback.md` 执行过安装/规则，按对应 run 的 `rollback.md` 先卸载/移除本目录组规则（不触碰其他目录组与用户数据）。
5. 主线若已接入某组：按该组文档“回滚方式”（A.md 第 10、B.md 第 13、C/D/E/F.md 对应节）把工厂/埋点/检查器恢复为未接线状态；未接线前删除目录即可。

## 10. 移交顺序与阻塞解除条件

**建议合入顺序**：① A + B（音源与转写：先 A 的 `open_audio` 可信帧与撤权，再 B 的 `AsrEngine` 装配到 `LiveServices.asr`；两者同一真实场次联合验证 `Capture` 链）→ ② C（物理接管：补 `UserEvent` 字段并接 `HookSink`，主线保留 Esc/冻结/恢复决策）→ ③ D 独立回读与 E 统计（同一场次 D 提供场景与独立回读、E 只读统计；先补 E 的埋点清单与 manifest）→ ④ F 冻结包验证（主线冻结文件清单后重跑 `verify-stage --manifest`/`probe`；授权后 E19/E20 安装矩阵）。

**受阻项与解除条件**：

|项|现状|解除条件|
|---|---|---|
|B 真实识别引擎（sherpa-onnx + 模型）|unavailable（本机无运行时与权重）|用户授权：在**隔离 venv**（非共享 `.venv`）安装 `sherpa-onnx==2.0.4` 并放置/校验 4 个模型文件（约 320 MB，SHA-256 见 B.md 第 7 节）；随后 `benchmark --capabilities --strict` 期望 0，再跑 `--engine sherpa --replay` 采 CER/时延/内存|
|A 真实音频/AEC 效果（耳机、外放、双讲）|未运行（未授权）；AEC3 无离线可用绑定|用户明确授权的限时 `--live --allow-live` 场次；若需生产 AEC3，需评审并引入固定版本/源码构建的 WebRTC APM 绑定（记录哈希/许可证）或独立硬件/软件 AEC 方案|
|C 物理接管与多屏/多 DPI 实测|未运行（未授权；本机单屏 96 DPI）|用户授权的键鼠探针场次与多显示器/多 DPI 环境；主线完成 `UserEvent` 字段与接线后测 `input.physical→local/gateway.blocked` P95|
|D 可见真实窗口/真人编辑/PPT 原生 COM/E03 首帧|未运行（未授权）|预约：专用可见测试桌面、可丢弃工作簿、Word/PPT 可见界面与真人操作；主线应用路径/动作票据评审通过|
|E 两小时 E21 长稳与真实指标|未运行（需预约；无全量 P4.1 埋点）|用户预约一次性长稳场次；主线补齐第 7 节 E 埋点与 manifest（含校准区间、预期分母）|
|F 候选包安装/升级/修复/卸载与防火墙规则（E20）及双仓 E19|未运行（需一次性测试机与授权；候选 stage 未冻结）|主线冻结 stage 并修复 5 项拒因与 3 项未验证项；用户授权一次性测试机/快照；按 `rollback.md` 执行；旧版构建可用于 E19 四组合|
|P0/L4 发布验收（≥20 次、≥3 说话者 × 2 设备、负例 20、1000 次竞态、每指标 ≥100 触发、E22 ≥19/20）|未达到，未虚报任何 P95|按总方案第 10–11 节在上述授权与主线集成完成后统一执行并归档 `runs/v35/<run_id>/`|

## 11. 结论（诚实口径）

- 六组均已交付**可独立运行、可复现**的代码、测试、证据与报告；协调者对每组做了独立复跑（合计协调者本轮复跑：A 122 项测试调用、B 129 + 8 + 探针、C 46 + 回放 8/8 + 几何 3414、D 54、E 67 + 两次 summarize + 6 组样例 validate、F 100 + 15 + 3 个合成负例），并完成 A↔B 合成流交叉验证与跨组 P4.1 字段核对；E-COMPAT-001/002 已关闭。
- 各组**模块验收**：A/B/C/D/E/F 均已通过 L1；D/E/F 另有 L2 自检/历史包诊断。**主线联调**与**发布实测（L3/L4）**均未运行；本报告不宣称完成正式发布验收。
- 建议按第 10 节顺序由主线接入；A/B 真实引擎、C/D 可见窗口与真人输入、E 长稳、F 安装矩阵的最小授权与解除条件见第 10 节表格。
