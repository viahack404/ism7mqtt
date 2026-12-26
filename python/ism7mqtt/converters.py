"""Umrechnung der Telegramme (Low/High-Byte) in Werte und zurück."""
import datetime as dt
import logging

log = logging.getLogger(__name__)


class Converter:
    produces_value = True

    def __init__(self, element):
        self.ctid = int(element.get("CTID"))
        self.type = element.findtext("Type")
        read = element.findtext("ServiceReadNumber")
        self.service_read = int(read) if read else None
        self.service_write = int(element.findtext("ServiceWriteNumber") or 0)
        self.reset()

    def reset(self):
        self.value = None

    @property
    def telegrams(self):
        return []

    def add(self, telegram, low, high):
        raise NotImplementedError

    @property
    def has_value(self):
        return self.value is not None

    def get_value(self):
        value, self.value = self.value, None
        return value

    def get_write(self, text):
        """Liefert Liste von (InfoNumber, 16-Bit-Wert)."""
        raise NotImplementedError(f"CTID '{self.ctid}' is not yet implemented")


class SingleTelegram(Converter):
    def __init__(self, element):
        nr = element.findtext("TelegramNr")
        self.nr = int(nr) if nr else None
        super().__init__(element)

    @property
    def telegrams(self):
        return [] if self.nr is None else [self.nr]


class Numeric16(SingleTelegram):
    # Typ -> (vorzeichenbehaftet, Teiler beim Lesen = Faktor beim Schreiben)
    TYPES = {
        "US": (False, None), "SS": (True, None),
        "SS10": (True, 10), "US10": (False, 10),
        "SS100": (True, 100), "SSPR": (True, 255),
        "US4": (False, 4), "IntDiv60": (False, 60),
    }

    def add(self, telegram, low, high):
        self.value = high << 8 | low

    def get_value(self):
        signed, divisor = self.TYPES[self.type]
        raw = super().get_value()
        if signed and raw >= 0x8000:
            raw -= 0x10000
        # teilen statt mit 0.1 malnehmen: 408 -> 40.8, nicht 40.800000000000004
        return raw if divisor is None else raw / divisor

    def get_write(self, text):
        if self.nr is None:
            return []
        signed, factor = self.TYPES[self.type]
        try:
            value = int(text) if factor is None else round(float(text) * factor)
        except (ValueError, OverflowError):
            return []
        low, high = (-0x8000, 0x7FFF) if signed else (0, 0xFFFF)
        if not low <= value <= high:
            return []
        return [(self.nr, value & 0xFFFF)]


class Numeric32(Converter):
    def __init__(self, element):
        self.nr_high = int(element.findtext("TelegramNrHigh"))
        self.nr_low = int(element.findtext("TelegramNrLow"))
        super().__init__(element)

    def reset(self):
        self.high = self.low = None
        self.fresh = False

    @property
    def telegrams(self):
        return [self.nr_high, self.nr_low]

    def add(self, telegram, low, high):
        if telegram == self.nr_low:
            self.low = high << 8 | low
        else:
            self.high = high << 8 | low
        self.fresh = self.high is not None and self.low is not None

    @property
    def has_value(self):
        return self.fresh

    def get_value(self):
        if self.type != "UINT32":
            raise NotImplementedError(f"type '{self.type}' for CTID '{self.ctid}'")
        self.fresh = False
        return self.high << 16 | self.low

    def get_write(self, text):
        try:
            value = int(text)
        except ValueError:
            return []
        if self.type != "UINT32" or not 0 <= value <= 0xFFFFFFFF:
            return []
        return [(self.nr_low, value & 0xFFFF), (self.nr_high, value >> 16)]


class Binary(SingleTelegram):
    def __init__(self, element):
        self.on_value = int(element.findtext("OnValue") or 0)
        self.bit = int(element.findtext("Bitnumber") or 0)
        super().__init__(element)

    def add(self, telegram, low, high):
        self.value = 1 if ((high << 8 | low) >> self.bit) & 1 == self.on_value else 0


class Nibble(SingleTelegram):
    shift = 0

    def add(self, telegram, low, high):
        if high:
            log.error("CTID %s: high byte does not make any sense", self.ctid)
            return
        self.value = (low >> self.shift) & 0xF


class UpperNibble(Nibble):
    shift = 4


class BM2Date(SingleTelegram):
    def add(self, telegram, low, high):
        raw = high << 8 | low
        try:
            self.value = dt.date(2000 + (raw >> 9), ((raw >> 5) & 0xF) + 1, (raw & 0x1F) + 1)
        except ValueError:
            log.error("received invalid date (%s) - check the clock of your BM2", self.nr)

    def get_value(self):
        return super().get_value().strftime("%m/%d/%Y 00:00:00")

    def get_write(self, text):
        if self.nr is None:
            return []
        date = parse_date(text)
        raw = (date.day - 1) | (date.month - 1) << 5 | (date.year - 2000) << 9
        return [(self.nr, raw & 0xFFFF)]


def parse_date(text):
    text = text.split()[0]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"ungültiges Datum '{text}'")


