# V3.5 第四阶段 · B 组交付记录：本地流式中文识别与取消语义（P4.1）

本组负责人：子 Agent B（`local_asr`）。只写 `src/aivela/p4_asr/`、`tests/p4_asr/`、`docs/v3/p4/B.md` 与 `build/v35/p4/B/rNNN/`；未改主线、共享仓、`pyproject.toml`、`tests/test_v3_audio_streaming.py` 等任何白名单外文件。仅提供文字假设与状态，不做 VAD/意图/权限/动作决策，不发起改令、批准、接管恢复或模型网络请求。

## 1. 基线与现场

| 项 | 值 |
|---|---|
| 产品仓 | `D:\aivela\aivela` · 分支 `dev` · HEAD `535da4eff417b239172b31f3a68494fb5857804b`（535da4e，含主线未提交/未跟踪成果，B 未触碰） |
| 共享仓（只读） | `D:\aivela\freefall-windows` · 分支 `dev` · HEAD `a0d3ecc66e9a525ed89c8baeda38365a531bc8a3`（a0d3ecc），B 未修改 |
| 白名单初始状态 | `src/aivela/p4_asr/`、`tests/p4_asr/` 启动时均不存在；`docs/v3/p4/` 仅有协调者 `COORDINATION.md`；`build/v35/p4/` 仅有 `main/`、`coordinator/`、`F/`。无在制文件冲突，未覆盖任何原件 |
| 依赖文件摘要（sha256 前 16 位，只读基线） | `pyproject.toml` `f7b44e13220ceaa5`；`src/freefall/audio/streaming.py` `ba3bbfcd3b6d7d78`；`src/freefall/audio/utterance.py` `bcc44df1e6761849`；`src/freefall/audio/sources.py` `344b72bd82e5f955`；`src/freefall/audio/vad.py` `11b63819642f8215`；`src/aivela/integration/clause_gate.py` `25d8ee65ff7e6bcf`；`src/aivela/integration/live_capture.py` `4851b8d15f8eb538`；`docs/v3/V3.5_MAINLINE_04.md` `64ecee90d0dbc8f2` |
| Python 环境 | 项目 venv `D:\aivela\aivela\.venv`，Python 3.12.10，pytest 9.2.0，可 `import aivela / freefall`（editable `.pth` 指向 `src`）；**无** `sherpa_onnx`、`numpy`、`onnxruntime`、`openpyxl`、`psutil`、`playwright`、`silero_vad`、`sounddevice` |
| 真实模型/运行时 | **不可用**。只读核实：`D:\aivela\.venv` 不存在；`D:\tools\sherpa-onnx` 不存在；`D:\aivela\aivela\resources\asr`、`D:\aivela\aivela\models` 不存在；`%LOCALAPPDATA%/Programs/Aivela-R1-Qualification` 仅含 numpy 与 onnxruntime（`brain/python/Lib/site-packages`），无 `sherpa_onnx`、深度 ≤4 内无 `*.onnx` / `tokens.txt`；相关环境变量（`AIVELA_SHERPA_MODEL_DIR` / `FREEFALL_SHERPA_MODEL_DIR`）未设置。未静默下载、未安装、未切云端 |
| HEAD 变更 | 无（无 commit / add / stash 等；git 仅执行只读命令） |

## 2. 交付物（白名单内）

**实现** `src/aivela/p4_asr/`
- `adapter.py`：`AsrConfig`、`AsrEngine`、`AsrStream`、`EventSink`、异常（`AsrRejected` / `AsrFailed` / `AsrTimeout` / `AsrUnavailable`）、`postprocess` / `protected_tokens` / `has_valid_word` / `event_code`。
- `decoder.py`：`Decoder` / `DecoderStream` 协议、`SherpaDecoder` / `SherpaStream`（**自行绑定** `sherpa_onnx.OnlineRecognizer.from_transducer`，缺依赖/权重抛 `DecoderUnavailable`；带 SHA-256 校验选项）、`ContractDecoder` / `ContractStream` / `DoubleScript`（测试替身，`is_double=True`）、`probe_capabilities()`（只读探测）。
- `pool.py`：`DecodePool`（有界排队、预览合并、final 优先且不被预览挤掉、每流串行、工作线程、取消/撤权后晚返回结果丢弃、关闭有界等待）。
- `benchmark.py`：`python -B -m aivela.p4_asr.benchmark --capabilities / --synth-out / --replay`（raw PCM 24 kHz 诊断：累计字节、样点、采样区间、断帧/回绕/乱序/迟到；指标缺引擎一律 `unavailable`）。
- `wiring_example.py`：主线调用形状示例（`CumulativeTurnHost`、`FrameAccumulator`、`frames_to_previews`、`run_push`、`clause_gate_segment`、`demo`）。
- `README.md`：接线示例、模式互斥、降级与释放顺序、`confirmed_segment` 的 isinstance 耦合点、依赖清单。
- `__init__.py`：公开导出。

