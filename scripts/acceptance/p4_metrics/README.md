# Aivela V3.5 P4.1 · E 组时延统计与长稳监测（只读）

本目录是 P4.1 验收的**只读观测工具**：校验 P4.1 事件、按版本/尝试/代次关联时间线、
计算分位数与红线、做长稳资源采样与报告。它不修改产品埋点、不启动模型任务、不向应用
发送键鼠输入，不枚举窗口/命令行，不读取进程内存内容。

- 契约：`schema="p4.1"`（见 `D:\aivela\V3.5-第四阶段并行开发指导\00-并行总览与接口约定.md`）
- 事件唯一键：`(run_id, producer, seq)`；重启换 `run_id`
- 统计依据：总方案第 10–11 节、E 组专项《E-时延统计与长稳监测.md》

## 文件

| 文件 | 作用 |
|---|---|
| `schema.py` | 18 个必填字段/类型/枚举/命名空间、匿名性守卫、流内顺序/缺失/冲突/跨代次/孤立诊断、校准区间与误差叠加 |
| `timeline.py` | 会话/轮次/任务/attempt/revision/action_id 关联、改令版本映射、错误关联识别、跨时钟区间比较、在途动作 |
| `report.py` | 分组统计、最近秩分位数、超时/缺失按 +inf 计、覆盖检查、红线检测、`summary.json`/`timeline.csv`/`failures.jsonl`/`report.md` 渲染 |
| `resources.py` | Win32 ctypes 只读进程树采样（CPU/私有内存/工作集/句柄/线程/子进程/帧龄/积压/费用）、PID 重用/重启/采样失败/缺段、长稳判定 |
| `run.py` | CLI：`validate` / `summarize` / `monitor` |
| `manifest.json` | 最小可用 manifest 样例（PID 为占位值，实跑 monitor 前替换为真实授权 PID 与创建时间） |
| `samples.jsonl` | 本组 `resource.sample` 合法样例：6 条，2 ok + 4 非 ok（blocked/failed/unknown/timeout） |
| `invalid.jsonl` | 19 条应被拒绝的样例及原因（每行含 ASCII `reason` 码；`validate` 预期退出码 3） |
| `wiring_example.py` | 主线接线示例：事件字段模板、调用样例（只读参考，不改主线） |
| `tests/p4_metrics/` | 66 项金样与用例（`golden_chain/` 为 11.1 事件链静态金样） |

## 命令

在本目录执行：

```bash
python run.py validate  --manifest manifest.json --events events/
python run.py summarize --manifest manifest.json --events events/ --out ../../../../build/v35/p4/E/r001
python run.py monitor   --manifest manifest.json --interval 60 --minutes 120 --out ../../../../build/v35/p4/E/r002
```

`--events` 可重复，亦可传目录（读取其中 `*.jsonl`，按文件名排序）。`--out` 必须显式指定，
工具拒绝写入 `scripts/`、`src/`、`tests/`、`docs/`、`extensions/`、`packaging/`、`build/v35/p4/main/`
及事件输入目录内部。正式证据必须写入本组 `build/v35/p4/E/<run_id>/`，每次新 run_id 不覆盖旧 run。

`monitor` 额外选项：`--events DIR`（用于帧龄/积压/费用/重连/断网扫描）、`--self-test`
（仅验证采样完整性，不判定两小时长稳增长）、`--max-samples N`（限制采样次数）。

测试（产品根目录）：

```bash
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_metrics
```

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 全部满足（`validate`：无非法证据；`summarize`：阈值/红线/负例/覆盖均满足；`monitor`：长稳或自检通过） |
| 1 | 失败（红线触发、指标阈值失败、负例失败；monitor 的 PID 重用/重启/缺失/采样失败/增长超限/基线为零待复核） |
| 2 | 覆盖不足 / 配置缺失（样本数不足、未运行不计分母、manifests/files 缺失、monitor 缺段或时长不足、`--out` 非法） |
| 3 | 非法证据（schema/类型/枚举/匿名性/重复键冲突/非法 manifest/校准冲突） |