class BM2Time(SingleTelegram):
    def add(self, telegram, low, high):
        self.value = high * 60 + low

    def get_value(self):
        hours, minutes = divmod(super().get_value(), 60)
        days, hours = divmod(hours, 24)
        return (f"{days}." if days else "") + f"{hours:02}:{minutes:02}:00"

    def get_write(self, text):
        if self.nr is None:
            return []
        hour, minute = (int(part) for part in text.split(":")[:2])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"ungültige Uhrzeit '{text}'")
        return [(self.nr, hour << 8 | minute)]


class Mixer(Converter):
    def __init__(self, element):
        self.nr_open = int(element.findtext("TelegramNrOpen"))
        self.nr_close = int(element.findtext("TelegramNrClose"))
        super().__init__(element)

    def reset(self):
        self.open = self.close = None

    @property
    def telegrams(self):
        return [self.nr_open, self.nr_close]

    def add(self, telegram, low, high):
        if telegram == self.nr_open:
            self.open = high << 8 | low
        else:
            self.close = high << 8 | low

    @property
    def has_value(self):
        return self.open is not None or self.close is not None

    def get_value(self):
        state = 2 if self.open else 1 if self.close else 0
        self.reset()
        return state


class MultiTelegram(Converter):
    def __init__(self, element):
        self.numbers = [int(e.text) for e in element.findall("TelegramNumbers/unsignedShort")]
        super().__init__(element)

    @property
    def telegrams(self):
        return self.numbers


class DateTime(MultiTelegram):
    RANGES = {"TIME_hh_mm_ss": ((0, 23), (0, 59), (0, 59)),
              "Date_DD_MM_YY": ((1, 31), (1, 12), (0, 99))}

    def reset(self):
        self.values = [None] * len(self.numbers)

    def add(self, telegram, low, high):
        index = self.numbers.index(telegram)
        value = high << 8 | low
        ranges = self.RANGES.get(self.type)
        if ranges and not (index < 3 and ranges[index][0] <= value <= ranges[index][1]):
            log.error("received invalid value %s (%s) - check date/time on your device",
                      value, telegram)
            return
        self.values[index] = value

    @property
    def has_value(self):
        return all(v is not None for v in self.values)

    def get_value(self):
        a, b, c = self.values[:3]
        self.reset()
        if self.type == "TIME_hh_mm_ss":
            return f"{a:02}:{b:02}:{c:02}"
        if self.type == "Date_DD_MM_YY":
            try:
                return dt.date(2000 + c, b, a).strftime("%m/%d/%Y 00:00:00")
            except ValueError:
                log.error("invalid date %s.%s.%s", a, b, c)
                return None
        raise NotImplementedError(f"type '{self.type}' for CTID '{self.ctid}'")


class SolarStatistic(MultiTelegram):
    def reset(self):
        self.values = {}
        self.fresh = False

    def add(self, telegram, low, high):
        if self.type not in ("SolarertragW_kW", "SolarertragW_kW_MW"):
            log.error("SolarStatistic(%s): T:%s H:%s L:%s", self.type, telegram, high, low)
            return
        self.values[telegram] = high << 8 | low
        self.fresh = True

    @property
    def has_value(self):
        return self.fresh

    def get_value(self):
        self.fresh = False
        ordered = [self.values[k] for k in sorted(self.values)]
        return sum(v * f for v, f in zip(ordered, (1, 1_000, 1_000_000)))


class UnicodeText(MultiTelegram):
    def reset(self):
        self.letters = []
        self.broken = False

    def add(self, telegram, low, high):
        if high not in (0, 128):
            self.broken = True
        if self.broken:
            log.error("UnicodeText: T:%s H:%s L:%s", telegram, high, low)
        if not (high == 128 and low == 0):
            self.letters.append((telegram, high << 8 | low))

    @property
    def has_value(self):
        return not self.broken and bool(self.letters)

    def get_value(self):
        text = "".join(chr(c) for _, c in sorted(self.letters, key=lambda x: x[0]))
        self.letters = []
        return text


class Timeprog(MultiTelegram):
    """Zeitprogramme: auch im Original nicht implementiert."""
    produces_value = False

    def add(self, telegram, low, high):
        log.debug("Timeprog: T:%s H:%s L:%s", telegram, high, low)

    has_value = False


class Unsupported(Converter):
    """NullConverter und Timeprog03F1: keine Telegramme."""
    has_value = False


TYPES = {
    "NumericConverter16Template": Numeric16,
    "NumericConverter32Template": Numeric32,
    "DateTimeConverterTemplate": DateTime,
    "MixerStateConverterTemplate": Mixer,
    "READONLY_Bit4to7ConverterTemplate": UpperNibble,
    "READONLY_Bit0to3ConverterTemplate": Nibble,
    "SolarStatisticConverterTemplate": SolarStatistic,
    "BinaryReadOnlyConverterTemplate": Binary,
    "BM2TimeConverterTemplate": BM2Time,
    "BM2DateConverterTemplate": BM2Date,
    "NullConverterTemplate": Unsupported,
    "TimeprogConverterTemplate": Timeprog,
    "Timeprog03F1ConverterTemplate": Unsupported,
    "UnicodeTextConverter": UnicodeText,
}
