"""Rahmen: 4 Byte Länge, 2 Byte Typ (big endian), dann XML."""
import struct
import xml.etree.ElementTree as ET
from enum import IntEnum


class PayloadType(IntEnum):
    TGR_BUNDLE_REQ = 0x4
    TGR_BUNDLE_RESP = 0x5
    DIRECT_LOGON_REQ = 0x8
    DIRECT_LOGON_RESP = 0x9
    KEEP_ALIVE = 0xF


def frame(payload_type, data):
    return struct.pack(">iH", len(data), payload_type) + data


class FrameDecoder:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer += data
        while len(self.buffer) >= 6:
            length, payload_type = struct.unpack_from(">iH", self.buffer)
            if length < 0 or length > 16 * 1024 * 1024:
                raise ValueError(f"ungültige Rahmenlänge {length}")
            if len(self.buffer) < 6 + length:
                return
            body = bytes(self.buffer[6:6 + length])
            del self.buffer[:6 + length]
            yield payload_type, body


def to_xml(element):
    return b'<?xml version="1.0" encoding="utf-8"?>' + ET.tostring(element, encoding="utf-8")


def login_request(password):
    root = ET.Element("direct-logon-request")
    ET.SubElement(root, "password").text = password
    return to_xml(root)


def bundle_request(bundle_id, kind, telegrams, tag, abort_on_error=False):
    """telegrams: Liste von Attribut-Dicts, tag: 'ird' (lesen) oder 'iwr' (schreiben)."""
    root = ET.Element("tbreq", bn=bundle_id, gw="1",
                      ae="true" if abort_on_error else "false", ty=kind)
    for attributes in telegrams:
        ET.SubElement(root, tag, {k: str(v) for k, v in attributes.items()})
    return to_xml(root)


def from_hex(text):
    if len(text) > 4 or not text.startswith("0x"):
        raise ValueError(f"'{text}' is not a hex value")
    return int(text[2:], 16)
