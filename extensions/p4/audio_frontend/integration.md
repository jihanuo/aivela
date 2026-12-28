# audio_frontend 接线说明（P4.1，A 组 → 主线）

本包不直接改宿主。主线按 [V3.5_MAINLINE_04.md](../../../docs/v3/V3.5_MAINLINE_04.md) 第 3 节的约定，
把 Rust 音频桥适配为 `open_audio(session)`，向 `Capture`（[live_capture.py](../../../src/aivela/integration/live_capture.py)）提供：

```text
capture_epoch
identity()
authorized(session)
clean(pcm)
on_revoke(callback)
async close()
```

本文说明主线如何校验**进程内来源、端点与当前 session**，以及每个方法应如何映射到本包的
`Frontend` / `Backend` 接口。**帧上自报的任何标记（StreamKey 十六进制、prefix、seq、epoch）
都不能单独解锁写入**：授权只由主线进程内的 `authorized(session)` 与 `identity() == key` 决定。

## 1. 信任边界

| 事实 | 谁能证明 | 主线怎么用 |
|---|---|---|
| 这一帧确实来自本次启动的音频前端 | 进程内持有 `Frontend`/`Backend` 对象，`StreamKey` 无公开构造器，只能由 `start(nonce, epoch)` 铸出 | 只在进程内比较 `StreamKey`（或 `to_hex()` 字符串），不解析回传值 |
| 这一帧属于当前 session | 主线自己的 session 对象 + 非空 `session_nonce` | `authorized(session)` 检查 `session is self.session` 且 `frontend.authorized(key)` |
| 这一帧绑定到当前输入/输出端点代次 | `StreamKey` 内含 `input_epoch`、`output_epoch`、`capture_epoch`；`Frontend::render/capture` 拒绝不匹配代次的块 | 设备切换时由设备层 `revoke(DeviceChanged)` 并 `rebind`，再以更新的 `capture_epoch` 重新 `start` |
| 这一帧没有被截断、回绕错位或重排 | `seq: u32` 回绕、`first_sample` 每帧 +480、`t_ns` 单调；`missing_between(prev,next)` 定位缺口 | `clean(pcm)` 按 `seq` 校验连续性，与 `bound_live.feed_live(seq, pcm)` 的 `live_seq` 对齐 |
| 这一帧是净化后的 | 只有 `Frontend` 内部的 AEC 后端（`replay-subtractor` 或未来的 AEC3 绑定）能产出；`Unsupported` 时 `start` 直接拒绝，不存在透传路径 | `clean(pcm)` 只返回由本包 `Frame::to_le_bytes()` 产出的 960 字节；不做任何“补静音” |