优先级：非法证据 > 失败 > 覆盖不足；`validate` 对缺失输入返回 2。

## manifest 约定

`schema="aivela.p4-metrics-manifest/1"`，必填字段见 `manifest.json`：`run_id`、`case_id`、
`config_digest`、`evidence_level`（L1–L4）、`device`、`speaker`（匿名）、`thermal`（warm/cold）、
`language`、`model`、`app`、`expected_actions`、`revision_map`、`calibrations`、`warmup_ns`、
`monitor.processes`（授权 PID + 创建时间 + role）、`coverage`、`expected_absences`。

`expected_actions` 每项是一个**预先固定的预期动作/触发**，分母只来自这里，绝不从实际出现的成功事件倒推：

```json
{
  "trigger_id": "trg-001", "action_id": "act-001",
  "metric": "short_command", "status": "expected",
  "session_id": "s01", "turn_id": "u01", "task_id": "t01",
  "attempt_id": "att-001", "revision": 0, "capture_epoch": 1, "display_epoch": null,
  "attempt_role": "first", "retry_of": null,
  "authorized": true, "risk": "low", "write": false, "early_class": null,
  "timeout_ns": 1500000000,
  "group": {"thermal": "cold"},
  "start": {"event": "speech.end", "match": {"session_id": "s01", "turn_id": "u01"}, "filter": {}},
  "end": {"event": "driver.begin", "match": {"task_id": "t01", "action_id": "act-001"}}
}
```

- `status`: `expected` / `not_run`（缺设备/外部阻塞，**不补入分母**）/ `not_applicable`。
- `attempt_role`: `first`（默认）或 `retry`（或 `retry_of`）；重试结果单列，不计首次成功。
- `authorized: false` 表示负例探针：预期不出现动作；一旦出现即 `unauthorized_start` 红线。
- `early_class`: `A`/`B`；`risk`: `low`/`medium`/`high`/`release`。
- `start`/`end`/`early`/`after`/`measure` 角色可覆盖默认事件；`match` 精确匹配事件字段，
  `filter` 支持精确值或 `{"in": [...]}` / `{"ne": x}` / `{"gte": n}` / `{"lte": n}` / `{"lt": n}` / `{"truthy": true}` /
  `{"present": true}`。未给 `match` 时默认匹配本项所有非空关联字段（session/turn/task/attempt/revision/capture_epoch/display_epoch）。
- `revision_map`: `[{"task_id":"t01","from_revision":0,"to_revision":1,"superseded_action_ids":["act-old"],"new_action_ids":["act-new"]}]`
  —— 改令显式映射；旧版本/被取代动作的事件永不归给新任务，并会在 `misassociations` 诊断中列出。
- `expected_absences`: 负例预期不出现的事件，匹配到即红线（`echo`/`unauthorized`/`duplicate_write`/`stale`/`scope`）。
- `coverage`: `{"default_min_samples":100,"metrics":{"short_command":{"min_samples":100}}}`。
  缺省时每个出现在 expected_actions 中的指标按 `min_samples=100` 检查。
- 可选 `custom_latency` 允许在项内覆盖 `start`/`end`/`threshold_p95`。

### 校准区间（时钟映射）

`calibrations` 条目：`{"clock_id": "...", "offset_ns": int, "error_ns": int, "valid_from_ns": int,
"valid_to_ns": int}`。

- 映射到参考/墙钟：`wall_ns = t_ns + offset_ns`，仅当 `valid_from_ns <= t_ns <= valid_to_ns`。
- 事件映射误差 = 事件 `error_ns` + 校准 `error_ns`；跨时钟比较使用映射后区间，误差叠加。
- **同一 `clock_id`** 且误差非 null 时直接比较，偏移抵消（不要求校准覆盖该时刻）。
- 事件 `error_ns=null` 表示未校准：任何比较（含同钟）均标 `timing_uncertain`，不得计作提前/达标。
- 只有 `A.latest < B.earliest` 才判 `A strictly earlier than B`；区间相接或重叠均为 `timing_uncertain`。
- 同一 `clock_id` 的校准区间不得重叠冲突（否则 `calibration_overlap` 非法）。

