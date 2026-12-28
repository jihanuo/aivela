# V3.5 第四阶段 · E 组交付记录：时延统计、红线检测与长稳监测（P4.1，只读）

任务名 `metrics`。本组实现 P4.1 只读观测工具：事件校验、时间线关联、分位数统计、红线检测、
资源采样与长稳判定。**不修改产品埋点，不启动模型任务，不向应用发送键鼠，不枚举窗口或保存命令行，
不改系统设置，未安装任何新依赖。** 计算全部离线，可复验。

## 1. 基线与现场

| 项 | 值 |
|---|---|
| 产品仓 | `D:\aivela\aivela` · 分支 `dev` · HEAD `535da4e`（工作树含主线大量未提交成果，未触碰） |
| 共享仓 | `D:\aivela\freefall-windows` · 分支 `dev` · HEAD `a0d3ecc`（只读，未触碰） |
| 白名单初检 | 启动时 `scripts/acceptance/p4_metrics/`、`tests/p4_metrics/` 均不存在，`build/v35/p4/E/` 不存在；`docs/v3/p4/` 仅有 A/B/C/F 与 `COORDINATION.md`。无在制文件冲突。 |
| D 组现场 | 截至交付时 `build/v35/p4/D/` 为空目录，`docs/v3/p4/D.md` 未出现；D 样例验证留有可复跑命令（见第 6 节）。 |
| Python | `.venv/Scripts/python.exe` 3.12.10；仅用标准库 + `ctypes` Win32（无 psutil/numpy），未向 venv 装包；临时脚本仅位于 `C:\Users\flari\p4-tmp\E` 并已清理。 |
| 测试框架 | pytest 9.2.0（venv 既有） |

### 本组新增路径（仅白名单）

- `D:\aivela\aivela\scripts\acceptance\p4_metrics\`：
  `schema.py`、`timeline.py`、`report.py`、`resources.py`、`run.py`、`manifest.json`（最小样例）、
  `samples.jsonl`（6 条 `resource.sample`：2 ok + 4 非 ok）、`invalid.jsonl`（19 条应拒绝样例及原因）、
  `README.md`、`wiring_example.py`（接线示例）
- `D:\aivela\aivela\tests\p4_metrics\`：
  `conftest.py`、`fixtures.py`、`test_schema.py`、`test_timeline.py`、`test_report.py`、
  `test_resources.py`、`test_cli.py`、`golden_chain/{manifest.json,events/{A,B,C,D,E,MAIN}.jsonl}`
  （与 `build/v35/p4/E/r001/fixture_chain/` 逐字节一致，7 文件）
- `D:\aivela\aivela\docs\v3\p4\E.md`（本文件）
- `D:\aivela\aivela\build\v35\p4\E\r001`–`r015` 与 `evidence_index.json`（git 忽略证据；未覆盖旧 run）

## 2. 接口摘要

### CLI（在 `scripts/acceptance/p4_metrics/` 执行）

```text
python run.py validate  --manifest manifest.json --events events/ [--compat-null-revision] [--out DIR]
python run.py summarize --manifest manifest.json --events events/ --out OUT [--compat-null-revision]
python run.py monitor   --manifest manifest.json --interval 60 --minutes 120 --out OUT
                        [--events DIR] [--self-test] [--max-samples N]
