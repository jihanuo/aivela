"""Synthetic PCM samples and deterministic scenarios for the P4.1 producer-B tests.

Everything here is generated in memory with a fixed seed: no microphone, no
file, no network. The audio is *not* speech - it is amplitude-modulated tone
bursts that the mainline's energy VAD treats as voiced - so these samples
exercise the adapter mechanics, cancellation, accounting and text protection.
Recognition quality (CER on real speech) needs a real engine and is reported as
unavailable on this machine.
"""

from __future__ import annotations

import array
import math
import random
from dataclasses import dataclass, field

from aivela.p4_asr.decoder import FRAME_BYTES, U32_MASK, DoubleScript

RATE = 24000
FRAME_SAMPLES = 480


def silence(ms: float) -> bytes:
    return b"\x00\x00" * int(RATE * ms / 1000)


def tone(ms: float, *, freq: float = 220.0, amp: float = 0.3) -> bytes:
    n = int(RATE * ms / 1000)
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)))
    return a.tobytes()


def noise(ms: float, *, seed: int = 7, amp: float = 0.12) -> bytes:
    rng = random.Random(seed)
    n = int(RATE * ms / 1000)
    return array.array("h", (int(rng.uniform(-1, 1) * amp * 32767) for _ in range(n))).tobytes()


def speech_like(ms: float, *, seed: int = 1, amp: float = 0.3) -> bytes:
    """Syllable-like bursts (~3 Hz cadence) with a drifting fundamental. Audible to the energy VAD."""
    rng = random.Random(seed)
    n = int(RATE * ms / 1000)
    phase = 0.0
    out = array.array("h")
    for i in range(n):
        t = i / RATE
        envelope = 0.5 * (1 + math.sin(2 * math.pi * 3.2 * t))
        envelope *= min(1.0, i / (0.03 * RATE), (n - i) / (0.03 * RATE))
        f0 = 150 + 25 * math.sin(2 * math.pi * 0.7 * t)
        phase += 2 * math.pi * f0 / RATE
        s = 0.6 * math.sin(phase) + 0.3 * math.sin(2 * phase) + 0.1 * math.sin(3 * phase)
        out.append(max(-32767, min(32767, int((s * envelope + rng.uniform(-0.05, 0.05)) * amp * 32767))))
    return out.tobytes()


def frames(pcm: bytes, *, start_seq: int = 0) -> list[tuple[int, bytes]]:
    """Split PCM into A's 480-sample frames with a continuous u32 seq (wrap-around allowed)."""
    out = []
    for i in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
        out.append(((start_seq + i // FRAME_BYTES) & U32_MASK, pcm[i:i + FRAME_BYTES]))
    return out


def audible(pcm: bytes) -> bool:
    from freefall.audio.utterance import heard_speech

    return heard_speech(pcm, RATE)


# ------------------------------------------------------------------ scenarios


@dataclass
class Scenario:
    """One test scenario: synthetic PCM plus what the contract double will "recognise"."""

    name: str
    pcm: bytes
    text: str = ""
    partial_at: tuple[tuple[int, str], ...] = ()
    final_text: str | None = None
    expect_final: str | None = None       # None -> same as text; "" -> silence/no text
    note: str = ""
    raw: bool = False
    fail_finish: bool = False

    def script(self) -> DoubleScript:
        return DoubleScript(text=self.text, total_samples=len(self.pcm) // 2, partial_at=self.partial_at,
                            final_text=self.final_text, raw=self.raw, fail_finish=self.fail_finish)


SCENARIOS: dict[str, Scenario] = {
    "silence": Scenario("无声", silence(800), "", expect_final="", note="digital silence: no decode"),
    "noise": Scenario("噪声", noise(900), "[BLANK_AUDIO] (coughing)", expect_final="", raw=True,
                      note="audible noise whose hypothesis holds only noise tags: no_text, not silence"),
    "short": Scenario("短句", speech_like(600), "停", note="one character command; stays whole"),
    "long": Scenario("长句", speech_like(4200), "新任务，打开空白测试应用，然后查看这个窗口的标题并告诉我当前的窗口名称",
                     note="long instruction; punctuation and pronouns kept"),
    "amount_homophone": Scenario("金额同音", speech_like(1500), "把 A03 改为 九五 元，不是 一九五 元",
                                 note="九五 vs 一九五: both kept, nothing resolved by the adapter"),
    "date": Scenario("日期", speech_like(1500), "筛选二零二六年十二月二十八号到二零二七年一月三号",
                     note="Chinese numerals kept, not converted"),
    "mixed": Scenario("英中混说", speech_like(1500), "打开 Excel 然后把 Sheet1 的 B 列 sort 一下",
                      note="letter case and Latin words kept"),
    "retract_midway": Scenario("说到一半撤回", speech_like(2000), "不对，别打开空白测试应用",
                               partial_at=((12000, "打开空白测试应用"), (36000, "不对，别打开空白测试应用")),
                               note="hypothesis retracts; the final keeps the negation"),
    "negative_stop": Scenario("否定指令", speech_like(1200), "别继续", note="must stay a negation"),
    "negative_write_stop": Scenario("把停止写进去", speech_like(1200), "把停止写进去",
                                    note="'stop' is content here, never a command rewrite"),
    "negative_amount": Scenario("改为一万不一千", speech_like(1500), "改为一万，不，一千",
                                note="both numbers kept; the mainline decides the conflict"),
    "correction_region": Scenario("不是华东是华南", speech_like(1500), "不是华东，是华南",
                                  note="negation + correction kept verbatim"),
    "fail": Scenario("识别失败", speech_like(900), "", fail_finish=True, expect_final=None,
                     note="decoder failure must raise, never ''"),
}


def scenario(name: str) -> Scenario:
    return SCENARIOS[name]