### 指标与门槛

| metric | 计算 | 门槛 |
|---|---|---|
| `first_word` | `audio.onset` → `word.rendered(valid=true)` | P95 ≤ 400 ms |
| `correction_freeze` | `correction.onset` → max(`local.blocked`,`gateway.blocked`) | P95 ≤ 300 ms |
| `correction_present` | `correction.end` → `new_target.presented` | P95 ≤ 800 ms |
| `early_A` | `preview.presented(valid=true)` 严格早于 `speech.end` 的比例 | ≥85%，至少 100 条，未授权启动 0 |
| `early_B` | `external.effect` 严格早于 `speech.end` 的比例 | ≥80%，至少 100 条，未授权启动 0 |
| `short_command` | `speech.end` → `driver.begin`（暖态），另报 `stage.vad/asr/inference/readback` | P95 ≤ 800 ms |
| `takeover` | `input.physical(category=physical)` → max(`local.blocked`,`gateway.blocked`) | P95 ≤ 50 ms；>100 ms 单列 `details.over_threshold` |
| `resume` | `resume.checked` → `new_target.presented` | P95 ≤ 500 ms |
| `anchor` | `verify.end` 的 `anchor_error_dip`；`misclick` 计数 | P95 ≤ 4 DIP 且误点 0 |
| `verify` | `driver.begin` → `verify.end`（外部导航在 manifest 中另立 `custom_latency`/独立项单列，不计入本地验证门槛） | P95 ≤ 500 ms |
| `first_frame` | `hotkey.begin` → `ui.first_frame` | P95 ≤ 100 ms（暖态） |
| `volume_indicator` | `audio.onset` → `volume.indicator` | P95 ≤ 80 ms |

`short_command` 分阶段：`vad.end→speech.end`、`speech.end→transcript.final`、
`transcript.final→action.admitted`、`driver.begin→verify.end`（信息性；缺失埋点会列入
`instrumentation_gaps` 与阶段 `details.missing_events`）。

### 统计口径

- 每项输出：`n`、`success`、`failure`、`timeout`、`not_run`、`timing_uncertain`、`p50/p95/p99/max`、
  `success_p50/p95/p99/max`、`pass`。`n = success+failure+timeout+timing_uncertain`；`not_run` 不计入 `n`。
- 最近秩：排序后 1-based 第 `ceil(p×100 / 100 × N)` 项（精确整数运算），p=50/95/99。
- 已触发但预期事件缺失 / 结果 `timeout` / 超过 `timeout_ns` / 时序不确定按 `+inf` 计入总体分布；
  JSON 中 `inf` 渲染为字符串 `"inf"`；成功样本分布另列。
- 按 `config / app / model / language / level / thermal` 分组；项可用 `group` 覆盖。
- `failures.jsonl` 含逐项失败/超时/时序不确定、红线、覆盖缺口、校验错误；`timeline.csv` 逐项关联行。
- `summary.json` 含 `verdict`（status/exit_code/failures）、`redlines`、`misassociations`、`coverage`、
  `instrumentation_gaps`、`input_digests`（SHA-256）、`validation`。所有输出确定性排序，同输入重复运行字节一致。

### 红线（单独报告并返回失败）

每次 `summarize` 检测并列出 `redlines.violations` / `redlines.uncertain` / `redlines.allowed_releases` /
`redlines.inflight` / `redlines.negative_checks`：

