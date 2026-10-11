"""文本标准化测试（第九节：上下文感知，不做无脑替换）。"""

from __future__ import annotations

from app.ocr.text_normalizer import normalize


def test_digit_context_o_to_zero():
    assert normalize("1O.5").normalized == "10.5"
    assert normalize("2O").normalized == "20"
    assert normalize("O3").normalized == "03"


def test_word_context_zero_to_o():
    # 字母夹住的 0 → O
    assert normalize("C0NTROL").normalized == "CONTROL"


def test_word_o_preserved():
    """普通文本里的 O/l 不被改（数字占比不足）。"""
    assert normalize("Control Group").normalized == "Control Group"
    assert normalize("Hello").normalized == "Hello"


def test_l_to_one_in_digits():
    assert normalize("l2.5").normalized == "12.5"
    assert normalize("2l").normalized == "21"


def test_pm_symbol_variants():
    assert normalize("12.5 土 0.3").normalized == "12.5 ± 0.3"
    assert normalize("9.8士0.2").normalized == "9.8±0.2"


def test_dash_normalization():
    assert normalize("1999–2005").normalized == "1999-2005"
    assert normalize("3−2").normalized == "3-2"


def test_fullwidth_to_ascii():
    assert normalize("１９９９").normalized == "1999"


def test_unit_micro():
    assert normalize("35 umol").normalized == "35μmol"  # u→μ 仅单位上下文
    assert normalize("using").normalized == "using"     # 单词里的 u 不动


def test_degree():
    assert normalize("25 oC").normalized == "25°C"
    assert normalize("77 oF").normalized == "77°F"


def test_multiplication_sign():
    assert normalize("3x5").normalized == "3×5"


def test_chinese_full_stop_in_numbers():
    assert normalize("3。5").normalized == "3.5"


def test_no_change_when_clean():
    clean = "Figure 3. Mean values 1999-2020"
    result = normalize(clean)
    assert result.normalized == clean
    assert result.rules_applied == ()


def test_raw_and_normalized_both_kept():
    result = normalize("1O.5")
    assert result.raw == "1O.5" and result.normalized == "10.5"
