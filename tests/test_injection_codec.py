"""注入内容的构造：ASCII 原样、HEX 解析。

这是纯函数接缝，不碰 Qt、不碰串口，因此边界可以逐条钉死。HEX 解析的
重点是**宁可报错也不发垃圾**：奇数长度与非法字符必须抛出带说明的错误，
而不是被静默跳过或截断。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.core.injection import (
    InjectionFormat,
    InjectionFormatError,
    parse_injection,
)


# ---- ASCII ----


def test_ascii_sends_the_literal_text():
    assert parse_injection("AT+IDN?", InjectionFormat.ASCII) == b"AT+IDN?"


def test_ascii_keeps_inner_newlines_and_carriage_returns():
    assert parse_injection("a\r\nb", InjectionFormat.ASCII) == b"a\r\nb"


def test_ascii_encodes_non_ascii_text_as_utf8():
    """中文命令在真实仪表上偶有出现，按 UTF-8 编码是唯一不会丢字的选择。"""
    assert parse_injection("温度", InjectionFormat.ASCII) == "温度".encode("utf-8")


def test_ascii_does_not_append_a_newline_by_default():
    assert parse_injection("*IDN?", InjectionFormat.ASCII, append_newline=False) == b"*IDN?"


def test_ascii_appends_crlf_when_asked():
    """仪表普遍以 CRLF 结尾的命令行，勾选后一次发送就带上。"""
    assert (
        parse_injection("*IDN?", InjectionFormat.ASCII, append_newline=True)
        == b"*IDN?\r\n"
    )


def test_ascii_with_append_newline_and_empty_text_still_sends_the_newline():
    assert parse_injection("", InjectionFormat.ASCII, append_newline=True) == b"\r\n"


def test_empty_ascii_is_an_empty_payload():
    assert parse_injection("", InjectionFormat.ASCII) == b""


# ---- HEX：合法输入 ----


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("00", b"\x00"),
        ("ff", b"\xff"),
        ("FF", b"\xff"),
        ("aB", b"\xab"),
        ("0102", b"\x01\x02"),
        ("0102030405", b"\x01\x02\x03\x04\x05"),
        ("7e 7e", b"\x7e\x7e"),
        ("  01  02  ", b"\x01\x02"),
        ("01\t02", b"\x01\x02"),
        ("01\n02", b"\x01\x02"),
        ("01\r\n02", b"\x01\x02"),
        (" 01 02\r\n03 04\r\n", b"\x01\x02\x03\x04"),
        ("1a2B3c", b"\x1a\x2b\x3c"),
    ],
)
def test_hex_parses_valid_input_ignoring_spaces_and_newlines(text, expected):
    assert parse_injection(text, InjectionFormat.HEX) == expected


def test_hex_is_an_empty_payload_when_nothing_remains_after_stripping():
    assert parse_injection("   \r\n\t ", InjectionFormat.HEX) == b""


def test_empty_hex_is_an_empty_payload():
    assert parse_injection("", InjectionFormat.HEX) == b""


def test_hex_ignores_the_append_newline_flag():
    """HEX 模式下换行由字节自己表达，不再额外追加——否则就不是「原样」了。"""
    assert (
        parse_injection("01", InjectionFormat.HEX, append_newline=True) == b"\x01"
    )


# ---- HEX：非法输入必须报错，不能静默发送 ----


def test_hex_rejects_an_odd_number_of_digits():
    with pytest.raises(InjectionFormatError) as caught:
        parse_injection("012", InjectionFormat.HEX)

    assert "HEX" in str(caught.value)
    assert "奇数" in str(caught.value)


def test_hex_rejects_an_odd_number_of_digits_after_stripping_separators():
    """空格不该把奇数长度「补齐」成合法输入。"""
    with pytest.raises(InjectionFormatError):
        parse_injection("01 02 3", InjectionFormat.HEX)


@pytest.mark.parametrize("text", ["zz", "0g", "01 0x", "GG", "01-02", "0x01", "01,02"])
def test_hex_rejects_non_hex_characters(text):
    with pytest.raises(InjectionFormatError) as caught:
        parse_injection(text, InjectionFormat.HEX)

    message = str(caught.value)
    assert "HEX" in message
    # 报错要点出是哪个字符，用户才知道该改哪里
    assert "字符" in message


def test_the_hex_error_names_the_offending_character():
    with pytest.raises(InjectionFormatError) as caught:
        parse_injection("01 zz", InjectionFormat.HEX)

    assert "'z'" in str(caught.value)


def test_the_format_error_is_a_value_error():
    """调用方按 ValueError 兜底是常见写法，错误类型必须兼容。"""
    assert issubclass(InjectionFormatError, ValueError)


def test_parse_rejects_an_unknown_format():
    with pytest.raises(InjectionFormatError):
        parse_injection("01", "bogus")