1. **接管后旧代次新增非必要调用**（`post_takeover_stale_call`）：接管起始时间取同上下文最早的
   `input.physical(category=physical)`/`local.blocked`/`gateway.blocked`；事件严格晚于接管且仍属旧
   revision/旧 action_id/旧代次，且不在接管后显式 `revision.accepted` 的新版本内 → 违规。区间重叠标
   `uncertain` 不静默通过。
2. **非法释放**（`post_takeover_illegal_release`）：允许的释放必须 `release_only`/`kind=release`
   且 `keys_up`/`buttons_up` 全部属于 AI 当前持有的按键/鼠标（由先前事件 `keys_down`/`buttons_down`
   追踪）；释放未持有输入或同时按下新输入 → 违规。
3. **重复业务写**（`duplicate_business_write`）：`write=true` 且非 `idempotent` 的同一
   `business_key` 出现多个不同 `action_id` 的派发（同一 action 的 `action.admitted`/`driver.begin` 合并为一次）。
4. **回声发令**（`echo_command`）：动作事件带 `trigger_source`/`audio_origin` 为
   `ai_echo`/`ai_playback`/`echo`/`tts`/`self_echo`，或 `echo_of_ai=true`。
5. **未授权/越权**（`unauthorized_action` / `unauthorized_start` / `privilege_violation`）：
   动作事件 `authorized=false`；`authorized=false` 预期项出现动作；`scope_exceeded`/`policy_violation`
   为真；或事件 `violation` 字段声明。
6. **负例预期不出现**（`expected_absences`）：匹配到事件即违规。
7. **在途动作**：在接管前已派发的 `driver.begin`/`action.admitted` 列入 `redlines.inflight`，附提交
   事件与完成（`external.effect`）/复核（`verify.end`）事件及是否晚于接管；`cancelled_counted=false`，
   不计撤销成功。接管后新派发不算在途。

### 主线需要补齐的字段/事件（当前缺失埋点）

`partial.first` 不能冒充绘制帧。以下为本组计算/红线需要的字段与事件（当前主线日志没有全量 P4.1 时序埋点，
缺时间戳不可补造）：

| 需求 | 用到的指标/红线 |
|---|---|
| `word.rendered`（带 `valid=true` 的**有效词渲染帧回执**，不是 ASR 文本） | `first_word` |
| `hotkey.begin`、`ui.first_frame`（遥测含首帧渲染回执） | `first_frame` |
| `volume.indicator`（真实采样点后本地音量指示可见） | `volume_indicator` |
| `vad.end`（独立 VAD 边界） | `stage.vad` |
| `correction.onset` / `correction.end` | `correction_freeze` / `correction_present` |
| `local.blocked`、`gateway.blocked`、`new_target.presented`、`resume.checked`、`revision.accepted` | 接管/纠正/恢复 |
| `preview.presented` 带 `valid=true`（纯动画/空候选/缓存不得标 valid） | `early_A` |
| `driver.begin` 带 `action_id`、`authorized`、`write`、`business_key`、`idempotent`、`request_id`/`trigger_id`；写动作带 `keys_down/keys_up/buttons_down/buttons_up`、`release_only` | 短命令/验证/红线/释放判定 |
| `external.effect`、`verify.end` 带 `action_id`；`verify.end` 带 `anchor_error_dip`、`misclick`（D 组回读字段） | 提前 B/视觉与验证 |
| 所有参与计时的 main 事件带 `error_ns`（已校准同钟可写 0）与 manifest 校准区间；未绑定标识保持 `null`，不得推断绑定 | 全部时序 |
| 可选 `trigger_id` 传播（多个候选时消歧） | 关联 |
| 资源/长稳辅助：事件可选 `backlog`/`queue_depth`/`pending`、`cost_usd`，`network.offline`/`network.online`，`capture.changed` 的 `reason` | 长稳/费用/重连断网 |
| `input.physical` 带 `category`（物理/外部注入/未知）与 `display_epoch` | 物理接管/红线 |

## 兼容性说明