```

- `--events` 可重复，接受文件或目录（目录内 `*.jsonl` 按文件名排序，每文件每生产者一个流）。
- `--out` 必须显式指定；`run.py` 拒绝写入 `scripts/`、`src/`、`tests/`、`docs/`、`extensions/`、
  `packaging/`、`build/v35/p4/main/`、仓库根、共享仓及事件输入目录内部（返回 2 `invalid_out`）。
- 测试不使用 `sys.path` 注入：`tests/p4_metrics/conftest.py` 以 package 对象方式加载本组目录；
  `run.py` 支持作为脚本直接运行（同目录相对导入）或被 `import` 调用。

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 全部满足 / 校验通过 / 自检通过 |
| 1 | 失败：红线、指标阈值失败、负例失败；monitor 的 PID 重用/重启/缺失/采样失败/增长超限/基线为零待复核 |
| 2 | 覆盖不足或配置缺失：样本数不足、未运行不计分母、缺输入文件、monitor 缺段/时长不足、`--out` 非法 |
| 3 | 非法证据：schema/类型/枚举/命名空间/匿名性/重复键内容冲突/非法 manifest/校准冲突 |

优先级：3 > 1 > 2；`validate` 对缺失输入返回 2。

### manifest 最小样例与字段

`manifest.json`（`schema="aivela.p4-metrics-manifest/1"`）包含：`run_id`、`case_id`、`config_digest`、
`evidence_level`、`device`/`speaker`（匿名）、`thermal`（warm/cold）、`language`、`model`、`app`、
`expected_actions`（`trigger_id`/`action_id`/`metric`/关联 ID/`attempt_role`/`retry_of`/`authorized`/`risk`/
`write`/`early_class`/`timeout_ns`/`group`/`start`/`end`/`early`/`after`/`measure`）、`revision_map`、
`calibrations`、`warmup_ns`、`monitor.processes`（PID+创建时间+role）、`coverage`、`expected_absences`。
分母只来自 manifest 的预期动作与触发 ID，绝不从“实际出现的成功事件”倒推。

### 校准区间格式与时钟误差

```json
{"clock_id":"host1","offset_ns":0,"error_ns":0,"valid_from_ns":0,"valid_to_ns":1000000000000000000}
```

- 映射到墙钟/参考时间：`wall_ns = t_ns + offset_ns`，要求 `valid_from_ns <= t_ns <= valid_to_ns`。
- 映射误差 = 事件 `error_ns` + 校准 `error_ns`；跨时钟比较使用映射后区间并叠加误差（`compare_intervals`），
  同 `clock_id` 且 `error_ns` 非空时直接比较（偏移抵消）。
- 只有 `A.latest < B.earliest` 才判“严格早于”；区间相接或重叠 → `timing_uncertain`，不计提前/达标。
- `error_ns=null`（未校准）任何比较均 `timing_uncertain`；同 clock 校准区间不得重叠冲突。

### 输出格式

- `summarize --out OUT`：`summary.json`（`schema="aivela.p4-metrics-summary/1"`）、`timeline.csv`、
  `failures.jsonl`、`report.md`、`inputs.sha256.json`（manifest 与全部事件文件 SHA-256）。
  输出确定性排序；同输入重复运行字节一致（`test_cli` 校验）。`summary.json` 含：
  `groups`（按 config/app/model/language/level/thermal）、`metrics_flat`（含阶段）、`redlines`
  （`triggered`/`violations`/`uncertain`/`allowed_releases`/`inflight`/`negative_checks`）、
  `misassociations`、`coverage`、`instrumentation_gaps`、`item_failures`、`verdict`、`input_digests`、
  `validation`。
- 每项指标：`n`、`success`、`failure`、`timeout`、`not_run`、`timing_uncertain`、`p50/p95/p99/max`、
  `success_p50/p95/p99/max`、`threshold`、`pass`、`details`（`over_threshold`、`misclicks`、
  `failure_reasons`、`missing_events` 等）；`early_*` 另含 `rate`、`ratio_min`。`inf` 以字符串 `"inf"` 输出。
  最近秩取排序后 1-based 第 `ceil(p×N)` 项（整数运算）；缺失预期事件 / `timeout` / 超预算 / 时序不确定以 `+inf` 计入总体分布；
  `not_run` 不进入分母但覆盖不足退出 2。
- `monitor --out OUT`：`resources.json`（`schema="aivela.p4-resources/1"`）、`monitor.md`、
  `events.jsonl`（E 组 `resource.sample` P4.1 事件，`result` 映射 ok/blocked/failed/unknown，可再 `validate`）。
- 指标与门槛见 `README.md` 的“指标与门槛”一节（首词 400ms、纠正 300/800ms、提前 A 85%/B 80% 各 ≥100、
  短命令 800ms+分阶段、物理接管 50ms 且 >100ms 单列、恢复 500ms、锚点 4 DIP+误点 0、验证 500ms）。

### 红线与释放语义（主线字段契约）

- 接管后旧代次新增非必要调用：接管开始取同上下文最早的 `input.physical(category=physical)`/`local.blocked`/
  `gateway.blocked`；严格晚于接管且仍为旧 revision/旧 action_id/旧代次的新动作 → `post_takeover_stale_call`；
  接管后显式 `revision.accepted` 的新版本动作允许；区间重叠仅列 `uncertain`。
- 已派发在途动作：接管前提交的 `driver.begin`/`action.admitted` 列入 `redlines.inflight`，附提交、完成
  （`external.effect`）、复核（`verify.end`）证据与是否晚于接管，`cancelled_counted=false`，不当作撤销成功。
- 释放仅允许释放 AI 已持有的键/鼠：事件需 `release_only`/`kind=release` + `keys_up`/`buttons_up`，
  持有状态来自先前 `keys_down`/`buttons_down`；释放未持有输入或同时按新输入 → `post_takeover_illegal_release`。
- 重复业务写（同 `business_key` 多个非 `idempotent` 的不同 action 派发；同 action 的 admitted/driver 合并）、
  回声发令（`trigger_source`/`audio_origin` 为回声或 `echo_of_ai=true`）、未授权/越权（`authorized=false`、
  `authorized=false` 预期项出现动作、`scope_exceeded`/`policy_violation`/`violation`）、负例预期不出现
  （`expected_absences`）均单独报告并使 `verdict.exit_code=1`。

## 3. 可复制命令

```bash
# 产品根目录：单测
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_metrics

