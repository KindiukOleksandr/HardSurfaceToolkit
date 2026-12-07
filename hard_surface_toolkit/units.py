"""Convert toolkit display units to and from Maya's internal centimeters."""

import math
import re
from fractions import Fraction


# Every Maya linear unit (cmds.currentUnit names); display choices are the subset below.
SCENE_CENTIMETERS_PER_UNIT = {"mm": 0.1, "cm": 1.0, "m": 100.0, "km": 100000.0,
                              "in": 2.54, "ft": 30.48, "yd": 91.44, "mi": 160934.4}
CENTIMETERS_PER_UNIT = {key: SCENE_CENTIMETERS_PER_UNIT[key] for key in ("in", "cm", "mm")}
_UNIT_ALIASES = {
    '"': "in", "inch": "in", "inches": "in",
    "centimeter": "cm", "centimeters": "cm",
    "millimeter": "mm", "millimeters": "mm",
}
_MEASUREMENT = re.compile(
    r'^([+-]?(?:\d+[\s-]+\d+/\d+|\d+/\d+|\d+(?:\.\d*)?|\.\d+))\s*([a-z]+|")?$',
    re.IGNORECASE,
)


def unit_key(unit):
    key = unit.strip().lower()
    key = _UNIT_ALIASES.get(key, key)
    if key not in CENTIMETERS_PER_UNIT:
        raise ValueError("Choose inches, centimeters, or millimeters.")
    return key


def parse_length(text, unit="cm"):
    """Return centimeters for a decimal, fraction, or mixed number with an optional unit."""
    match = _MEASUREMENT.fullmatch(str(text).strip())
    if not match:
        raise ValueError('Enter a length such as 2.5, 3/8 in, or 1 1/4".')
    value, suffix = match.groups()
    sign = -1 if value.startswith("-") else 1
    parts = re.split(r"[\s-]+", value.lstrip("+-"))
    try:
        centimeters = sign * float(sum(Fraction(part) for part in parts))
        centimeters *= CENTIMETERS_PER_UNIT[unit_key(suffix or unit)]
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("Enter a finite length with a nonzero denominator.") from exc
    if not math.isfinite(centimeters):
        raise ValueError("Enter a finite length.")
    return centimeters


def from_centimeters(value, unit="cm", power=1):
    return value / CENTIMETERS_PER_UNIT[unit_key(unit)] ** power