**测试与工具** `tests/p4_asr/`
- `p4_asr_samples.py`（合成 PCM 生成器与场景表：无声/噪声/短句/长句/金额同音/日期/英中混说/说到一半撤回/否定词/把停止写进去/改为一万不一千/识别失败等，固定种子）。
- `conftest.py`、`test_p4_asr_adapter.py`、`test_p4_asr_pool.py`、`test_p4_asr_decoder.py`、`test_p4_asr_text.py`、`test_p4_asr_events.py`、`test_p4_asr_benchmark.py`、`test_p4_asr_wiring.py`。
- `run_evidence.py`：一次生成 `build/v35/p4/B/rNNN/` 全部证据（协议见第 6 节）。

**证据** `build/v35/p4/B/r001/`（git 忽略）：运行日志、`evidence.json`、`benchmark_capabilities.json`、`replay_synth.raw`、两份帧侧车、三份 `--replay` 报告与 `events.jsonl`、`samples.jsonl`、`invalid.jsonl`、`wiring_example.log`。

## 3. 接口（P4.1）与主线兼容

契约版本 P4.1（事件 `schema="p4.1"`、`producer="B"`）。签名与主线调用形状一致（`live_capture.py: Capture.begin_turn` 同步调用 `asr.open(...)`；`preview_local` / `transcribe_local` 为 awaitable）：

```python
await engine.warmup(config)                                 # 幂等；缺依赖抛 AsrUnavailable，永不下载
stream = engine.open(session_id, turn_id, capture_epoch)    # 同步，每轮新流；turn_id 即 utterance_id
await stream.push(seq, pcm20)                               # 可选真增量（480 样点/960 字节，u32 seq 可回绕）
await stream.preview_local(cumulative_pcm)                  # 累计模式 -> str
await stream.transcribe_local(utterance_pcm)                # 完整一段 -> str；同字节幂等；每轮有效 final 至多一份
await stream.cancel(reason)                                 # 仅撤回时；幂等；取消后仍可 close
await stream.close()                                        # 总是调用（finally）；幂等
await engine.close()                                        # 幂等
stream.confirmed_segment()                                  # 同步；返回 clause_gate.Segment 或 None
engine.revoke(reason, capture_epoch=...)                    # 线程安全；撤权后受影响流输出 0
stream.bind(task_id=..., attempt_id=..., revision=..., display_epoch=...)  # 可选，仅宿主显式提供
```