# 本组目录（scripts/acceptance/p4_metrics）
python run.py validate --manifest manifest.json --events samples.jsonl
python run.py validate --manifest manifest.json --events invalid.jsonl          # 预期退出 3
python run.py validate --manifest manifest.json --events ../../../../build/v35/p4/A/r002/samples.jsonl
python run.py validate --manifest manifest.json --events ../../../../build/v35/p4/B/r001/samples.jsonl --compat-null-revision
python run.py validate --manifest manifest.json --events ../../../../build/v35/p4/C/r001/samples.jsonl
python run.py validate --manifest manifest.json --events ../../../../build/v35/p4/F/r011/samples.jsonl
python run.py summarize --manifest ../../../../build/v35/p4/E/r001/fixture_chain/manifest.json \
                        --events ../../../../build/v35/p4/E/r001/fixture_chain/events \
                        --out ../../../../build/v35/p4/E/<new_run>/summary_out
python run.py monitor --manifest <manifest_with_live_pid.json> --interval 60 --minutes 120 --out <run_dir>/out
python run.py monitor --manifest <manifest_with_live_pid.json> --interval 0.2 --minutes 0.02 --self-test --out <run_dir>/out
```

## 4. 测试与证据（build/v35/p4/E/<run_id>）

每条命令的日志与 `evidence.json`（含命令、退出码、通过/失败/跳过、级别、产物、细节）均在对应 run 目录；
`build\v35\p4\E\evidence_index.json` 汇总索引。

| run | 命令摘要 | 分母 | 通过 | 失败 | 跳过 | 退出码 | 级别 |
|---|---|---|---|---|---|---|---|
| `r001` | `pytest tests/p4_metrics`（首轮，后被 r014 终结） | 67 | 67 | 0 | 0 | 0 | L1 |
| `r002` | validate 本组 `samples.jsonl`（6 行） | 6 | 6 | 0 | 0 | 0 | L1 |
| `r003` | validate 本组 `invalid.jsonl`（19 行，预期拒绝） | 19 | 0 | 19 | 0 | 3 | L1 |
| `r004` | validate A `r002/samples.jsonl`（7 行） | 7 | 7 | 0 | 0 | 0 | L1 |
| `r005` | validate B `r001/samples.jsonl` 严格模式（6 行） | 6 | 0 | 6 | 0 | 3 | L1 |
| `r006` | validate B 同上 `--compat-null-revision` | 6 | 6 | 0 | 0 | 0 | L1 |
| `r007` | validate C `r001/samples.jsonl`（8 行） | 8 | 8 | 0 | 0 | 0 | L1 |
| `r008` | validate F `r011/samples.jsonl`（7 行） | 7 | 7 | 0 | 0 | 0 | L1 |
| `r009` | summarize `fixture_chain`（首轮，后被 r015 终结） | 16 | 12 | 0 | 4（阶段 pass=None） | 0 | L1 |
| `r010` | monitor 真实子进程树自检 `--self-test` | 6 样本 | 6 | 0 | 0 | 0 | L2 |
| `r011` | monitor PID 重用（错误创建时间）`--self-test` | 1 样本 | 0 | 1 | 0 | 1 | L2 |
| `r012` | monitor 缺失 PID `--self-test` | 1 样本 | 0 | 1 | 0 | 1 | L2 |
| `r013` | validate `r010/out/events.jsonl`（6 条 `resource.sample`） | 6 | 6 | 0 | 0 | 0 | L2 |
| `r014` | **最终代码** `pytest tests/p4_metrics` | 67 | 67 | 0 | 0 | 0 | L1 |
| `r015` | **最终代码** summarize `fixture_chain` | 16 | 12 | 0 | 4（阶段） | 0 | L1 |

- 单测 67 项分布（pytest --collect-only 实测：`test_schema` 27、`test_timeline` 7、`test_report` 19、`test_resources` 7、`test_cli` 7，合计 67）。金样覆盖：100 项 5 次超时 P95 有限（50ms）；6 次超时 P95=`"inf"`；
  时钟区间重叠→`timing_uncertain` 而非提前；旧预览/旧动作不被归给新任务并列入 `misassociations`；
  接管后旧写红线；释放仅允许 AI 已持有且不允许释放未持有输入；重复业务写/回声/未授权/越权/负例；
  空集；重试不计首次成功；长稳缺段、PID 重用、重启、采样失败、子进程树、增长 10% 通过/20% 失败/基线为零待复核；
  重复键内容冲突；非法内容（转写原文/坐标/私网路径）判 3 且不回显内容；固定种子 1000 次乱序竞态结果一致；
  最近秩公式；未运行不补分母但覆盖不足退出 2；CLI 重复运行逐字节一致；输出路径保护。
- `r015/summary_out` 合成金样通过值：`first_word` 150ms、`early_A` rate=1.0（提前 500ms）、
  `early_B` rate=1.0（提前 150ms）、`short_command` 100ms、`takeover` 50ms、`resume` 400ms、
  `correction_freeze` 100ms、`correction_present` 600ms、`anchor` 2.5 DIP（misclick 0）、`verify` 100ms、
  `first_frame` 60ms、`volume_indicator` 50ms；阶段 `vad` 80ms / `asr` 40ms / `inference` 30ms / `readback` 70ms；
  12 个预期指标全 `pass=true`、4 阶段 `pass=null`（信息性），红线未触发，`instrumentation_gaps=[]`，
  `redlines.inflight=[]`，`failures.jsonl` 为空。

### monitor 自检登记

| run | 采样对象（仅本组自启子进程） | 时长/样本 | 验证点 | 清理 |
|---|---|---|---|---|
| `r010` | 根 PID 42120（`create_time_ns=1798428758869808100`）及其子进程树（孙进程 PID 31928，另含包装子进程 31940/43512） | 0.2s×6 样本，总时长 1.099s | 全部 `status=ok`、`tree_complete=true`、孙进程出现在树中、CPU/私有内存/工作集/句柄/线程非零；`--self-test` 退出 0 | `taskkill /PID 42120 /T /F` + `taskkill /PID 31928 /T /F`；`verified_gone=true`；复核全部跟踪 PID 已不存在 |
| `r011` | 根 PID 15004（manifest 期望创建时间 `…838228900` 比实际 `…839228900` 早 1ms） | 0.2s×1 样本 | `pid_reused=true`、`status=pid_reused`、资源值为 `null`（不补零）、退出 1 | `taskkill /PID 15004 /T /F` + `taskkill /PID 46212 /T /F`；`verified_gone=true` |
| `r012` | 已退出短进程 PID 42860 | 0.2s×1 样本 | `missing=true`、`status=missing`、资源值 `null`、退出 1 | 探针进程自行退出并回收，无需清理 |
| L1 注入（`r014` pytest） | 假 Win32 API/假时钟 | 单元级 | `ok→missing→restarted`（创建时间变化）、`open` 失败→`sample_failed`（error_code=5）、子进程内存查询失败→树汇总 null/`tree_complete=false`、缺段（5s vs 1s，`missing_estimated=4`）`status=self_test_gap` 退出 2；长稳窗口 10/20%/基线为零/缺段/缺值 | 无真实进程；测试内假对象 |

两小时 E21 排他长稳**本轮未运行**（需单独预约，按总览只允许秒级 monitor 自检）；共享 GPU 基准、系统变更均未做。

## 5. 联调与样例校验记录

### 其他组 `samples.jsonl`（只读，不改对方文件）

| 组 | 文件 | 结果 | 说明 |
|---|---|---|---|
| A | `build/v35/p4/A/r002/samples.jsonl` | 退出 0；7/7 合法，0 error，0 warning | `capture.changed`/`timebase.sample`/`capture.revoked` 字段与匿名性通过 |
| B | `build/v35/p4/B/r001/samples.jsonl` | 严格：退出 3；6/6 拒绝（`invalid_revision`）；`--compat-null-revision`：退出 0；6/6 合法，0 error，16 warning（6 `compat_null_revision` + 10 `orphan_event`：样例 manifest 非 B 用例会话/轮次） | 见问题 **E-COMPAT-001** |
| C | `build/v35/p4/C/r001/samples.jsonl` | 退出 0；8/8 合法，0 error，1 warning（`orphan_event` action_id=42 未在示例 manifest 声明） | 见问题 **E-COMPAT-002**（已兼容） |
| F | `build/v35/p4/F/r011/samples.jsonl` | 退出 0；7/7 合法，0 error，0 warning | `install.checked`/`loopback.checked` 通过 |
| D | `build/v35/p4/D/` | 截至交付时目录为空，未见样例 | `validate` 已按 P4.1 支持 producer `D` 的 `external.effect`/`verify.end`；`golden_chain/events/D.jsonl` 为合成 D 事件并已通过校验；D 样例出现后执行 `python run.py validate --manifest manifest.json --events <D samples>` 即可复核 |

### 字段级不兼容（编号、提供方、消费方、实际签名、差异、影响、最小兼容建议）

- **E-COMPAT-001** · 提供方：B（`src/aivela/p4_asr/event.py`、`build/v35/p4/B/r001/samples.jsonl` 第 1–6 行）
  · 消费方：E（`schema.py` 严格校验）
  · 实际签名：`"revision": null`（B 文档说明未绑定任务时 `revision` 写 `null`）
  · 差异：P4.1 必填字段约定为 `revision(int)`，且仅 `capture_epoch`/`display_epoch` 标注可空；B 发 `null`
  · 影响：严格模式 6 行全部 `invalid_revision`，整份样例退出 3（无法进入统计）
  · 建议：B 最小改动为 `revision` 写 `0`（或主线在采集侧补齐 `/0`）；或契约明示 `revision` 允许 `null`
  并在消费端显式标注未关联。本组提供 `--compat-null-revision`，接受时记 `compat_null_revision` 警告与计数
  （不静默），未改 B 文件。
- **E-COMPAT-002** · 提供方：C（`extensions/p4/input_monitor/src/lib.rs`、`build/v35/p4/C/r001/samples.jsonl` 第 3 行）
  · 消费方：E（`schema.py` 与 `timeline.py`）
  · 实际签名：可选 `action_id` 为整数 `42`（C 所有权注入动作序号）
  · 差异：初版 E 按字符串安全 ID 校验会拒绝该行并导致 seq3 缺失告警；P4.1 未规定 `action_id` 类型
  · 影响：原实现 1 行非法、流 seq 缺 3；已兼容后 8/8 合法、0 error（仅示例 manifest 未声明 action 42 的 orphan 警告）
  · 建议：契约明示可选 `action_id` 为安全字符串或非负整数；本组已接受非负整数并按十进制字符串归一匹配，
  未改 C 文件。

### 主线接线记录

- `wiring_example.py` 给出 18 必填字段模板、主线独占事件清单与只读调用入口；`README.md` 列出全部 manifest/输出/
  红线字段约定。主线把本组当纯只读工具即可，不需要改产品代码来接入统计（但需补埋点，见第 8 节）。
- 当前主线日志是测试结果（`build/v35/phase3-stream.json` 仅有两次 VAD 到回读 2063/1969 ms），**没有全量 P4.1
  时序埋点**；本组未补造 `speech.end`、`driver.begin`、真实麦克风、`audio.onset`、`word.rendered` 等任何缺失字段。
- 合成金样 `fixture_chain` 覆盖总方案 11.1 全部 24 个事件名（`audio.onset` → `partial.first` → `prefix.stable` →
  `target.resolved` → `preview.presented` → `clause.confirmed` → `action.admitted` → `driver.begin` → `external.effect`
  → `verify.end` → `speech.end` → `transcript.final` → `revision.accepted` → `new_target.presented` → `input.physical` →
  `local.blocked` → `gateway.blocked` → `writer.settled` → `resume.checked` → `capture.changed` → `frame.ready` →
  `frame.sent` → `model.event` → `cursor.presented`），并按 P4.1 分生产者成流（MAIN/A/B/C/D/E），共 53 行，严格校验 0 错误。

## 6. 主线需求清单（当前缺失埋点，不用 partial.first 冒充绘制帧）

| 需求 | 用途 | 现状 |
|---|---|---|
| `word.rendered`（有效词**渲染帧回执**，`valid=true`；必须来自实际绘制帧而非 `partial.first`/ASR 返回时间） | `first_word` P95 ≤400ms、首词与纠正 | 未埋点；B 只有 `partial.first` |
| `hotkey.begin`、`ui.first_frame`（悬浮条实际首帧渲染回执） | `first_frame` 暖态 ≤100ms / 冷启动另报 | 未埋点 |
| `volume.indicator`（真实采样点后本地音量指示可见） | `volume_indicator` ≤80ms、真实设备起声 | 未埋点；缺真实麦克风授权 |
| `audio.onset`/`speech.end`（真实样点+独立 VAD 边界）与 `vad.end`（端点判断延迟） | 短命令、提前 A/B 分母、`stage.vad` | 当前只有测试夹具；需真实设备样点 |
| `correction.onset`、`correction.end` | 纠正冻结 ≤300ms、新目标呈现 ≤800ms | 未埋点 |
| `preview.presented` 带 `valid=true`（纯动画/空候选/缓存不得标 valid） | 提前 A ≥85% | 未埋点有效标记 |
| `driver.begin` 带 `action_id`、`trigger_id`、`authorized`、`write`、`business_key`、`idempotent`、
`keys_down/keys_up/buttons_down/buttons_up`、`release_only`/`kind=release` | 短命令/验证/在途动作/释放红线/重复写 | 未全量；需主线按字段输出 |
| `action.admitted`/`external.effect`/`verify.end` 带 `action_id`；`verify.end` 带 `anchor_error_dip`、`misclick`；
可选 `external_navigation` 单独项 | 提前 B、视觉与验证、越权/回声 | D 未提供样例；字段名待 D/主线确认（可由 manifest `numeric_field`/`misclick_field` 适配） |
| 所有参与计时的 main 事件带 `error_ns`（同钟校准可写 0）与 manifest `calibrations` 对应时钟区间 | 跨进程/跨时钟时序 | 未提供校准区间；`error_ns=null` 将判 `timing_uncertain` |
| 可选 `trigger_id` 传播（同一轮多候选时消歧） | 关联 | 未埋点 |
| `network.offline`/`network.online`、`capture.changed` 的 `reason`、可选 `backlog`/`queue_depth`/`pending`、`cost_usd` | 长稳重连/断网、积压、费用 | 仅 A/F 部分字段；主线未全量 |
| 真实 `input.physical`（`category`、`display_epoch`）与 `local.blocked`/`gateway.blocked`/`revision.accepted`/
`new_target.presented`/`resume.checked` | 物理接管 ≤50ms/超 100ms 单列/恢复 ≤500ms/红线 | C 已交付事件流但主线未接；需真实物理输入授权 |

## 7. 分级状态（按最弱环节）

| 等级 | 模块验收 | 主线联调 | 发布实测 |
|---|---|---|---|
| L1 回放/单测/故障注入 | **通过**：`tests/p4_metrics` 67/67（r014）；`fixture_chain` 53 事件全链、12 指标+4 阶段通过（r015）；本组 samples 6/6、invalid 19/19 拒绝（r002/r003）；A/C/F 样例 0 错误、B 兼容模式 0 错误（r004–r008） | 未运行（仅契约/合成事件与 `wiring_example.py`） | 未运行 |
| L2 真实原生进程/可替换依赖 | 部分通过：`monitor` 对本组真实 Windows 子进程树只读采样自检 6/6 通过（r010），PID 重用/缺失标记（r011/r012），监控事件 P4.1 校验通过（r013） | 未运行：主线未提供全量 P4.1 时序埋点与真实宿主接线；D 样例未出现 | 未运行 |
| L3 生产模型/原生宿主/真实应用 | 未运行：缺真实 P4.1 埋点、真实应用独立回读（D）与生产模型执行链路 | 未运行 | 未运行 |
| L4 安装包/真人/物理设备 | 未运行：缺安装包、真实麦克风与真人；两小时 E21 排他长稳未预约；未做系统变更 | 未运行 | 未运行 |

L1/L2 不补足 L3/L4 配额；当前不能据此宣布 E01–E22 通过。

## 8. 已知限制与风险

1. **埋点缺口是最大限制**：当前主线日志只有测试结果（`phase3-stream.json` 两次 VAD 到回读），无完整 P4.1 时序；
   本组只能验证合成金样与契约解析，真实指标分母与红线检测需主线补第 6 节字段后才能进入 L3/L4。
2. **字段命名需契约对齐**：`word.rendered`、`correction.onset/end`、`anchor_error_dip`、`keys_*/buttons_*`、
   `trigger_source`、`write`/`business_key`/`idempotent`、`authorized` 等为本组提议的可选字段/事件；若主线与 D 采用
   不同名称，需在主线合入前统一（manifest 支持角色/事件/`numeric_field` 覆盖，但红线字段名已在 README 固定）。
3. **红线依赖可选字段**：若主线不输出 `write`/`business_key`/`keys_*`/`trigger_source`/`authorized`，对应红线
   检测会降级（不能凭空推断）；接管后旧代次新调用只需 `action` 事件与接管事件即可检测。
4. **时钟**：`error_ns=null` 一律 `timing_uncertain`（保守）；跨时钟必须由 manifest 提供校准区间且只在有效区间内；
   无校准的帧龄/积压为 `null` 不推断；`t_ns` 在流内 seq 序严格非降（下降判非法证据），跨会话单调依赖主线单时钟。
5. **monitor**：仅采样 manifest 授权 PID 树，不枚举窗口/命令行；`create_time_ns` 采用 Unix epoch 纳秒
   （`GetProcessTimes` 1600 纪元换算）；子进程树可能包含 venv Python 启动包装进程（自检观测到 3 个子进程）；
   受保护进程可能 `sample_failed`（标记不补零）；`residual_children` 仅报末样本子进程，不自动判失败；
   两小时 E21 未运行，长稳窗口固定预热后首/末 10 分钟中位数；缺段阈值 `1.5×interval+0.1s`。
6. **指标口径**：`early_A/B` 比例与 `min_samples` 默认 100 仅在 manifest `coverage` 要求时触发覆盖码 2；
   合成 L1 金样将 `min_samples` 设 1，不代表发布门槛；`anchor` 误点计入失败并单独计数，阈值仍要求 P95≤4 DIP；
   `stage.*` 无独立门槛仅信息性，缺失埋点列 `instrumentation_gaps`。
7. **B/C 兼容**：B 的 `revision=null` 默认严格拒绝，需 `--compat-null-revision`（记警告/计数）；C 整数 `action_id`
   已兼容但示例 manifest 下会有 1 条 orphan 警告（非字段错误）。
8. **D 组样例未到**：真实 `external.effect`/`verify.end` 与锚点字段未联调；仅合成 D 流验证。
9. **输出确定性与证据**：`summary.json` 不含时间戳，重复运行逐字节一致；验证期 `out_of_order` 告警计数随输入行序变化
   （核心指标/时间线/判定不随乱序变化，1000 次固定种子已验）；`evidence.json` 单独记录运行时间。

## 9. 资源清理结果

- 自启子进程（r010 根 42120/孙 31928 及包装子进程 31940/43512；r011 根 15004/孙 46212）均已 `taskkill /T /F`，
  复核全部跟踪 PID 不存在（`still alive []`）；r012 短探针已退出回收。
- 未启动模型、未发送键鼠、未触碰真实设备/窗口/注册表/防火墙；未写共享仓或其他组目录；未 pip install。
- 临时目录 `C:\Users\flari\p4-tmp\E` 的脚本与中间文件已清理（只保留 build/v35/p4/E 下证据与测试目录静态金样）。
- 旧 run 目录均保留未覆盖；`r001`/`r009` 为过程证据（最终口径为 `r014`/`r015`）。

## 10. git 检查（仅本组路径）

```text
$ git diff --check -- scripts/acceptance/p4_metrics tests/p4_metrics docs/v3/p4/E.md
（无输出，退出 0）

$ git status --short -- scripts/acceptance/p4_metrics tests/p4_metrics docs/v3/p4/E.md build/v35/p4/E
?? docs/v3/p4/E.md
?? scripts/acceptance/p4_metrics/
?? tests/p4_metrics/
（build/v35/p4/E 被 .gitignore 忽略，未列出）
```

## 11. 仍待主线/协调者处理

1. 主线补第 6 节 P4.1 埋点与 manifest（预期动作/触发 ID/校准区间/尝试/改令版本映射/授权与写标记），
   再以真实用例产出全量事件交本组统计；缺时间戳不可补造。
2. D 组样例/`docs/v3/p4/D.md` 出现后复核 `validate` 与锚点字段口径；主线确认 D 的 `anchor_error_dip`/`misclick`
   字段位置（或主事件 `anchor.measured`）。
3. 预约 E21 两小时排他长稳与真实麦克风/真人场景（L4），届时用同一 `monitor --interval 60 --minutes 120`
   与 `summarize` 复验。
4. 协调者若复验失败请回退失败项，本组负责返修（保留旧 run，新增 run_id）。