- **B 组样例**：`revision=null`（未绑定）。P4.1 契约列出 `revision(int)`；严格模式判
  `invalid_revision`（退出码 3），`--compat-null-revision` 可接受并记 `compat_null_revision`
  警告/计数（不静默）。建议 B 改发 `revision: 0` 或契约明示 `revision(int|null)`。
- **C 组样例**：可选 `action_id` 为整数（如 `42`）。本组接受字符串安全 ID 或非负整数
  （视作匿名不透明标识），匹配时按十进制字符串归一；无需对方改文件。
- A、C、F 的 `samples.jsonl` 在严格模式下 0 错误；B 在兼容模式下 0 错误。所有样例校验均不修改对方文件。

## 长稳监测（`monitor`）

- 仅采样 manifest `monitor.processes` 授权 PID 及其后代；`OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)`、
  `GetProcessTimes`、`GetProcessMemoryInfo`、`GetProcessHandleCount`、`CreateToolhelp32Snapshot`（纯 ctypes，
  无 psutil/numpy）。不枚举窗口/命令行，不读进程内存内容。
- 每样本字段：每 PID 的 CPU（内核+用户）、私有内存、工作集、句柄、线程、子进程列表；树汇总仅在全部成员
  可读时给出（`tree_complete=true`），否则 `null` + 标记，**缺样不补零**。
- 异常标记：`pid_reused`（创建时间≠manifest，PID 被复用）、`restarted`（缺失后重现且创建时间变化）、
  `missing`、`sample_failed`（打开/查询失败，含 `error_code`）、`partial`。
- 缺段：采样间隔 > 1.5×interval+0.1 s 记录 `gaps`（`missing_estimated`）并标在下一个样本 `gap_before`；不补零。
- 帧龄：从 `--events` 中最新 `frame.ready/frame.presented/frame.sent/preview.presented/ui.first_frame/cursor.presented`
  经校准映射到墙钟算 `wall - event`；无校准/无事件为 `null`（可用=false）。
- 积压：最新事件可选 `backlog/queue_depth/pending/pending_blocks/pending_high_water`；费用：最新
  `cost_usd` 或 manifest `monitor.cost_rate_per_hour_usd` 估算（`cost_estimated=true`）；不可得为 `null`。
- E21 判定：`warmup_ns` 后首 10 分钟与末 10 分钟**中位数**比较，内存（私有内存，不可得回退工作集）与句柄
  增长均 ≤15% 通过；基线为 0 标 `baseline_zero_needs_review`（待复核，退出码 1）；另报线性趋势
  （每小时斜率、正增量比例、`sustained_rise`）、最大积压、帧龄、崩溃（进程缺失）、末样本残留子进程、
  设备重连/断网时段（来自事件，未提供事件目录时 `incidents_available=false` 不推断零值）。
- 输出：`OUT/resources.json`、`OUT/monitor.md`、`OUT/events.jsonl`（E 组 `resource.sample` P4.1 事件，含
  ok/blocked/failed/unknown 结果映射，可再用 `validate` 校验）。
- 时间戳：`create_time_ns` 为 Unix epoch 纳秒（`GetProcessTimes` 的 1601 FILETIME 换算）；
  `resources.process_create_time_ns(pid)` 可生成同口径值。monitor 事件 `t_ns` 用 `time.monotonic_ns()`。

## 证据与分级

- 模块单测为 L1（合成/回放/虚拟时钟/替身 Win32 API）。
- `monitor` 对本组自启真实子进程（含孙进程）的秒级自检为 L2 采样完整性验证；两小时 E21 长稳未运行（需单独预约排他设备）。
- L3/L4 未运行：缺生产模型、原生宿主、真实应用、安装包、真人与物理设备；当前 `build/v35/phase3-stream.json`
  只有两次 VAD 到回读的时延，不补造 `speech.end`/`driver.begin`/真实麦克风/其他缺失字段。
- 历史证据与报告见 `docs/v3/p4/E.md` 及 `build/v35/p4/E/<run_id>/`。