关键语义（均有定向用例，见第 6 节）：
- **累计前缀**：逐字节核对已接受前缀，只送新增样本；重复相同前缀不重解码也不重喂；截断/变化时预览抛 `AsrRejected(prefix_mismatch)` 且不改状态，final 在新建流从头解码完整输入（`diagnostics()["rebuilds"]==1`），不拼接。
- **模式互斥**：每轮首个输入决定 `push` 或累计，混用抛 `AsrRejected(mode_conflict)`，防止双喂。
- **push 连续性**：帧长 960 字节、`seq` 连续（`0xffffffff -> 0` 视为连续）；断帧抛 `AsrRejected(frame_gap)` 并置流 `broken`，此后一切调用（含旧 final）拒绝。
- **final 语义**：并发/重复相同字节幂等（一次 `finish()`，一次事件）；不同字节抛 `final_conflict`；不直接复用 partial；静音（输入不可听）→ `""` 且 `code="silence"`、不解码；有声音无文字 → `""` 且 `code="no_text"`；解码器异常 → `AsrFailed`（绝不返回 `""`）。
- **取消/撤权**：`cancel`、`close`、`revoke` 后不再输出文字；线程池晚返回结果丢弃且不触发 done 钩子；`cancel` 后 `close` 安全且可重复；被撤回/中断/断流后尝试的 final 在诊断事件中记为 `result="blocked", delivered=false`。
- **文本保护**：`postprocess` 仅去除非语音噪声标签并折叠空白；否定、数字（一万/10000 不互转）、修正词、单位、指代、大小写、标点原样保留；若处理会丢失受保护词或超 4000 字符，抛 `AsrFailed(text_protection / text_too_long)`，绝不截断。用户词表只接受宿主/用户提供的 `hotwords_file`，不从工作表答案生成。
- **`confirmed_segment()` 耦合点**：只读延迟导入 `aivela.integration.clause_gate.Segment` 构造，满足 `ClauseGate.consider` 的 `isinstance(part, Segment)` 及 `uid/stable/boundary/int/0 <= start < end < len(pcm)//2` 全部条件（测试中含“结构相同但非该类”的反例）。**当前 sherpa 绑定未暴露/核实 token 时间戳，`confirmed_span()` 返回 `None`，故 `confirmed_segment()` 恒为 `None`，主线 B 类受限子句保持关闭**；请主线评审此耦合（字段名、模块路径若要变请通知 B）。
- **诊断事件**：仅 `partial.first` 与 `transcript.final`；18 个必填字段齐全，`seq` 从 1 起每流递增，唯一键 `(run_id, "B", seq)`；附加字段只允许短 ASCII 码（`[A-Za-z0-9_.:-]{0,64}`），非 ASCII 文本、路径、换行一律拒绝写入，因此事件不含转写原文/音频/令牌/用户名/私有路径；**`revision` 为必填整数**：未显式绑定（或 `stream.bind(revision=None)`）时输出 `0`，`stream.bind(revision=N)` 输出 N，未绑定不推测 `task_id/attempt_id/display_epoch`（保持 `null`）。**E-COMPAT-001（已修复）**：初版未绑定 `revision` 输出 `null`，与 00-并行总览“必填字段 `revision(int)`（仅 `capture_epoch`/`display_epoch` 可 null）”不符；现已按协调者最小修复要求改为默认整数 `0`，显式绑定仍输出 N，其余可为 null 字段不变；相关单测（`tests/p4_asr/test_p4_asr_events.py`）已更新，`build/v35/p4/B/r001/samples.jsonl` 已重新生成（6 行 `revision` 均为 `0`），E 严格校验通过。

## 4. 本机依赖与模型核实（只读）

- 运行时包：`importlib.util.find_spec` 结果为 `sherpa_onnx=None`、`numpy=None`、`onnxruntime=None`、`psutil=None`；`aivela`/`freefall` 可导入，`pytest 9.2.0`。
- 模型权重：`discover_sherpa_model()` 返回 `None`；候选目录见第 1 节表，均不存在。
- 历史记录（只读引用，非本机现状）：`docs/v3/reuse-manifest.md` 记录 sherpa-onnx `2.0.4`（Apache-2.0）；`docs/v3/runs/v3-sherpa-replay-2026-12-24.json` 记录模型 `csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20` 四个文件的 SHA-256。
- 结论：真实引擎在 `probe_capabilities()` 中如实报告 `available=false, reason="unavailable", missing=["sherpa_onnx","model"]`；`--capabilities --strict` 与无引擎 `--replay` 均按约定以退出码 3 返回 `unavailable`，不编造 CER/时延/内存/实时率。

## 5. 可复制命令（从产品根目录 `D:\aivela\aivela`）

```powershell
# 本组全量用例（连跑 3 遍核对稳定性）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_asr

# 主线既有测试（不改动，如实记录）
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_v3_audio_streaming.py
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_v3_sherpa_asr.py

# 能力探测（只读；--strict 时缺引擎退出码 3）
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --capabilities
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --capabilities --strict

# 合成 PCM 与 A/B 联调用 raw 流诊断（--seq 每行 seq[,t_ns]）
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --synth-out build/v35/p4/B/r001/replay_synth.raw --synth-seconds 6
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --replay build/v35/p4/B/r001/replay_synth.raw --seq build/v35/p4/B/r001/replay_synth_seq.txt --out build/v35/p4/B/r001/replay_noengine --run-id b-r001-replay-noengine
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --replay <A组的24k PCM16LE raw> --seq <帧侧车或省略> --out <dir> --run-id b-ab-joint

# 契约替身（仅合成/L1；显式开启）
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --replay build/v35/p4/B/r001/replay_synth.raw --seq build/v35/p4/B/r001/replay_synth_seq.txt --out build/v35/p4/B/r001/replay_double --allow-double --run-id b-r001-replay-double

# 离线接线演示（合成 PCM + 替身）
.venv/Scripts/python.exe -B -m aivela.p4_asr.wiring_example

# 一键重新生成下一份证据目录（rNNN 自动递增，不覆盖旧 run）
.venv/Scripts/python.exe -B tests/p4_asr/run_evidence.py
# 显式重新生成指定 run（仅本组工具自建的 rNNN，需显式 --overwrite）
.venv/Scripts/python.exe -B tests/p4_asr/run_evidence.py --run-id r001 --overwrite
```

