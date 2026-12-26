"""Home-Assistant-MQTT-Discovery."""
import json
import re

from .config import _ESCAPE

_UMLAUTS = {k: v for k, v in _ESCAPE.items() if chr(k) not in "/+#"}
_UNITS = {"°C": {"icon": "mdi:thermometer", "state_class": "measurement"},
          "kWh": {"state_class": "total_increasing", "device_class": "energy"},
          "W": {"state_class": "measurement", "device_class": "power"},
          "kW": {"state_class": "measurement", "device_class": "power"},
          "Hz": {"state_class": "measurement", "device_class": "frequency"},
          **{u: {"state_class": "measurement"} for u in ("%", "l/min", "L/min", "U/min")}}
_ICONS = (("brenner", "mdi:fire"), ("solar", "mdi:solar-panel"), ("ventil", "mdi:pipe-valve"),
          ("heizung", "mdi:radiator"), ("pumpe", "mdi:pump"))


def _launder(text):
    return re.sub(r"[^a-zA-Z0-9_ ]+", "", text.translate(_UMLAUTS))


def _properties(d, localizer):
    if d.kind == "Numeric":
        if d.writable:
            for key, raw in (("min", d.minimum), ("max", d.maximum), ("step", d.step)):
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    continue
                yield key, int(value) if value.is_integer() else value
        if d.unit is not None:
            yield "unit_of_measurement", localizer[d.unit]
            yield from _UNITS.get(d.unit, {}).items()
    elif d.kind == "List":
        if d.is_boolean:
            for _, name in d.options:
                yield ("payload_on" if name in ("Ein", "Aktiviert") else "payload_off",
                       localizer[name])
        else:
            yield "options", [localizer[name] for _, name in d.options]
            yield "device_class", "enum"


def _type(d):
    if d.kind == "List":
        if d.writable:
            return "switch" if d.is_boolean else "select"
        return "binary_sensor" if d.is_boolean else "sensor"
    if d.kind == "Numeric":
        return "number" if d.writable else "sensor"
    return "text" if d.writable else "sensor"


def discovery_messages(config, prefix):
    for device in config.devices:
        for p in device.parameters:
            d = p.descriptor
            if d.control_type == "DaySwitchTimes" or "NO_DISPLAY" in d.control_type:
                continue
            kind = _type(d)
            unique = _launder(f"{prefix}_{device.name}_{device.write_address}_{d.ptid}_{d.name}")
            suffix = (f"/{d.ptid}" if p.duplicate else "") + ("/text" if d.kind == "List" else "")
            message = {"unique_id": unique,
                       "state_topic": f"{device.topic}/{p.mqtt_name}{suffix}"}
            if d.writable:
                message["command_topic"] = f"{device.topic}/set/{p.mqtt_name}{suffix}"
            message["name"] = config.localizer[d.name]
            message["default_entity_id"] = f"{kind}.{unique}"
            message.update(_properties(d, config.localizer))
            if "icon" not in message:
                lower = d.name.lower()
                icon = next((i for word, i in _ICONS if word in lower), None)
                if icon is None and "druck" in lower:
                    icon = "mdi:gauge"
                if icon:
                    message["icon"] = icon
            message["device"] = {
                "configuration_url": f"http://{device.ip}/",
                "manufacturer": "Wolf",
                "model": device.name,
                "name": f"{prefix} {device.name}",
                "connections": [["ip_dev", f"{device.ip}_{device.name}"]],
            }
            yield f"homeassistant/{kind}/{unique}/config", json.dumps(message)
