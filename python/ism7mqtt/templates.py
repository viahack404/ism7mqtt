"""Laden der XML-Definitionen und Übersetzungen."""
import copy
import xml.etree.ElementTree as ET
from functools import cached_property, lru_cache
from importlib import resources

from .converters import TYPES

LANGUAGES = "DEU CHN GRC EST HRV LVA LTU ROU ITA ESP FRA POL CZE SVK RUS DNK HUN GBR TUR NLD BUL POR".split()


def _load(name, path=None):
    if path:
        return ET.parse(path).getroot()
    with resources.files("ism7mqtt").joinpath("resources", name).open("rb") as f:
        return ET.parse(f).getroot()


class Parameter:
    def __init__(self, element):
        self.kind = element.tag.removesuffix("ParameterDescriptor")   # Numeric, List, Text, Other
        self.ptid = int(element.get("PTID"))
        self.name = element.findtext("Name") or ""
        self.writable = element.findtext("ReadOnlyConditionId") == "False"
        self.control_type = element.findtext("ControlType") or ""
        self.unit = element.findtext("UnitName")
        self.minimum = element.findtext("MinValueCondition")
        self.maximum = element.findtext("MaxValueCondition")
        self.step = element.findtext("StepWidth")
        self.key_values = element.findtext("KeyValueList") or ""

    @cached_property
    def options(self):
        if self.kind != "List" or not self.key_values:
            return []
        parts = self.key_values.split(";")
        return list(zip(parts[::2], parts[1::2]))

    @property
    def is_boolean(self):
        names = {v for _, v in self.options}
        return len(self.options) == 2 and names in ({"Ein", "Aus"}, {"Aktiviert", "Deaktiviert"})


@lru_cache
def device_names():
    return {int(e.get("DTID")): e.get("Name")
            for e in _load("device.xml").iter("DeviceTemplate")}


@lru_cache
def parameters(override=None):
    return [Parameter(e) for e in _load("parameter.xml", override).find("ParameterList")]


@lru_cache
def _converter_prototypes():
    result = {}
    for element in _load("converter.xml").find("ConverterTemplates"):
        if element.tag not in TYPES:      # Modbus u. a.: ignoriert auch das Original
            continue
        converter = TYPES[element.tag](element)
        result.setdefault(converter.ctid, converter)
    return result


def new_converter(ctid):
    prototype = _converter_prototypes().get(ctid)
    if prototype is None:
        return None
    clone = copy.copy(prototype)
    clone.reset()
    return clone


class Localizer:
    def __init__(self, language="DEU"):
        if language not in LANGUAGES:
            raise ValueError(f"unbekannte Sprache '{language}'")
        self.translations, self.reverse = {}, {}
        if language != "DEU":
            for entry in _load("dictionary.xml").iter("TextTableEntry"):
                german, other = entry.findtext("DEU"), entry.findtext(language)
                if german is not None and other is not None:
                    self.translations[german] = other
                    self.reverse.setdefault(other, []).append(german)

    def __getitem__(self, text):
        return self.translations.get(text, text)

    def revert(self, translated):
        return self.reverse.get(translated, [translated])