## 6. 样本、分母与结果（证据 `build/v35/p4/B/r001/`）

### 6.1 测试命令（分母 = passed + failed + skipped + errors）

| 命令 | 分母 | 通过 | 失败 | 跳过 | 退出码 | 日志 |
|---|---|---|---|---|---|---|
| `pytest ... tests/p4_asr` 第 1 遍 | 129 | 129 | 0 | 0 | 0 | `pytest_p4_asr_1.log` |
| `pytest ... tests/p4_asr` 第 2 遍 | 129 | 129 | 0 | 0 | 0 | `pytest_p4_asr_2.log` |
| `pytest ... tests/p4_asr` 第 3 遍 | 129 | 129 | 0 | 0 | 0 | `pytest_p4_asr_3.log` |
| `pytest ... tests/test_v3_audio_streaming.py` | 8 | 8 | 0 | 0 | 0 | `pytest_v3_audio_streaming.log` |
| `pytest ... tests/test_v3_sherpa_asr.py` | 4 | 0 | 0 | 4 | 0 | `pytest_v3_sherpa_asr.log`（预期 skip：无 sherpa_onnx 与模型，模块级 `skipif`） |

`tests/p4_asr` 用例分布（共 129 项，`pytest --collect-only` 实测）：`test_p4_asr_adapter.py` 43、`test_p4_asr_text.py` 30、`test_p4_asr_decoder.py` 14、`test_p4_asr_benchmark.py` 14、`test_p4_asr_wiring.py` 11、`test_p4_asr_pool.py` 9、`test_p4_asr_events.py` 8（含 E-COMPAT-001 新增的 `test_emit_revision_is_always_a_non_negative_int`）。三遍通过数一致（129/129/129），无抖动。

基准（`--capabilities`，退出码 0）：`available=false, reason="unavailable", missing=["sherpa_onnx","model"]`；`--capabilities --strict` 退出码 3；`benchmark_replay_noengine` 退出码 3；`benchmark_replay_double` 退出码 0；`wiring_example` 退出码 0。

### 6.2 样本与分母（覆盖专项清单）

