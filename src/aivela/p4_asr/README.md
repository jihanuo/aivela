# p4_asr · B 组：本地流式中文识别与取消语义（P4.1）

本包只提供**文字假设与状态**。VAD 边界、意图、权限、动作全部归主线；本包不发起改令、批准、接管恢复或任何模型网络请求，不下载、不安装、不切云端。

## 1. 接口（契约版本 P4.1）

```python
from aivela.p4_asr import AsrEngine, AsrConfig, EventSink

engine = AsrEngine(config)                                   # 真实引擎：不传 decoder
engine = AsrEngine(decoder, config=config, sink=sink)        # 测试/合成回放：注入契约替身
await engine.warmup(config)                                  # 幂等；加载权重一次；缺依赖抛 AsrUnavailable
stream = engine.open(session_id, turn_id, capture_epoch)     # 同步、每轮一个新流；turn_id 即 utterance_id
await stream.push(seq, pcm20)                                # 可选真增量：每包 480 样点/960 字节，seq 连续（u32 可回绕）
await stream.preview_local(cumulative_pcm)                   # 累计模式 -> str
await stream.transcribe_local(utterance_pcm)                 # 完整一段 -> str；同字节幂等；每轮有效 final 至多一份
await stream.cancel(reason)                                  # 仅在撤回时；幂等
await stream.close()                                         # 总是调用（finally 中）；幂等；cancel 后仍可 close
await engine.close()                                         # 幂等
stream.confirmed_segment()                                   # 同步可选：Segment 或 None
engine.revoke(reason, capture_epoch=...)                     # 线程安全：设备撤权/代次变化后输出 0
```

- PCM：24 kHz 单声道 PCM16LE。累计输入逐字节核对前缀，只送新增样点；截断或前缀变化时预览**拒绝**（`AsrRejected(prefix_mismatch)`，状态不变），final 则在**新建流**上从头解码完整输入（`diagnostics()["rebuilds"] == 1`），绝不拼接。
- 拒绝：奇数长度、超预算（默认 20 s = 960000 字节）、身份不一致（session / capture_epoch，见 `stream.check_identity`）、重复轮次、已撤权代次。
- 每轮只选一种模式：首个输入决定 `push` 或累计，混用抛 `AsrRejected(mode_conflict)`，防止双喂。
- 静音与故障分开：输入无可听样点 → `""`（诊断 `code="silence"`，不解码）；解码器异常 → `AsrFailed`（绝不返回 `""`）；有声音但无文字 → `""` 且 `code="no_text"`。
- `cancel` / `close` / `revoke` 之后不再输出任何文字，晚返回的解码结果被丢弃；每轮有效 final 至多一份。
- 异常类型：`AsrRejected`（输入在送入前被拒）、`AsrFailed` / `AsrTimeout`（识别失败）、`AsrUnavailable`（离线缺依赖）。每种都带稳定 `code`。

## 2. 主线接线（累计模式为主，按新轮次重新建流）

完整可运行示例见 `wiring_example.py`（`python -B -m aivela.p4_asr.wiring_example`，离线、合成 PCM、契约替身）。最小调用点：

```python
services = LiveServices(open_audio=host_bridge.open, asr=warmed_engine,
                        allow_idle_tasks=False, blank_test_port=None)
# Capture.begin_turn(uid)      -> engine.open(session.id, uid, capture_epoch)      同步
# source.preview_local(sample) -> await stream.preview_local(cumulative_pcm)        每新增 >= 9600 字节一次，外层 0.6 s
# source.transcribe_local(pcm) -> await stream.transcribe_local(vad 整段 pcm)       外层 12 s
# end_turn(cancelled)          -> cancelled 时 await stream.cancel("revoked")；总是 await stream.close()
```

主线无需为此改动：`CumulativeTurnHost` 与 `Capture` 的方法形状一致，可直接对照评审。新轮次 = `engine.open` 新流；上一轮的 `close()` 之后再 `open`，流状态严格隔离（隔轮不污染）。

## 3. 把 A 组的 480 样点帧累计后调用

