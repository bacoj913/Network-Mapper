"""Temperatures and lengths as text, in metric (°C, meters) or imperial (°F, feet) units.

Settings → General → Units sets the system for the whole app (set_system)."""

SYSTEM = "metric"  # "metric" or "imperial"
FEET_PER_METER = 3.28084


def set_system(name):
    """Use "metric" or "imperial" units from now on (anything else: metric)."""
    global SYSTEM
    SYSTEM = "imperial" if name == "imperial" else "metric"


def temp(celsius):
    """A temperature: "45 °C", or "113 °F" in imperial units. Not a number: as given."""
    if not isinstance(celsius, (int, float)):
        return "%s °C" % celsius
    if SYSTEM == "imperial":
        return "%g °F" % round(celsius * 9 / 5 + 32)
    return "%g °C" % celsius


def meters(value):
    """A length in the current units, as a whole number: 12 (meters) or 39 (feet)."""
    return round(value * FEET_PER_METER) if SYSTEM == "imperial" else round(value)


def unit():
    """The length unit's symbol: "m" or "ft"."""
    return "ft" if SYSTEM == "imperial" else "m"


def length(value):
    """A length: "12 m", or "39 ft" in imperial units."""
    return "%d %s" % (meters(value), unit())


def length_range(low, high):
    """A range of lengths: "12-15 m", or "39-49 ft" in imperial units."""
    return "%d-%d %s" % (meters(low), meters(high), unit())