- 合成场景（`tests/p4_asr/p4_asr_samples.py`，固定种子、24 kHz 单声道 PCM16LE）：无声 800 ms、噪声 900 ms、短句 600 ms、长句 4200 ms、金额同音“九五/一九五”、日期“二零二六年十二月二十八号…”、英中混说“打开 Excel…Sheet1 的 B 列 sort 一下”、说到一半撤回（partial 检查点“打开空白测试应用”→“不对，别打开空白测试应用”）、否定负例“别继续”“把停止写进去”“改为一万，不，一千”“不是华东，是华南”、识别失败（finish 抛错）。另外用例中另构造：双讲/并发双流（两 session 同名 turn 并发解码互不串台）、重复前缀（5 次相同累计只解码 1 次）、隔轮污染（上一轮流在解码时取消并开新流，旧结果丢弃且新流只收到本轮 PCM）、取消、乱序（截断/改首字节前缀拒绝）、断帧（push seq 缺口、帧长错、seq 越界）、设备撤权（三处：transcribe 中 revoke、跨线程 revoke、撤权后同 epoch 不能 open）、阻塞解码（线程 Event 阻塞 + 取消后丢弃）、断流后旧 final 不可交付（close 中断在途 final）、每轮有效 final 至多一份（并发两次 final + 第三次重复 + 不同字节 `final_conflict`）、识别失败不冒充静音（`failed` 事件 + `final_count==0`）、无后台积压（12 轮流后 pool `pending=inflight=worker_alive=slots=0` 且 `closed=true`）、输入长度与采样区间核对（`sample_start=0, sample_end=len(pcm)//2, accepted_bytes/input_bytes`）。
- 文本保护与 CER：13 条否定/数字/修正负例逐字符原样返回；数字不归一、大小写保留、标签剥离；会丢受保护词与超长均拒绝；CER 用 Levenshtein 拆分 S/D/I，`(S+D+I)/参考归一化字符数`（归一化规则：NFKC + casefold，移除 Unicode 类别 P/Z/S/M，中文数字不转换，空参考不入分母），聚合为 S/D/I 求和 / 参考字符数求和，另有否定/数字保留率多重集与 P95 排序第 `ceil(0.95N)` 定义测试。
- `samples.jsonl`（6 条，`run_id=b-r001-samples`，全部 18 必填字段齐全、`seq` 1..6）：3 条 `result="ok"`（u01 `partial.first`、u01 `transcript.final`、u04 迟到后重取 final）+ 3 条非 ok（u02 `failed`/`scripted_failure`、u03 `blocked`/`capture.revoked`/`delivered=false`、u04 `timeout`）；`level=L1`、`source=synthetic`，无原文；**6 行 `revision` 均为整数 `0`**（E-COMPAT-001 修复后版本），`task_id`/`attempt_id`/`display_epoch` 仍为 `null`，`capture_epoch` 为 1 或 2。
- `invalid.jsonl`（27 条，全部经代码实际触发拒绝后写入）：11 条 P4.1 事件级（result 非法、覆盖保留字段 seq、转写原文泄漏、私有路径泄漏、自由文本附加字段、run_id/level/source/error_ns/clock_id 非法、同文件二次追加 `FileExistsError`）+ 16 条适配器输入级（奇数长度、非 bytes、超 960000 字节预算、session/capture_epoch 身份不符、累计后 push 模式冲突、push 帧长错、seq 越界、push 断帧→broken→旧 final 拒绝、前缀截断、重复 open turn、已撤权 epoch 建流、cancel 后 final、不同字节 final 冲突、push 模式 final 与已 push 帧不符）。每条含 `case/kind/invalid_sample/expected/rejected/error_type/code/reason`。
- `--replay` 回放样本：`replay_synth.raw` = 288000 字节 = 144000 样点 = 6000 ms = 300 帧（960 字节/帧），主 VAD 切出 2 句；`replay_synth_seq.txt`（起始 `0xFFFFFF6A`，第 150 帧 u32 回绕一次）诊断：`broken=0, missing=0, wraparounds=1, out_of_order=0, late=0, clock_backwards=0`；`replay_synth_broken_seq.txt`（第 40 帧缺 2 帧、第 80 帧迟到 80 ms、第 120 帧时钟倒退 5 ms、第 151 帧重复乱序）诊断：`broken=1, missing=2, wraparounds=1, out_of_order=1, late=1, clock_backwards=1`，`discontinuities` 定位到 sample 19200/38400/72480。
- 替身回放 `replay_double/report.json`：`level=L1`、`engine.is_double=true`、`source=synthetic`、2 句、`pool_after_close` 全 0 且 `worker_alive=0`；机制指标（`first_valid_word_ms` P95≈6.76 ms、`final_after_endpoint_ms` P95≈2.02 ms、`warmup_ms`、`partial_retractions=0`）均标 `synthetic=true`；质量指标 `character_error_rate / negation_preservation / number_preservation / real_time_factor / cpu_vs_accelerator` 全部 `unavailable`（替身不产生识别质量数字）；`memory` 为 `unavailable`（`psutil` 未安装）。

### 6.3 细项结果（`evidence.json` 摘要）

- `all_expected_exit_codes=true`；`p4_asr_stable_across_three_passes=true`；`samples: records=6, ok=3, non_ok=3, revision_values=[0]`；`invalid: cases=27, all_rejected=true`。
- 运行记录：首次运行 `run_evidence.py` 因 `redact(None)` 崩溃，留下不完整 `r001/`（6 个日志、无 `evidence.json`）；修正后清理该半成品并重新生成完整 `r001/`。E-COMPAT-001 修复后再次以 `run_evidence.py --run-id r001 --overwrite` 重新生成 `r001/`（当前目录即修复后版本，含 3×129 passed 日志与 `revision=0` 的 `samples.jsonl`）。不带参数再次执行会自动生成 `r002`，不覆盖旧 run。
- **E 组严格校验（E-COMPAT-001 复验）**：在 `scripts/acceptance/p4_metrics` 下运行 `../../../.venv/Scripts/python.exe -B run.py validate --manifest manifest.json --events ../../../build/v35/p4/B/r001/samples.jsonl`（注意相对本目录 venv 为上溯 3 级；上溯 4 级指向不存在的 `D:\aivela\.venv`）→ 退出码 **0**，`ok=true`，`errors=0`，`warnings=10`（均为 `orphan_event`：samples 未在 E 的示例 manifest 声明 action/session，按协调者口径可接受），`compat_null_revision=false`（未使用兼容开关）。