`wiring_example.FrameAccumulator` 把 A 的 `(seq, pcm20)` 帧按 u32 连续性校验后累计成 `bytes`，再按主线节奏（每新增 9600 字节）调用 `preview_local(cumulative)`。这是**累计模式**，不调用 `push`。seq 断裂时累加器置 `broken` 并抛 `AsrRejected(frame_gap)`，主线应冻结绑定中的任务而不是解码拼接音频。回绕（`0xffffffff -> 0`）视为连续。

## 4. 取消语义与资源释放顺序

```
await stream.cancel("revoked")   # 仅撤回时：设备撤权、中止、断帧
await stream.close()             # 总是，finally 中；幂等；cancel 后仍可调用
await engine.close()             # 会话结束：撤回所有流 -> 停工作线程（有界等待）-> 释放识别器权重
```

设备撤权：`engine.revoke(reason, capture_epoch=N)` 可从任意线程调用。它立即置位受影响流的撤回标志（之后任何调用都抛 `AsrRejected`），并把线程池清理排入事件循环；正在执行的解码晚返回时结果被丢弃、`on_done` 不执行。

## 5. 降级策略（不下载、不切云）

| 情况 | 行为 |
|---|---|
| 运行时或权重缺失 | `warmup` 抛 `AsrUnavailable`（`missing` 列出缺项），`engine.capabilities()["status"] == "unavailable"`；主线不把引擎交给 `LiveServices`，Live 不开放 |
| 解码器中途异常 | `preview_local` / `transcribe_local` 抛 `AsrFailed`；主线拒绝该轮（"voice command not confirmed"）；绝不冒充静音 |
| 前缀截断/变化 | 预览拒绝且状态不变；final 重建流从头解码 |
| push 断帧 / 帧长错误 | 流置 `broken`，之后全部拒绝；主线冻结任务是主线决策 |
| 预览队列饱和 | 该预览返回 `""`（跳过，计入 pool `overflow`）；final 永不因容量被丢弃 |
| 文本超过 4000 字符或会丢失受保护词 | 抛 `AsrFailed(text_too_long / text_protection)`，绝不截断（截掉的"不要"会把拒绝变成指令） |

## 6. 文本后处理保证（`adapter.postprocess`）

唯一做的改写：去掉非语音噪声标签（`[BLANK_AUDIO]`、`(coughing)` 等）、合并空白。**不做**：数字归一化（一万 保持 一万，10000 保持 10000）、大小写折叠（A03 保持 A03）、标点转换、否定/修正词删除。"不是华东，是华南""改为一万，不，一千""别继续""把停止写进去"等原样返回；若后处理会丢失否定、数字、修正词、单位、指代中的任何一个（多重集计数），直接抛 `AsrFailed(text_protection)`。用户词表只接受宿主/用户提供的 `hotwords_file`（sherpa-onnx 仅在 modified_beam_search 下生效）；本包不从工作表、答案或模型输出生成词表。

## 7. 诊断事件（P4.1 JSONL，仅两类）

