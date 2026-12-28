"""P4.1 producer B - decoder layer (L1): unavailable path, resampler, double, protocol."""

from __future__ import annotations

import importlib.util
import threading

import pytest

from aivela.p4_asr import (
    ContractDecoder, Decoder, DecoderError, DecoderStream, DecoderUnavailable, DoubleScript, ModelMismatch,
    SherpaDecoder, SherpaStream, probe_capabilities,
)
from p4_asr_samples import noise, silence, speech_like

HAS_SHERPA = importlib.util.find_spec("sherpa_onnx") is not None


# ------------------------------------------------------------- unavailable


def test_sherpa_decoder_without_runtime_raises_unavailable(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: None if name == "sherpa_onnx" else _real(name))
    with pytest.raises(DecoderUnavailable) as info:
        SherpaDecoder()
    assert info.value.code == "unavailable" and "sherpa_onnx" in info.value.missing
    assert "download" not in str(info.value).lower()


def _real(name):
    import importlib.machinery

    return importlib.machinery.PathFinder.find_spec(name)


@pytest.mark.skipif(HAS_SHERPA, reason="sherpa-onnx is installed here; the unavailable path is tested via monkeypatch")
def test_real_machine_has_no_runtime_and_probe_says_so():
    caps = probe_capabilities()
    assert caps["schema"] == "p4.1" and caps["producer"] == "B"
    assert caps["available"] is False and caps["reason"] == "unavailable"
    assert "sherpa_onnx" in caps["missing"]
    assert caps["sherpa_onnx_installed"] is False
    # model availability is reported independently of the runtime
    assert isinstance(caps["model_available"], bool)
    if not caps["model_available"]:
        assert "model" in caps["missing"]
    assert caps["input_rate"] == 24000 and caps["frame_samples"] == 480 and caps["frame_bytes"] == 960
    assert caps["contract_double"]["test_only"] is True and caps["contract_double"]["recognises_audio"] is False
    assert caps["network"].startswith("none")


def test_probe_never_raises_on_bad_model_dir():
    caps = probe_capabilities(model_dir="Z:/definitely/not/here")
    assert isinstance(caps["available"], bool)


def test_unsupported_rate_pair_is_rejected_before_loading_anything():
    with pytest.raises(DecoderError) as info:
        SherpaDecoder(model_rate=11025)
    assert info.value.code == "unsupported_rate"


def test_model_mismatch_reports_checksum(tmp_path, monkeypatch):
    (tmp_path / "encoder-epoch-99-avg-1.int8.onnx").write_bytes(b"weights")
    (tmp_path / "decoder-epoch-99-avg-1.int8.onnx").write_bytes(b"weights")
    (tmp_path / "joiner-epoch-99-avg-1.int8.onnx").write_bytes(b"weights")
    (tmp_path / "tokens.txt").write_text("a 0\n")
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: object() if name == "sherpa_onnx" else _real(name))

    class FakeRecognizer:
        @staticmethod
        def from_transducer(**kwargs):
            return object()

    import types
    fake = types.ModuleType("sherpa_onnx")
    fake.OnlineRecognizer = FakeRecognizer
    fake.__version__ = "0.0-test"
    monkeypatch.setitem(__import__("sys").modules, "sherpa_onnx", fake)
    with pytest.raises(ModelMismatch) as info:
        SherpaDecoder(model_dir=str(tmp_path), model_sha256={"encoder-epoch-99-avg-1.int8.onnx": "00" * 32})
    assert info.value.code == "model_mismatch" and "model_checksum" in info.value.missing


# ------------------------------------------------------------- resampler / prefix


def test_resampler_keeps_leftover_samples_across_pushes():
    from aivela.p4_asr.decoder import _Resampler

    r = _Resampler(24000, 16000)
    frame = speech_like(20)
    assert len(r.push(frame)) == 640                     # 480 in -> 320 out (x2 bytes)
    assert r.push(frame[:2]) == b""                      # one leftover sample: nothing to emit yet
    assert len(r.push(frame[2:])) == 640                 # leftover + rest: exactly one frame out
    assert len(r.flush()) == 0
    r2 = _Resampler(24000, 16000)
    assert len(r2.push(b"\x00\x00" * 5)) == 4            # 5 samples: the first 3 give 2 out
    assert len(r2._left) == 4                            # 2 samples kept back
    assert len(r2.flush()) == 2                          # a trailing pair contributes one sample
    assert _Resampler(16000, 16000).push(b"\x00\x00" * 7) == b"\x00\x00" * 7
    assert len(_Resampler(48000, 16000).push(b"\x00\x00" * 9)) == 6   # integer divisor 3:1