## 7. 失败复现与预期非零退出

- 当前无失败用例；如复现失败，直接执行第 5 节命令并在 `build/v35/p4/B/<新rNNN>/` 对照日志；每个用例均可单独定位（`pytest ... tests/p4_asr/test_p4_asr_adapter.py -k <name>`）。
- 预期非零退出仅两处，均为契约要求：`benchmark --capabilities --strict` 与无引擎 `--replay` 返回退出码 3（`unavailable`，`report.json` 中全部指标为 `unavailable` 且 `engine.problem` 列出 `sherpa_onnx`、`model` 缺失）。
- `tests/test_v3_sherpa_asr.py` 4 项 skip 为预期（模块级 `skipif`：无运行时/模型）；未修改该文件。
- 已知确定性现象：`AsrTimeout` 后若 decode 迟到完成，重试相同 final 会返回缓存结果且只发一次 `ok`（`test_timeout_raises_and_late_final_is_delivered_once_on_retry` 覆盖）。

## 8. 验收状态（按最弱环节计级）

| 栏位 | L1（回放/单测） | L2（真实原生进程，模型/驱动可替） | L3（真实模型+原生宿主+真实应用） | L4（安装包+真人+物理设备） |
|---|---|---|---|---|
| 模块验收 | **通过**：`tests/p4_asr` 3×129 passed；`tests/test_v3_audio_streaming.py` 8 passed；`benchmark --replay` 诊断与替身回放；`samples.jsonl`/`invalid.jsonl` 校验；E 严格 `validate` 退出 0、0 error | **未运行**：缺 sherpa-onnx 2.0.4 运行时与权重（`unavailable`），也需主线原生宿主 | **未运行**：缺生产模型、原生宿主、真实应用 | **未运行**：缺安装包、真实麦克风与真人；用户未授权录音（且无模型） |
| 主线联调 | **未由 B 执行**：已提供同形接线示例（`CumulativeTurnHost` 对应 `Capture.begin_turn/preview_local/transcribe_local/end_turn`）与 `ClauseGate` isinstance 耦合用例；与主线真实 `LiveServices` 联合运行归主线/协调者（B 不得改主线文件） | **未运行**：真实引擎 `unavailable`；A 组真实原生音频桥未联调 | **未运行**：同上 + 真实应用 | **未运行**：E02/E04/E08/E11/E12/E14 未授权、无模型与设备 |
| 发布实测 | **未运行**：F 组候选 stage 未冻结到 B，无安装包可测 | **未运行**：无真实引擎与安装包 | **未运行**：未授权/无真实模型证据 | **未运行**：真人语音验收需每 P0 正向场景 ≥20 次、≥3 说话者、2 设备；负例每种 ≥20 次且 100% 正确；本轮均未执行 |

真实引擎的 CER、否定/数字保留率、有效词首达时间、局部回撤、端点后 final 延迟、预热/首词/final 时延、内存、实时率、CPU/加速器对比：**全部 unavailable（未运行），未编造数字**；替身回放中的时延数字均标注 `synthetic`，仅证明机制与日志格式。

## 9. 脱敏证据路径