`partial.first`、`transcript.final`。18 个必填字段齐全，`seq` 从 1 起每流递增，唯一键 `(run_id, producer="B", seq)`；`t_ns` 为本地单调纳秒，`error_ns` 未校准为 `null`。**`revision` 为必填整数**：未显式绑定或 `stream.bind(revision=None)` 时输出 `0`（E-COMPAT-001，符合 P4.1 仅 `capture_epoch`/`display_epoch` 可为 null 的约定）；`stream.bind(revision=N)` 输出 N，负数/非 int 拒绝。追加的可选字段（只增不改）：`kind`（partial/final）、`decode_seq`、`sample_start` / `sample_end`（输入样点，左闭右开）、`input_bytes` / `input_samples`、`stable_prefix_chars`、`engine`、`engine_version`、`decode_ms`、`queued_ms`、`since_open_ms`、`code`、`decoded`、`silence`、`final_count`、`hypothesis_changes`、`retractions`、`text_chars`、`is_double`、`mode`、`audible`、`delivered`、`first_text_after_open_ms`。**不输出原文、音频、令牌、用户名、绝对私有路径**（`EventSink.emit` 拒绝含 `/`、`\`、换行或超过 64 字符的字符串字段）。`result` 取 ok / blocked / failed / timeout；撤回后被拒绝的 final 以 `blocked` 记录（`delivered: false`）供 E12 核对。上游 `task_id` / `attempt_id` / `display_epoch` 默认 `null`（未关联），只能由宿主通过 `stream.bind(...)` 显式提供，禁止推测绑定。

## 8. `confirmed_segment()` 与 `ClauseGate` 的 isinstance 耦合点（请主线评审）

`aivela.integration.clause_gate.ClauseGate.consider` 直接取 `capture.stream.confirmed_segment()`，要求 `isinstance(part, Segment)`，其中 `Segment` 是 `clause_gate.py` 内的 frozen dataclass，并检查 `part.uid == utterance_id`、`stable is True`、`boundary is True`、`type(start) is int and type(end) is int`、`0 <= start < end < len(pcm)//2`，随后用 `port.decode_again(pcm[2*start:2*end])` 独立复核。

本包的实现：`confirmed_segment()` 用 **只读** `from aivela.integration.clause_gate import Segment` 构造（延迟导入；若主线移动该类型则返回 `None`，不返回相似类型）。只有解码器自己报告了稳定子句样点区间（`DecoderStream.confirmed_span()`）且区间严格落在已接受音频内部时才返回；否则 `None`。**当前 sherpa-onnx 绑定未暴露/核实 token 时间戳，`confirmed_span()` 返回 `None`，因此 `confirmed_segment()` 恒为 `None`，主线 B 类受限子句保持关闭。** 耦合点：本包依赖主线 `Segment` 的模块路径与字段名（uid, start, end, stable, boundary）；主线若改签名需同步通知 B 组。

## 9. 解码器绑定方式与依赖（给 F 组）

选择"自行绑定" `sherpa_onnx.OnlineRecognizer.from_transducer`，不复用 `freefall.audio.streaming.SherpaOnnxStreamingASR`：后者在前缀不匹配时会静默 reset 流（即 P4.1 禁止的拼接），且其识别器缓存是模块级全局、无法随引擎关闭释放。本包只复用 `discover_sherpa_model`（文件定位）与 `resample`（24k→16k 纯 Python 重采样，每流保留 0–2 个余样点）。

| 依赖 | 版本 | 说明 |
|---|---|---|
| sherpa-onnx | `2.0.4`（见 `docs/v3/reuse-manifest.md` 历史记录） | Windows wheel 自带 onnxruntime；会拉取 numpy。**本机 venv 未安装** |
| 模型 | `csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`（int8 encoder/decoder/joiner + tokens.txt，16 kHz，zh-en） | 历史校验和见 `docs/v3/runs/v3-sherpa-replay-2026-12-24.json`；**本机不存在**（`D:\tools\sherpa-onnx` 与 `D:\aivela\.venv` 均已不存在） |

本包本身只依赖标准库与同仓的 `freefall.audio.utterance` / `freefall.audio.sources` / `freefall.audio.vad` / `freefall.audio.streaming.discover_sherpa_model`。

## 10. 运行

```powershell
# 产品根目录
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --capabilities          # 只读探测；--strict 时缺引擎退出码 3
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --synth-out synth.raw   # 生成确定性合成 PCM（24 kHz）
.venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --replay synth.raw --seq frames.txt --out DIR --allow-double
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_asr
```

`--replay` 的 raw 流诊断：累计字节数、样点数、采样区间；带 `--seq` 侧车（每行一个 u32，可带 `seq,t_ns`）时检测断帧、回绕、乱序、迟到。真实引擎由 `--engine sherpa` 显式开启，缺依赖时报告 `unavailable`；契约替身仅在 `--allow-double` / `--engine double` 时使用，所有输出标 `is_double: true`、`level: L1`、`source: synthetic`。真实引擎的 CER、首词时延、内存、实时率在缺引擎时一律 `unavailable`，不编数。
