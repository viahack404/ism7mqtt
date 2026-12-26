"""parameter.json, laufende Geräte und MQTT-Nachrichten."""
import json
import logging

from . import templates
from .protocol import from_hex

log = logging.getLogger(__name__)

_ESCAPE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
                         "ß": "ss", "/": "_", " ": "_", "+": "_", "#": "_"})


def number(value):
    """21.0 wird wie bei .NET als 21 ausgegeben."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def to_text(value):
    return value if isinstance(value, str) else json.dumps(value)


class RunningParameter:
    def __init__(self, descriptor, converter, localizer):
        self.descriptor, self.converter, self.localizer = descriptor, converter, localizer
        self.name = descriptor.name
        self.mqtt_name = self.name.translate(_ESCAPE)
        self.duplicate = False

    def process(self, telegram, service, low, high, write):
        conv = self.converter
        if service is not None:
            if service != (conv.service_write if write else conv.service_read):
                return
        if telegram in conv.telegrams:
            conv.add(telegram, low, high)

    def take(self):
        """Wert abholen (und im Konverter zurücksetzen)."""
        try:
            return number(self.converter.get_value())
        except Exception as e:
            log.error("Wert für '%s' (PTID %s): %s", self.name, self.descriptor.ptid, e)
            return None

    def option_text(self, value):
        key = json.dumps(value)
        return next((self.localizer[v] for k, v in self.descriptor.options if k == key), None)

    def option_key(self, text):
        for candidate in self.localizer.revert(text):
            for key, name in self.descriptor.options:
                if name == candidate:
                    return key
        return None

    def json_value(self, value):
        text = self.option_text(value)
        if text:
            value = {"value": value, "text": text}
        return {str(self.descriptor.ptid): value} if self.duplicate else value

    def single_values(self, value):
        path = [self.mqtt_name] + ([str(self.descriptor.ptid)] if self.duplicate else [])
        content = json.dumps(value)
        text = self.option_text(value)
        if text:
            yield path + ["value"], content
            yield path + ["text"], text
        else:
            yield path, content

    def write_from_topic(self, parts, value):
        if not self.descriptor.writable or not parts or parts[0] != self.mqtt_name:
            return []
        parts = parts[1:]
        if self.duplicate:
            if not parts or parts[0] != str(self.descriptor.ptid):
                return []
            parts = parts[1:]
        if self.descriptor.kind == "List":
            if not parts or parts[0] not in ("text", "value"):
                return []
            if parts[0] == "text":
                value = self.option_key(value)
                if value is None:
                    return []
        return self.converter.get_write(value)

    def write_from_json(self, name, node):
        if not self.descriptor.writable or name != self.name:
            return []
        if self.duplicate:
            if not isinstance(node, dict):
                return []
            node = node.get(str(self.descriptor.ptid))
        value = None
        if isinstance(node, dict):
            if self.descriptor.key_values:
                if "value" in node:
                    value = to_text(node["value"])
                elif "text" in node:
                    value = self.option_key(to_text(node["text"]))
        elif node is not None and not isinstance(node, list):
            value = to_text(node)
        return [] if value is None else self.converter.get_write(value)


class Device:
    def __init__(self, ip, entry, parameter_xml, localizer):
        self.ip = ip
        self.read_address = entry["ReadBusAddress"]
        self.write_address = (entry.get("WriteBusAddress")
                              or f"0x{from_hex(self.read_address) - 5:02X}")
        self.name = templates.device_names()[entry["DeviceTemplateId"]]
        self.topic = f"Wolf/{ip}/{self.name}_{self.read_address}"
        wanted = set(entry["Parameter"])
        self.parameters = []
        for descriptor in templates.parameters(parameter_xml):
            if descriptor.ptid in wanted:
                converter = templates.new_converter(descriptor.ptid)
                if converter:
                    self.parameters.append(RunningParameter(descriptor, converter, localizer))
        names = [p.name for p in self.parameters]
        for p in self.parameters:
            p.duplicate = names.count(p.name) > 1

    def fresh_values(self):
        for p in self.parameters:
            if p.converter.has_value:
                value = p.take()
                if value is not None:
                    yield p, value


class Config:
    def __init__(self, path, ip, localizer=None, parameter_xml=None):
        with open(path, encoding="utf-8-sig") as f:
            self.data = json.load(f)
        self.ip = ip
        self.localizer = localizer or templates.Localizer()
        self.parameter_xml = parameter_xml
        self.tcp_port = self.data.get("TcpPort", 9092)
        self.devices = []

    def add_all_devices(self):
        addresses = list(dict.fromkeys(d["ReadBusAddress"] for d in self.data["Devices"]))
        self.devices = [Device(self.ip, entry, self.parameter_xml, self.localizer)
                        for address in addresses
                        for entry in self.data["Devices"] if entry["ReadBusAddress"] == address]
        return addresses

    def bundles(self, read_address):
        """Höchstens 20 Telegramme je Bundle; ein Parameter wird nie getrennt."""
        params = [p for d in self.devices
                  if from_hex(d.read_address) == from_hex(read_address)
                  for p in d.parameters
                  if p.converter.telegrams and p.converter.produces_value]
        params.sort(key=lambda p: len(p.converter.telegrams), reverse=True)
        bundles = []
        for p in params:
            conv = p.converter
            reads = []
            for telegram in conv.telegrams:
                read = {"in": telegram}
                if conv.service_read is not None:
                    read["snr"] = conv.service_read
                reads.append(read)
            target = next((b for b in bundles if len(b) <= 20 - len(reads)), None)
            if target is None:
                bundles.append(reads)
            else:
                target.extend(reads)
        return bundles

    def process(self, telegrams, write=False):
        """telegrams: irs- bzw. iac-Elemente mit Status OK."""
        for t in telegrams:
            address = from_hex(t.get("ba"))
            service = t.get("snr")
            service = int(service) if service and service.isdigit() else None
            for device in self.devices:
                own = device.write_address if write else device.read_address
                if from_hex(own) != address:
                    continue
                for p in device.parameters:
                    p.process(int(t.get("in")), service,
                              from_hex(t.get("dl")), from_hex(t.get("dh")), write)

    def messages(self, separate=False):
        """Liefert (Topic, Payload) für alle neuen Werte."""
        for device in self.devices:
            if separate:
                for p, value in device.fresh_values():
                    for path, payload in p.single_values(value):
                        yield "/".join([device.topic, *path]), payload
                continue
            result = {}
            for p, value in device.fresh_values():
                value = p.json_value(value)
                if p.duplicate:
                    result.setdefault(p.name, {}).update(value)
                else:
                    result[p.name] = value
            if result:
                yield device.topic, json.dumps(result, separators=(",", ":"))

    def write_requests(self, topic, parts=None, value=None, data=None):
        """Entweder parts+value (…/set/…) oder data (…/set mit JSON)."""
        device = next((d for d in self.devices if d.topic == topic), None)
        if device is None:
            return []
        writes = []
        for p in device.parameters:
            if data is None:
                writes += p.write_from_topic(parts, value)
            else:
                for name, node in data.items():
                    writes += p.write_from_json(name, node)
        return [{"se": "", "ba": device.write_address, "in": telegram,
                 "dl": f"0x{raw & 0xFF:02X}", "dh": f"0x{raw >> 8:02X}"}
                for telegram, raw in writes]
