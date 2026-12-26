import json

from ism7mqtt import protocol, templates
from ism7mqtt.converters import TYPES


def make(tag):
    return next(c for c in templates._converter_prototypes().values()
                if type(c) is TYPES[tag] and c.telegrams)


def test_signed_tenths_roundtrip():
    c = next(c for c in templates._converter_prototypes().values() if c.type == "SS10")
    c = templates.new_converter(c.ctid)
    (nr, raw), = c.get_write("-2.5")
    c.add(nr, raw & 0xFF, raw >> 8)
    assert c.get_value() == -2.5
    assert not c.has_value


def test_uint32_roundtrip():
    c = templates.new_converter(make("NumericConverter32Template").ctid)
    for nr, raw in c.get_write("70000"):
        c.add(nr, raw & 0xFF, raw >> 8)
    assert c.get_value() == 70000


def test_bm2_date_and_time():
    for tag, text, expected in (("BM2DateConverterTemplate", "2026-12-25", "12/25/2026 00:00:00"),
                                ("BM2TimeConverterTemplate", "06:30", "06:30:00")):
        c = templates.new_converter(make(tag).ctid)
        (nr, raw), = c.get_write(text)
        c.add(nr, raw & 0xFF, raw >> 8)
        assert c.get_value() == expected


def test_frame_decoder_handles_fragments():
    data = protocol.frame(5, b"<a/>") + protocol.frame(15, b"\x00\x01")
    decoder, result = protocol.FrameDecoder(), []
    for byte in data:
        result += decoder.feed(bytes([byte]))
    assert result == [(5, b"<a/>"), (15, b"\x00\x01")]