绝对路径 `D:\aivela\aivela\build\v35\p4\B\r001\`（git 已忽略，共约 410 KB）。主要文件：
`evidence.json`、`benchmark_capabilities.json`、`pytest_p4_asr_{1,2,3}.log`、`pytest_v3_audio_streaming.log`、`pytest_v3_sherpa_asr.log`、`benchmark_{capabilities,capabilities_strict,synth_out,replay_noengine,replay_broken_noengine,replay_double}.log`、`replay_synth.raw`（288 KB 合成 PCM）、`replay_synth_seq.txt`、`replay_synth_broken_seq.txt`、`replay_noengine/`、`replay_broken_noengine/`、`replay_double/{report.json,events.jsonl}`、`samples.jsonl`、`invalid.jsonl`、`invalid_dup_probe.jsonl`（0 字节独占创建探针）、`wiring_example.log`。

脱敏核对：证据目录中无用户名/用户目录绝对路径（扫描 `flari`、`C:\Users`、`C:/Users` 均为 0 命中）；事件行仅短 ASCII 码，无转写原文/音频/令牌；`report.json` 未加 `--include-text`，不含转写文本；`invalid.jsonl` 中唯一出现的短语为专项文档给定的合成测试短语（已在 reason 注明）。

## 10. 已知限制与风险

1. **真实引擎未运行**：本机无 `sherpa_onnx` 与权重；`SherpaDecoder` 仅通过“缺依赖抛 `DecoderUnavailable`”“坏校验和抛 `ModelMismatch`”“假 recognizer 构造”单测与静态核对，未在真实 2.0.4 运行时上执行 `from_transducer`（参数沿用主线既有已核对的 `feature_dim=80 / greedy_search / num_threads / provider / sample_rate`）。解除阻塞后必须跑真实回放核对 CER 与接口常量。
2. **`confirmed_segment()` 恒为 None**：sherpa 流未暴露/核实 token 时间戳，主线 B 类受限子句保持关闭；启用需真实引擎下实现并独立复核稳定子句时间戳。
3. **hotwords 未真实验证**：仅在 `hotwords_file` 提供时切 `modified_beam_search`（sherpa 要求），真实效果（误召回/偏差）未测。
4. **内存指标缺失**：`psutil` 未安装，`memory` 为 `unavailable`。
5. **主线 12 s / 0.6 s 超时**：适配器不主动套超时（由主线外层 `asyncio.timeout` 决定）；`close()` 会撤回在途 final 并丢弃晚结果（已测），主线需确保超时后仍调用 `close()`（现状 `finally` 已如此）。
6. **`sample_start`/`sample_end` 语义**：事件中假设始终覆盖 `[0, sample_end)`，另给 `new_from_sample` 标明本次解码新增起点；上报 E 时请按此口径。
7. **push 模式主线当前未用**：主线走累计模式；push 仅作为可选真增量入口实现并测试，未在主线 Live 路径验证。
8. **合成音频非语音**：所有回放音频为调制音，不评估识别质量；真实 CER/否定数字保留率需真人或固定中文语料（当前无授权、无模型）。
9. **`tests/test_v3_sherpa_asr.py` 预期 skip**：本机不满足其 skipif 条件；未改该文件。

## 11. 解除真实引擎阻塞所需的最小授权与清单（给协调者/F 组）

- **需显式授权**：允许把可选离线包安装到**隔离 venv**（不得共享 `.venv`、不得系统 Python），并允许在受控目录放置模型权重（下载需另行明确同意；本组未发起任何下载/安装）。磁盘预算约 **320 MB**（sherpa-onnx wheel+依赖约 120 MB、int8 权重约 180 MB、回放产物约 20 MB）；D 盘约 12 GB 可用，建议按协调者约定将隔离 venv 放 C 盘 `p4-target/b` 或等价位置。
- **运行时**：`sherpa-onnx==2.0.4`（PyPI win_amd64 wheel，Apache-2.0；会带入 `numpy`；历史记录见 `docs/v3/reuse-manifest.md`）。
- **模型**：`csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`（Apache-2.0 模型卡），需 4 个文件并在加载时按 `AsrConfig.model_sha256` 校验：
  - `encoder-epoch-99-avg-1.int8.onnx`：`8fa764187a261844f859d7143ebaa563af5d10adfece4c18a8f414c88cba2a9b`
  - `decoder-epoch-99-avg-1.int8.onnx`：`1a70c593d71e53f023f5f55b0b4cfff5055abb786ee3992e5f63dc2e273cc4fa`
  - `joiner-epoch-99-avg-1.int8.onnx`：`1ed689c5ed19dbaa725d9d191bb4822b5f4855a39e1ffd28cbc1f340d25b2ee0`
  - `tokens.txt`：`a8e0e4ec53810e433789b54a5c0134a7eaa2ffca595a6334d54c00da858841d3`
  （以上 SHA-256 取自历史证据 `docs/v3/runs/v3-sherpa-replay-2026-12-24.json`，需在获取后实测复核。）
- **发现方式**：`AsrConfig(model_dir=...)` 或 `AIVELA_SHERPA_MODEL_DIR` / `FREEFALL_SHERPA_MODEL_DIR`（复用 `discover_sherpa_model` 顺序）；真实引擎仅显式开启（`--engine sherpa` / `AsrEngine(config=AsrConfig(...))`），不加 `--allow-double` 不会使用替身。
- **解除后步骤**：(1) 隔离 venv 安装 `sherpa-onnx==2.0.4`；(2) 放置并校验模型；(3) `benchmark --capabilities --strict` 期望退出码 0；(4) 用真实 24 kHz PCM（A 组流或公开夹具重采样）跑 `--engine sherpa --replay ... --references refs.jsonl` 采集 CER/否定/数字保留率/首词/final/内存/实时率；(5) 把 `AsrEngine` 作为 `LiveServices.asr` 接主线跑 L2，再在授权下做 E02/E04/E08/E11/E12/E14（L4）。

## 12. 资源清理

- 所有测试与回放均在进程内关闭引擎与线程池：`pending=0, inflight=0, worker_alive=0, slots=0, closed=true`（`evidence.json.cleanup`：`engine_closed=true, pools_stopped=true, worker_threads_alive=0`）。
- 无 `__pycache__` / `.pyc` 残留（全部以 `-B` 运行且 `-p no:cacheprovider`）。
- 未采集麦克风、未发送键鼠、未改系统、未使用网络、未启动常驻进程；证据写于 `build/v35/p4/B/r001/`（约 410 KB），无白名单外临时文件。

## 13. 主线待办与回滚方式

**主线待办（需主线/协调者处理，B 未改主线文件）**
1. 将预热后的 `AsrEngine` 作为 `LiveServices.asr` 装配（`AsrEngine(config=AsrConfig(...), sink=EventSink(run_id, path=...))` 后 `await engine.warmup()`）；若 `warmup` 抛 `AsrUnavailable` 则不要移交引擎（`asr=None`，Live 不开放），不要把 `""` 当静音上线。
2. 确认 `Capture.end_turn` 顺序：`cancelled` 时 `await stream.cancel("revoked")`，`finally` 中恒 `await stream.close()`（与现有 `live_capture.py` 一致，已验证 cancel 后 close 安全且幂等）。
3. 设备撤权/代次变化时调用 `engine.revoke(reason, capture_epoch=...)`（或让 `Capture.close` 触发 `stream.close`），确保旧 final 不再交付。
4. 主线处理 `AsrFailed`/`AsrTimeout` 时按“命令未确认”拒绝该轮（不要将其视为静音）；`AsrRejected(prefix_mismatch/frame_gap/broken/identity)` 时冻结绑定任务。
5. 评审 `confirmed_segment()` 与 `clause_gate.Segment` 的耦合；在 `None` 期间保持 B 类受限子句关闭。
6. 用 A 组真实合成流回放交叉验证 `benchmark --replay --seq` 诊断（raw + 帧侧车）；本组已用自生成 24 kHz 流证明断帧/回绕/乱序/迟到检测。
7. 与 E 组对齐事件口径：B 仅产出 `partial.first`/`transcript.final`，不伪造 `audio.onset`/`speech.end`/`preview.presented` 等主线事件；`samples.jsonl`/`invalid.jsonl` 可直接作为 E 的解析样例。
8. 解除真实引擎阻塞后由主线安排 L2 联调与 L4 授权实测。

**回滚方式**：本组仅新增未跟踪文件，未修改任何已跟踪文件、未提交。回滚 = 删除 `src/aivela/p4_asr/`、`tests/p4_asr/`、`docs/v3/p4/B.md` 与 `build/v35/p4/B/`（或仅停用主线对 `AsrEngine` 的装配，把 `LiveServices.asr` 置空即回到未接入状态）。主线功能不依赖本组目录即可恢复原状。

## 14. git 核对

`git diff --check -- src/aivela/p4_asr tests/p4_asr docs/v3/p4`：无输出、退出码 0（所有本组文件均为未跟踪的新文件；另用脚本核对全部新文件为 LF、无行尾空白）。

`git status --short -- src/aivela/p4_asr tests/p4_asr docs/v3/p4`：

```
?? docs/v3/p4/
?? src/aivela/p4_asr/
?? tests/p4_asr/
```

（`docs/v3/p4/` 内含协调者 `COORDINATION.md` 与本文件 `B.md`；B 未改动 `COORDINATION.md`。未对白名单外路径做任何还原或修改。）