def test_split_prefix_never_splices():
    from aivela.p4_asr.decoder import _split_prefix

    assert _split_prefix(b"abcd", b"abcdef") == b"ef"
    assert _split_prefix(b"", b"abc") == b"abc"
    assert _split_prefix(b"abc", b"abc") == b""
    with pytest.raises(DecoderError) as info:
        _split_prefix(b"abcd", b"abc")
    assert info.value.code == "prefix_violation"
    with pytest.raises(DecoderError):
        _split_prefix(b"abcd", b"abXde")


# ------------------------------------------------------------- contract double


def test_double_declares_itself_and_satisfies_the_protocol():
    dec = ContractDecoder([])
    assert dec.is_double is True and dec.name == "contract-double"
    assert "/" not in dec.version and len(dec.version) <= 32   # event extras must be short codes
    assert isinstance(dec, Decoder)
    stream = dec.create_stream("k")
    assert isinstance(stream, DecoderStream)
    assert SherpaDecoder.is_double is False and SherpaDecoder.name == "sherpa-onnx"


def test_double_silence_gives_no_text_and_audible_gives_proportional_text():
    lead = silence(300)
    pcm = lead + speech_like(700)
    dec = ContractDecoder([DoubleScript(text="别继续", total_samples=len(pcm) // 2)])
    s = dec.create_stream()
    assert s.decode_prefix(lead) == ""                   # only silence consumed so far
    assert s.decode_prefix(pcm[: len(pcm) // 2]) == "别"        # half the audio: one of three characters
    assert s.decode_prefix(pcm) == "别继续"
    assert s.finish() == "别继续" and s.finished
    assert s.feeds == 3 and s.decodes == 3 and s.finishes == 1
    assert s.fed_bytes == pcm


def test_double_partial_checkpoints_and_failures():
    pcm = speech_like(1000)
    block = threading.Event()
    block.set()
    sc = DoubleScript(text="不对，别打开", total_samples=len(pcm) // 2, partial_at=((12000, "打开"), (24000, "不对，别打开")),
                      fail_on_decode=4, block=block)
    s = ContractDecoder([sc]).create_stream()
    assert s.decode_prefix(pcm[: 12000 * 2]) == "打开"
    assert s.decode_prefix(pcm[: 24000 * 2]) == "不对，别打开"     # the later checkpoint replaces the hypothesis
    assert s.decode_prefix(pcm) == "不对，别打开"
    with pytest.raises(DecoderError) as info:
        s.decode()
    assert info.value.code == "scripted_failure"
    s2 = ContractDecoder([DoubleScript(text="x", fail_finish=True)]).create_stream()
    s2.decode_prefix(speech_like(100))
    with pytest.raises(DecoderError):
        s2.finish()


def test_double_confirmed_span_only_inside_consumed_audio():
    pcm = speech_like(1000)
    sc = DoubleScript(text="打开空白测试应用", total_samples=len(pcm) // 2, span=(4800, 19200), span_after=24000)
    s = ContractDecoder([sc]).create_stream()
    assert s.confirmed_span() is None                   # nothing consumed yet
    s.decode_prefix(pcm[: 20000 * 2])
    assert s.confirmed_span() is None                   # 20000 samples consumed < span_after
    s.decode_prefix(pcm)
    assert s.confirmed_span() == (4800, 19200)
    bad = ContractDecoder([DoubleScript(text="x", span=(10, 10), span_after=0)]).create_stream()
    bad.decode_prefix(speech_like(100))
    assert bad.confirmed_span() is None                 # start < end violated


def test_double_raw_mode_bypasses_the_audibility_gate():
    dec = ContractDecoder([DoubleScript(text="[BLANK_AUDIO]", raw=True)])
    s = dec.create_stream()
    s.decode_prefix(silence(100))
    assert s.decode() == "[BLANK_AUDIO]"
    assert noise(100) != silence(100)


def test_decoder_close_refuses_new_streams():
    dec = ContractDecoder([])
    dec.close()
    with pytest.raises(DecoderError) as info:
        dec.create_stream()
    assert info.value.code == "closed"


def test_same_hint_keeps_its_script_across_a_rebuild():
    dec = ContractDecoder([DoubleScript(text="一"), DoubleScript(text="二")])
    a = dec.create_stream("s/u")
    b = dec.create_stream("s/u")                         # a rebuilt stream of the same turn
    c = dec.create_stream("s/v")
    assert a.script.text == "一" and b.script.text == "一" and c.script.text == "二"
    by_key = ContractDecoder(by_key={"s/u": " keyed"})
    assert by_key.create_stream("s/u").script.text == " keyed"
    assert by_key.create_stream("s/u").script.text == " keyed"
