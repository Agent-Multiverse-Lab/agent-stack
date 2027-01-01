"""上传文本优先使用明确的编码信息，探测器只处理不确定的字节。"""

import codecs
from unittest.mock import Mock

import pytest

from backend.services.knowledge_service.parsing import text_encoding


@pytest.mark.parametrize(("prefix", "codec"), [(b"", "utf-8"), (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")])
def test_unicode_input_does_not_depend_on_detector_guesses(monkeypatch, prefix, codec):
    detect = Mock(side_effect=AssertionError("无需探测"))
    monkeypatch.setattr(text_encoding.chardet, "detect", detect)
    text = "编号,名称\r\n7,北京🌏\n"

    assert text_encoding.decode_user_text(prefix + text.encode(codec), "数据.csv") == text
    detect.assert_not_called()


@pytest.mark.parametrize(("text", "codec"), [("ABC-17", "utf-16-le"), ("旧版中文报表", "gb18030")])
def test_binary_zeroes_or_non_utf8_bytes_use_detected_codec(monkeypatch, text, codec):
    monkeypatch.setattr(text_encoding.chardet, "detect", lambda raw: {"encoding": codec, "confidence": 0.92})

    assert text_encoding.decode_user_text(text.encode(codec), "report.txt") == text


@pytest.mark.parametrize("codec", [None, "unknown-encoding", "utf-8"])
def test_undecodable_bytes_are_replaced_without_losing_valid_text(monkeypatch, codec):
    monkeypatch.setattr(text_encoding.chardet, "detect", lambda raw: {"encoding": codec, "confidence": 0.1})
    raw = "前段".encode() + b"\xff" + "尾段".encode()

    assert text_encoding.decode_user_text(raw, "partial.txt") == "前段\ufffd尾段"
