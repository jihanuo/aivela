"""P4.1 producer B - text protection and CER (L1, pure functions)."""

from __future__ import annotations

import pytest

from aivela.p4_asr import AsrFailed, has_valid_word, postprocess, protected_tokens
from aivela.p4_asr.benchmark import (
    CER_RULES, character_error_rate, cer_counts, distribution, normalize_for_cer, number_preservation,
    percentile, token_preservation,
)

NEGATIVES = [
    "不是华东，是华南",
    "改为一万，不，一千",
    "别继续",
    "把停止写进去",
    "不对，别打开空白测试应用",
    "不要删除这个文件",
    "先别动，等等",
    "把 A03 改为 95 元，不是 195 元",
    "取消，不要提交",
    "这个不要改，那个改为一百",
    "do not delete the file",
    "No, not 10000, one thousand",
    "stop, don't continue",
]


@pytest.mark.parametrize("text", NEGATIVES)
def test_postprocess_keeps_negations_numbers_corrections_verbatim(text):
    assert postprocess(text) == text


@pytest.mark.parametrize("text", [
    "筛选二零二六年十二月二十八号到二零二七年一月三号",
    "打开 Excel 然后把 Sheet1 的 B 列 sort 一下",
    "改为 10.5 元",
    "一万零一",
    "改成 10000",
    "把它移到这里",
    "换个思路，重新来",
])
def test_postprocess_never_normalises_digits_case_units_or_pronouns(text):
    assert postprocess(text) == text
    before, after = protected_tokens(text), protected_tokens(postprocess(text))
    assert before == after


def test_postprocess_strips_noise_tags_and_collapses_whitespace_only():
    assert postprocess("  [BLANK_AUDIO]  ") == ""
    assert postprocess("(coughing) 打开 空白  测试应用 ♪") == "打开 空白 测试应用"
    assert postprocess("not  [noise]  that") == "not that"
    assert postprocess("Do NOT delete") == "Do NOT delete"       # case is content


def test_postprocess_refuses_to_drop_a_protected_token():
    with pytest.raises(AsrFailed) as info:
        postprocess("打开[不要]")
    assert info.value.code == "text_protection"
    with pytest.raises(AsrFailed) as info2:
        postprocess("改为(一万)")
    assert info2.value.code == "text_protection"


def test_postprocess_refuses_non_text_and_overlong_output():
    with pytest.raises(AsrFailed) as info:
        postprocess(None)  # type: ignore[arg-type]
    assert info.value.code == "non_text"
    with pytest.raises(AsrFailed) as info2:
        postprocess("不要删除" * 2000, max_chars=4000)
    assert info2.value.code == "text_too_long"           # refused, never truncated


def test_protected_tokens_counts_negations_numbers_units_pronouns():
    tokens = protected_tokens("不是华东，是华南，改为一万元")
    assert tokens["不"] == 1 and tokens["一万"] == 1 and tokens["万"] == 1 and tokens["元"] == 1
    assert protected_tokens("95 元")["95"] == 1
    assert protected_tokens("这个")["这个"] == 1
    assert "no" not in protected_tokens("noise knows")          # Latin negations match whole words only
    assert protected_tokens("No, not that")["no"] == 1 and protected_tokens("No, not that")["not"] == 1


def test_has_valid_word_ignores_fillers():
    assert has_valid_word("打开") and has_valid_word("Excel")
    assert not has_valid_word("嗯 呃 啊") and not has_valid_word("") and not has_valid_word("，。")


# ------------------------------------------------------------------- CER


def test_cer_counts_substitutions_deletions_insertions():
    assert cer_counts("不是华东", "不是华东") == (0, 0, 0, 4)
    assert cer_counts("不是华东", "不是华南") == (1, 0, 0, 4)
    assert cer_counts("不是华东", "不是") == (0, 2, 0, 4)
    assert cer_counts("不是", "不是华东") == (0, 0, 2, 2)
    assert cer_counts("", "多出来的") == (0, 0, 4, 0)
    m = character_error_rate("不是华东，是华南", "不是华北，是华南")   # 7 reference characters after normalisation
    assert m["substitutions"] == 1 and m["errors"] == 1 and m["reference_chars"] == 7
    assert m["cer"] == pytest.approx(1 / 7)
    assert character_error_rate("", "x")["cer"] is None   # no denominator


def test_cer_normalisation_rules_are_declared_and_applied():
    for key in ("units", "normalisation", "numerals", "formula", "denominator"):
        assert key in CER_RULES
    assert normalize_for_cer("Hello， World！") == "helloworld"           # case, punctuation, spaces
    assert normalize_for_cer("Ａ０３ ９５元") == "a0395元"                   # NFKC folds full-width
    assert normalize_for_cer("一万") != normalize_for_cer("10000")         # numerals are never converted
    assert character_error_rate("一万", "10000")["cer"] == 2.5             # 2 substitutions + 3 insertions / 2


def test_cer_aggregate_is_error_sum_over_reference_sum():
    samples = [("不是华东", "不是华东"), ("别继续", "别继续啊"), ("一二三四五", "一二三")]   # 0, +1 insertion, -2
    S = D = I = N = 0
    for ref, hyp in samples:
        s, d, i, n = cer_counts(ref, hyp)
        S, D, I, N = S + s, D + d, I + i, N + n
    assert (S, D, I, N) == (0, 2, 1, 12)
    assert (S + D + I) / N == pytest.approx(3 / 12)    # not the mean of per-sample rates


def test_number_and_negation_preservation_use_multisets():
    n = number_preservation("改为一万，不，一千", "改为一万，不，一千")
    assert n["rate"] == 1.0 and n["tokens"] == 2
    n2 = number_preservation("改为 100 元", "改为 195 元")
    assert n2["kept"] == 0 and n2["rate"] == 0.0
    n3 = number_preservation("A03 改为 95", "A03 改为 95")
    assert n3["tokens"] == 2 and n3["kept"] == 2
    t = token_preservation("不是华东，是华南", "不是华东，是华南", ("不",))
    assert t["rate"] == 1.0
    t2 = token_preservation("别继续", "继续", ("别",))
    assert t2["rate"] == 0.0
    assert number_preservation("打开", "打开")["rate"] is None      # no numbers: nothing to preserve


def test_percentile_uses_sorted_rank_ceil():
    assert percentile([], 0.95) is None
    assert percentile([5.0], 0.95) == 5.0
    values = [float(i) for i in range(1, 21)]          # 20 samples: ceil(0.95*20) = 19th
    assert percentile(values, 0.95) == 19.0
    assert percentile(values, 0.5) == 10.0              # ceil(10) = 10th
    d = distribution([3.0, 1.0, 2.0])
    assert d == {"n": 3, "p50": 2.0, "p95": 3.0, "p99": 3.0, "max": 3.0, "min": 1.0}