原始设备 ID（WASAPI 端点字符串 `{0.0.0.00000000}.{…}`）只存在于 `DeviceBinding` 私有字段与
`cpal::DeviceId` 中，`Debug`/`Display` 只打印加盐的进程内标签（`mic-xxxxxxxx` / `spk-xxxxxxxx`）。
`EventLog` 在写入前调用 `validate_line`，拒绝 `device_id`、`path`、`pcm`、`token` 等键以及包含
`\Users\`、`{0.0.0.`、`wasapi:` 等片段的值，因此日志/事件中不会出现原始设备 ID 或绝对私有路径。

## 2. Rust 侧最小接线（宿主 `audio.rs` 或新模块）

```rust
use audio_frontend::{
    AecChoice, Config, Fault, Frontend, Frame, Out, Revoke, StreamKey,
};

// 进程内单例，由宿主持有；不跨进程序列化，不从客户端指令/插件名加载。
pub struct AudioBridge {
    frontend: std::sync::Mutex<Frontend>,
    // 当前 session 绑定（主线在 open_audio(session) 时写入）
    bound: std::sync::Mutex<Option<Binding>>,
}

struct Binding {
    session_id: String,
    key: StreamKey,
    capture_epoch: u64,
    last_seq: Option<u32>,
    last_first_sample: Option<u64>,
    // 最近交付给 Python 的帧，clean(pcm) 只接受与之字节一致的内容
    last_frame: Option<[u8; 960]>,
    authorized: bool,
}

impl AudioBridge {
    pub fn open(sink: impl FnMut(Out) + Send + 'static) -> Result<Self, Fault> {
        // sink 把 Frame 投递给会话队列（frame.ready 由主线发事件），把 Revoke 转成 on_revoke 回调。
        let frontend = Frontend::open(Config::default(), Box::new(sink))?;
        Ok(Self { frontend: std::sync::Mutex::new(frontend), bound: std::sync::Mutex::new(None) })
    }

    /// 由 open_audio(session) 调用。nonce 必须是宿主随机生成的 ≥16 字节值。
    pub fn bind_session(&self, session_id: &str, nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault> {
        let mut fe = self.frontend.lock().unwrap();
        let key = fe.start(nonce, capture_epoch)?;
        *self.bound.lock().unwrap() = Some(Binding {
            session_id: session_id.to_owned(),
            key,
            capture_epoch,
            last_seq: None,
            last_first_sample: None,
            last_frame: None,
            authorized: true,
        });
        Ok(key)
    }

    pub fn identity(&self) -> Option<String> {
        let b = self.bound.lock().unwrap();
        let b = b.as_ref()?;
        let fe = self.frontend.lock().unwrap();
        (b.authorized && fe.authorized(b.key)).then(|| b.key.to_hex())
    }

    pub fn authorized(&self, session_id: &str) -> bool {
        let b = self.bound.lock().unwrap();
        let Some(b) = b.as_ref() else { return false };
        let fe = self.frontend.lock().unwrap();
        b.authorized && b.session_id == session_id && fe.authorized(b.key)
    }

    /// 消费一个可信帧：校验 key、seq 连续性（允许 u32 回绕）、first_sample 步长 480。
    /// 返回 960 字节 PCM16LE 24 kHz 单声道；任何不符立即撤权并返回 None。
    pub fn deliver_frame(&self, frame: Frame) -> Option<[u8; 960]> {
        let mut b = self.bound.lock().unwrap();
        let b = b.as_mut()?;
        let fe = self.frontend.lock().unwrap();
        let contiguous = match (b.last_seq, b.last_first_sample) {
            (None, _) => true,
            (Some(prev), Some(prev_first)) => {
                // 连续帧：seq 回绕 +1，first_sample +480。
                // 有缺口（missing_between > 0）由主线决定是否继续；本包不补帧。
                frame.seq == prev.wrapping_add(1) && frame.first_sample == prev_first + 480
            }
            _ => false,
        };
        if frame.key != b.key || !fe.authorized(b.key) || !b.authorized || !contiguous {
            drop(fe);
            self.revoke_internal("frame rejected");
            return None;
        }
        let bytes = frame.to_le_bytes();
        b.last_seq = Some(frame.seq);
        b.last_first_sample = Some(frame.first_sample);
        b.last_frame = Some(bytes);
        Some(bytes)
    }

    /// clean(pcm)：只接受刚由 deliver_frame 交付的那一帧字节（等长、960 字节、有界）。
    /// 不做长度变化、不补静音、不透传未验证的 IPC PCM。
    pub fn clean(&self, pcm: &[u8]) -> Result<Vec<u8>, Fault> {
        let b = self.bound.lock().unwrap();
        let b = b.as_ref().ok_or(Fault::Denied("no session bound".into()))?;
        let fe = self.frontend.lock().unwrap();
        if !b.authorized || !fe.authorized(b.key) {
            return Err(Fault::Denied("capture no longer authorised".into()));
        }
        match &b.last_frame {
            Some(last) if last.as_slice() == pcm && pcm.len() == 960 => Ok(pcm.to_vec()),
            _ => Err(Fault::Denied("pcm is not the verified frame".into())),
        }
    }

    pub fn revoke_internal(&self, reason: &str) {
        if let Some(b) = self.bound.lock().unwrap().as_mut() {
            b.authorized = false;
            b.last_frame = None;
        }
        self.frontend.lock().unwrap().revoke(Fault::Denied(reason.to_owned()));
    }

    /// 由锁屏、设备通知、session 切换调用；幂等。
    pub fn revoke(&self, reason: Fault) {
        if let Some(b) = self.bound.lock().unwrap().as_mut() {
            b.authorized = false;
            b.last_frame = None;
        }
        self.frontend.lock().unwrap().revoke(reason);
    }

    pub async fn close(&self) {
        if let Some(b) = self.bound.lock().unwrap().as_mut() {
            b.authorized = false;
            b.last_frame = None;
        }
        let mut fe = self.frontend.lock().unwrap();
        let _ = fe.stop(); // 幂等：二次 stop 不发第二个 Revoke
    }
}
```

要点：

* `Frontend::open` 的 `sink` 在 DSP 线程上同步调用（`wasapi` 后端里是 `p4-audio-dsp` 线程）；
  回调只应入有界队列或投递到会话 loop，不能做模型推理或阻塞等待 Python。
* `Frontend::capture`/`render` 每次调用先检查 `RevokeHandle`；`revoke_handle()` 可跨线程使用，
  回调中撤权（锁屏、宿主停止、sink 拒绝）在下一次处理前生效，且**不会**再写出任何帧。
* 帧的 `seq` 从 `Config::first_seq` 开始、`u32` 回绕；`first_sample` 从 0 开始每帧 +480；
  `t_ns` 是该帧首样点的本地单调时间。`missing_between(prev, next)` 给出缺口帧数（`None` 表示旧帧/重复）。
* `clean(pcm)` 的等长约束与 `bound_live.BoundLive.clean`（`len(clean) == len(pcm) and 0 < len <= 48000`）
  兼容：每帧 960 字节、20 ms。`feed_live(seq, pcm)` 的 `live_seq` 与本包 `seq` 同语义
  （`(seq + 1) & 0xffffffff` 推进），缺失帧可由主线用 `missing_between` 定位后调用 `revoke()`。

## 3. Python 侧适配（`open_audio(session)` → `Capture` 所需对象）

`live_capture.Capture` 只要求对象提供 `identity()`、`authorized(session)`、`clean(pcm)`、
可选 `on_revoke(callback)`、`async close()`，以及 `capture_epoch` 属性。
以下适配器放在主线宿主桥内（**示例，未合入主线**，参见 `wire_example.py`）：

```python
class HostAudioBridge:
    """In-process only: wraps the Rust AudioBridge. Never built from client data."""

    def __init__(self, rust_bridge, session):
        self._rust = rust_bridge
        self._session = session
        self._revoke_callbacks = []
        self._closed = False
        self.capture_epoch = 0

    def start(self, nonce: bytes, capture_epoch: int) -> None:
        # nonce 由宿主随机生成（>=16 字节），capture_epoch 每次设备/会话重绑 +1
        key = self._rust.bind_session(self._session.id, nonce, capture_epoch)
        self.capture_epoch = capture_epoch
        self._key_hex = key  # StreamKey::to_hex() 的结果，仅进程内比较

    def identity(self):
        if self._closed or not self.authorized(self._session):
            return None
        return self._rust.identity()

    def authorized(self, session):
        if self._closed or session is not self._session:
            return False
        return self._rust.authorized(session.id) is True

    def clean(self, pcm: bytes) -> bytes:
        # 只返回刚由 deliver_frame 交付的 960 字节帧；否则抛错并撤权
        return bytes(self._rust.clean(pcm))

    def on_revoke(self, callback):
        self._revoke_callbacks.append(callback)

    def _on_rust_revoke(self, reason: str):
        # 由 DSP 线程通过 loop.call_soon_threadsafe 投递到 owner loop
        for cb in list(self._revoke_callbacks):
            cb()

    async def close(self):
        if self._closed:
            return
        self._closed = True
        await self._rust.close()
```

`live_capture.Capture` 已在 `authorized(session)` 中检查 `session is self.session` 与
`self.audio.authorized(session) is True`；`BoundLive.clean` 再检查长度与 `authorized(self)`；
`voice_turn.feed_live` 再检查 `source.identity() == identity` 与 `seq` 连续。
因此“帧上自报标记不能单独解锁写入”成立：即使有人伪造一个 `Frame` 的 `key_prefix`/`seq`，
`identity()` 仍是进程内 `StreamKey` 的哈希，`authorized()` 仍要求 `session is self.session`，
`clean()` 只接受 `deliver_frame` 实际交付的字节。

## 4. 事件与时钟

本包只写三种 P4.1 事件（`producer="A"`），一个生产者一个文件、单写者：

* `capture.changed` — `start()` 成功时写一次，带 `capture_epoch`、`key_prefix`、端点代次、
  采样率、AEC 后端、`warmup_ns`、`first_seq` 等可选字段。
* `capture.revoked` — 撤权时写一次，带 `reason`（`denied`/`device_changed`/`reference_lost`/
  `clock_gap`/`overflow`/`unsupported`/`invalid`/`stopped`）、`detail`、`last_seq`。
  `result` 按原因取 `failed`/`blocked`/`ok`（正常 stop）。
* `timebase.sample` — 每 `Config::timebase_every_blocks` 个 10 ms 块写一次：时钟漂移/偏差估计、
  参考环已知区间、队列水位、AEC 延迟/收敛/平均 ERLE（仅统计量，不含音频）。

`audio.onset`、`speech.end`、`frame.ready`、`frame.sent`、`model.event`、`cursor.presented`
由主线用真实样点独立标注，本包不伪造。`t_ns` 为本地单调纳秒（`SystemClock` 基于
`std::time::Instant`）；虚拟时钟下 `error_ns=null`；真实时钟下 `error_ns` 取输入/输出时钟
偏差估计的较大值。事件从不包含音频、转写、令牌、用户名、绝对私有路径或原始设备 ID
（`event::validate_line` 强制）。

## 5. 端点代次、撤权与恢复

1. `open_audio(session)` 时，主线把当前端点代次 `(input_epoch, output_epoch)` 与 `capture_epoch`
   传入；`StreamKey` 绑定 nonce + 输入/输出代次 + `capture_epoch`。
2. 设备切换（默认路由变化、设备状态变化、格式变化）、锁屏、权限撤回、参考断裂、溢出：
   设备层或前端立即 `revoke(...)` → sink 收到 `Revoke{key, reason, last_seq}` → 主线调用
   `on_revoke` 回调 → `BoundLive.revoke()` → `Capture.end_turn(True)` + 事件 `capture.revoked`。
3. 旧 `StreamKey` 永远失效：`Frontend::authorized(old_key)` 为 `false`，`identity()` 为 `None`，
   旧 epoch 的 `capture`/`render` 被拒（`NotStarted`/`DeviceChanged`），不再写出任何帧。
4. 恢复必须重新验证：`rebind(new_input_epoch, new_output_epoch, in_rate, out_rate)` 只能在未流式
   时调用；`start(new_nonce, capture_epoch)` 要求 `capture_epoch` 严格大于上一次且 nonce ≥16 字节；
   恢复后重新经过 warm-up（参考窗口填满前不输出帧），不继承旧会话凭据或旧回声状态。
5. `stop()` 幂等：第一次把活动流以 `Fault::Stopped` 撤权并清空队列/回声状态，后续调用不再发
   `Revoke`；`close()` 后无采集、无后台句柄（`wasapi` 后端 pause 并 drop 两个 cpal 流、注销
   `IMMNotificationClient`、join DSP 线程）。

## 6. 主线待办（本组不接线）

* 在宿主 `audio.rs` 或新模块持有 `AudioBridge`，把 `Player`/`Mic` 的播放与采集接到
  `Frontend::render`/`capture`（或 `--features wasapi` 的 `Backend`，它用 WASAPI loopback
  作为参考，而非 `Player` 队列长度）。
* 实现 `open_audio(session)` 返回上面 `HostAudioBridge`，并把它传给 `LiveServices`。
* 在 `main.rs`/`session.rs` 生成随机 `session_nonce`（≥16 字节）与单调递增 `capture_epoch`。
* 处理 `Revoke`：调用 `on_revoke` 回调，并保证 `Capture.end_turn(True)` 与 `BoundLive.revoke()`。
* 处理 `Frame`：按 `seq` 连续性与 `first_sample` 步长校验后交给 `clean(pcm)`；缺口用
  `missing_between` 定位后撤权（不补帧）。
* 把 `EventLog` 的 `run_id`/`session_id`/`turn_id`/`task_id`/`attempt_id` 从主线匿名 ID 注入；
  缺少上游标识时保持 `null`，不推测绑定。
* 评估是否把 `wasapi` feature 作为正式后端；若启用 AEC3 绑定，在 `aec.rs` 的 `Canceller`
  后面接入并更新 `AecChoice`（见 `docs/v3/p4/A.md` 的 AEC 评估）。
